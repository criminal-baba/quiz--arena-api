import argparse
import asyncio
import contextlib
import json
import secrets
import sys
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.typing import Origin

from app.auth.service import find_player
from app.core.config import Settings, get_settings
from app.core.resources import Resources, build_resources
from app.game import bots
from app.game.events import publish_quietly
from app.ledger import service as ledger
from app.models import CoinEntryKind, User, UserRole
from app.questions.samples import seed_sample_questions
from app.questions.service import count_selectable
from app.rooms.rules import QUESTIONS_PER_GAME, ROOM_SIZES
from app.scoring.verify import check_draw

DEMO_PHONE = "+8801700000000"
DEMO_NAME = "Demo player"
LETTERS = "1234"


class PlayError(Exception):
    pass


async def prepare_demo_player(resources: Resources, settings: Settings) -> str:
    password = secrets.token_urlsafe(18)
    password_hash = await resources.passwords.hash(password)
    async with resources.session_factory() as db:
        if await count_selectable(db, True) < QUESTIONS_PER_GAME:
            added = await seed_sample_questions(db, settings)
            print(f"Added {added} sample questions for testing.")
        player = await find_player(db, DEMO_PHONE)
        if player is None:
            player = User(
                id=uuid.uuid4(),
                role=UserRole.PLAYER,
                phone=DEMO_PHONE,
                display_name=DEMO_NAME,
                password_hash=password_hash,
                phone_verified_at=datetime.now(UTC),
            )
            db.add(player)
            await db.flush()
            ledger.grant_signup_coins(db, player.id, settings.signup_coins)
        elif player.display_name != DEMO_NAME:
            raise PlayError(f"{DEMO_PHONE} belongs to a real account, so it was left alone.")
        else:
            player.password_hash = password_hash
        await db.flush()
        balance = await ledger.balance_of(db, player.id)
        if balance < settings.entry_fee_coins:
            ledger.add_entry(
                db,
                user_id=player.id,
                amount=settings.signup_coins - balance,
                kind=CoinEntryKind.ADMIN_ADJUSTMENT,
                reference=f"demo:{uuid.uuid4()}",
                note="Demo top-up",
            )
        await db.commit()
    return password


async def checked(response: httpx.Response) -> Any:
    if response.is_error:
        try:
            message = response.json()["error"]["message"]
        except ValueError, KeyError:
            message = response.text
        raise PlayError(f"{response.request.url.path}: {message}")
    return response.json()


async def sign_in(http: httpx.AsyncClient, password: str) -> str:
    token = (await checked(await http.get("/auth/csrf")))["csrf_token"]
    signed_in = await checked(
        await http.post(
            "/auth/login",
            json={"phone": DEMO_PHONE, "password": password},
            headers={"X-CSRF-Token": token},
        )
    )
    csrf_token: str = signed_in["csrf_token"]
    return csrf_token


async def take_a_seat(http: httpx.AsyncClient, csrf_token: str, size: int) -> dict[str, Any]:
    rooms = await checked(await http.get("/rooms"))
    for room in rooms:
        if room["joined"]:
            print(f"Going back to your {room['size']}-player room.")
            current: dict[str, Any] = room
            return current
    room = next(item for item in rooms if item["size"] == size)
    joined = await checked(
        await http.post(
            f"/rooms/{room['id']}/join",
            headers={"X-CSRF-Token": csrf_token, "Idempotency-Key": uuid.uuid4().hex},
        )
    )
    print(f"Joined a {size}-player room. Coins left: {joined['balance']}.")
    seated: dict[str, Any] = joined["room"]
    return seated


async def fill_room(resources: Resources, room_id: uuid.UUID) -> None:
    async with resources.session_factory() as db:
        _, added, events = await bots.fill_with_bots(db, resources.settings, room_id)
        await db.commit()
    await publish_quietly(resources.redis, events)
    print(f"Added {added} bots.")


def keyboard_lines() -> asyncio.Queue[str]:
    loop = asyncio.get_running_loop()
    lines: asyncio.Queue[str] = asyncio.Queue()

    def read() -> None:
        for line in sys.stdin:
            loop.call_soon_threadsafe(lines.put_nowait, line.strip())

    threading.Thread(target=read, daemon=True).start()
    return lines


class Game:
    def __init__(self, socket: ClientConnection, language: str, auto: bool) -> None:
        self.socket = socket
        self.language = language
        self.auto = auto
        self.position: int | None = None
        self.lines = keyboard_lines()
        self.background: set[asyncio.Task[None]] = set()

    async def answer(self, position: int, choice: int) -> None:
        await self.socket.send(
            json.dumps({"type": "answer", "position": position, "choice": choice})
        )

    async def answer_automatically(self, position: int, window_ms: int) -> None:
        await asyncio.sleep(window_ms / 1000 * 0.3)
        await self.answer(position, secrets.randbelow(4))

    def show_question(self, message: dict[str, Any]) -> None:
        self.position = message["position"]
        while not self.lines.empty():
            self.lines.get_nowait()
        seconds = message["remaining_ms"] / 1000
        print(f"\nQuestion {message['position']}/{message['total']}  ({seconds:.0f} seconds)")
        print(message["text"][self.language])
        for number, option in zip(LETTERS, message["options"][self.language], strict=True):
            print(f"  {number}. {option}")
        if self.auto:
            task = asyncio.create_task(
                self.answer_automatically(message["position"], message["remaining_ms"])
            )
            self.background.add(task)
            task.add_done_callback(self.background.discard)
        else:
            print("Type 1-4 and press Enter:")

    def handle(self, message: dict[str, Any]) -> bool:
        match message["type"]:
            case "state":
                if message["question"]:
                    self.show_question(message["question"])
            case "seats":
                print(f"Seats: {message['seats_taken']}/{message['size']}")
            case "ready":
                print("The room is full.")
            case "countdown":
                print(f"The game starts in {message['starts_in_ms'] / 1000:.0f} seconds.")
            case "question":
                self.show_question(message)
            case "answer_result":
                accepted = message["accepted"]
                print("Answer locked in." if accepted else f"Not counted: {message['reason']}.")
            case "finished":
                print("\nThe game is over.")
                return True
            case "cancelled":
                raise PlayError(f"The game was cancelled ({message['reason']}). Coins returned.")
        return False

    async def play(self) -> None:
        incoming = asyncio.create_task(self.socket.recv())
        typed = asyncio.create_task(self.lines.get())
        try:
            while True:
                done, _ = await asyncio.wait([incoming, typed], return_when=asyncio.FIRST_COMPLETED)
                if incoming in done:
                    if self.handle(json.loads(incoming.result())):
                        return
                    incoming = asyncio.create_task(self.socket.recv())
                if typed in done:
                    line = typed.result()
                    if self.position and len(line) == 1 and line in LETTERS:
                        await self.answer(self.position, LETTERS.index(line))
                    typed = asyncio.create_task(self.lines.get())
        finally:
            incoming.cancel()
            typed.cancel()


def show_ranking(results: dict[str, Any]) -> None:
    print(f"\nRanking (up to {results['winner_places']} winners)")
    print(
        f"{'#':>3}  {'Player':16} {'Points':>6} {'Right':>5} {'Wrong':>5} {'Empty':>5} {'Time':>8}"
    )
    for row in results["results"]:
        name = f"{row['display_name']}{' (you)' if row['is_you'] else ''}"
        mark = "  winner" if row["is_winner"] else ""
        drawn = "  (tie settled by random draw)" if row["decided_by_draw"] else ""
        time_taken = f"{row['total_time_ms'] / 1000:.3f}s"
        wrong = "-" if row["wrong_count"] is None else row["wrong_count"]
        empty = "-" if row["unanswered_count"] is None else row["unanswered_count"]
        print(
            f"{row['rank']:>3}  {name:16} {row['score']:>6} {row['correct_count']:>5} "
            f"{wrong:>5} {empty:>5} {time_taken:>8}{mark}{drawn}"
        )
    if not any(row["is_winner"] for row in results["results"]):
        print("No winner: nobody had a correct answer.")


def show_draw_check(results: dict[str, Any], seen_code: str | None) -> None:
    if not results["draw"]:
        print("This game has no draw details to check.")
        return
    problems = check_draw(results, seen_code)
    if problems:
        print("Draw check FAILED: " + " ".join(problems))
    else:
        print("Draw check passed: the revealed key matches the fairness code and the ranking.")


async def show_outcome(
    http: httpx.AsyncClient, room_id: str, language: str, seen_code: str | None
) -> None:
    results = await checked(await http.get(f"/rooms/{room_id}/results"))
    show_ranking(results)
    show_draw_check(results, seen_code)

    review = await checked(await http.get(f"/rooms/{room_id}/review"))
    print("\nYour answers")
    for item in review["questions"]:
        options = item[f"options_{language}"]
        mine = "no answer" if item["your_choice"] is None else options[item["your_choice"]]
        verdict = "right" if item["is_correct"] else "wrong"
        if item["your_choice"] is None:
            verdict = "empty"
        print(f"{item['position']:>3}. {item[f'text_{language}']}")
        print(
            f"     you: {mine} ({verdict}, {item['points']:+d} points), "
            f"correct: {options[item['correct_index']]}"
        )


async def run(arguments: argparse.Namespace) -> None:
    settings = get_settings()
    if settings.environment != "development":
        raise PlayError("The terminal player only works when ENVIRONMENT is development.")
    resources = build_resources(settings)
    origin = settings.allowed_origins[0]
    try:
        password = await prepare_demo_player(resources, settings)
        async with httpx.AsyncClient(
            base_url=arguments.base_url, headers={"Origin": origin}, timeout=30
        ) as http:
            csrf_token = await sign_in(http, password)
            room = await take_a_seat(http, csrf_token, arguments.size)
            seen_code: str | None = room.get("fairness_code")
            if seen_code:
                print(f"Fairness code for this game: {seen_code}")
            address = arguments.base_url.replace("http", "ws", 1)
            cookie = f"qa_session={http.cookies['qa_session']}"
            async with connect(
                f"{address}/ws/game/{room['id']}",
                origin=Origin(origin),
                additional_headers={"Cookie": cookie},
            ) as socket:
                game = Game(socket, arguments.lang, arguments.auto)
                if room["status"] == "open":
                    await fill_room(resources, uuid.UUID(room["id"]))
                await game.play()
            await show_outcome(http, room["id"], arguments.lang, seen_code)
    finally:
        await resources.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.play", description="Play Quiz Arena in the terminal against bots."
    )
    parser.add_argument("--size", type=int, choices=ROOM_SIZES, default=5)
    parser.add_argument("--lang", choices=("en", "bn"), default="en")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--auto", action="store_true", help="answer at random, for checking")
    arguments = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(run(arguments))
    except PlayError as error:
        print(error, file=sys.stderr)
        return 1
    except (httpx.ConnectError, ConnectionRefusedError) as error:
        print(f"The app is not reachable. Is Docker running? ({error})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

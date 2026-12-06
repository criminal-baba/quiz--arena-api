import argparse
import asyncio
import getpass
import sys

from app.admin import service
from app.core.config import get_settings
from app.core.db import build_engine, build_session_factory
from app.core.errors import AppError
from app.core.resources import build_resources
from app.core.security import PasswordService
from app.game.bots import fill_waiting_rooms
from app.questions.samples import seed_sample_questions


def read_password() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Repeat password: "):
        raise AppError("password_mismatch", "The passwords do not match.")
    return password


async def add_bots() -> str:
    resources = build_resources(get_settings())
    try:
        rooms, bots = await fill_waiting_rooms(resources)
    finally:
        await resources.close()
    if not rooms:
        return "No room has a player waiting. Join a room first, then run this again."
    return f"Added {bots} bots to {rooms} waiting room(s)."


async def run(arguments: argparse.Namespace, password: str) -> str:
    engine = build_engine(get_settings().database_url)
    try:
        async with build_session_factory(engine)() as db:
            if arguments.command == "seed-sample-questions":
                added = await seed_sample_questions(db, get_settings())
                return f"Added {added} sample questions. They are for testing only."
            if arguments.command == "create-admin":
                user = await service.create_super_admin(
                    db,
                    PasswordService(),
                    arguments.username,
                    arguments.display_name or arguments.username,
                    password,
                )
                return f"Super admin '{user.username}' created. Sign in to set up two-factor codes."
            user = await service.reset_admin(db, PasswordService(), arguments.username, password)
            return f"Admin '{user.username}' reset. Sign in to set up two-factor codes again."
    finally:
        await engine.dispose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-admin", help="Create a super admin account")
    create.add_argument("--username", required=True)
    create.add_argument("--display-name")
    reset = commands.add_parser("reset-admin", help="Set a new password and clear two-factor")
    reset.add_argument("--username", required=True)
    commands.add_parser("seed-sample-questions", help="Add test questions (not for production)")
    commands.add_parser("add-bots", help="Fill rooms where a player is waiting (testing only)")
    return parser


def main() -> int:
    arguments = build_parser().parse_args()
    try:
        if arguments.command == "add-bots":
            message = asyncio.run(add_bots())
        else:
            needs_password = arguments.command != "seed-sample-questions"
            message = asyncio.run(run(arguments, read_password() if needs_password else ""))
    except AppError as error:
        print(error.message, file=sys.stderr)
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

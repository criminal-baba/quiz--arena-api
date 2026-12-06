import re
import uuid
from datetime import timedelta

from fastapi import FastAPI

from app.core.resources import Resources
from app.models import Question, UserRole
from app.questions import eligibility
from app.questions.service import count_selectable
from app.questions.text import content_hash
from tests.bank_helpers import add_category, body
from tests.game_helpers import count_rows
from tests.staff_helpers import Staff, staff_member
from tests.test_admin import protected_admin_routes
from tests.test_questions import csv_file, upload


async def subcategory(resources: Resources) -> uuid.UUID:
    top = await add_category(resources, f"Top {uuid.uuid4().hex[:6]}")
    return await add_category(resources, "Part", top)


async def selectable(resources: Resources) -> int:
    async with resources.session_factory() as db:
        return await count_selectable(db, True)


async def add(person: Staff, place: uuid.UUID, text: str, **changes: object) -> dict[str, object]:
    response = await person.client.post("/admin/questions", body(place, text, **changes))
    assert response.status_code == 201, response.text
    made: dict[str, object] = response.json()
    return made


async def test_categories_have_two_levels(app: FastAPI) -> None:
    async with (
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        names = {"name_en": "News", "name_bn": "খবর"}
        top = (await admin.client.post("/admin/categories", names)).json()
        child_body = {"name_en": "Sports", "name_bn": "খেলা", "parent_id": top["id"]}
        child = await admin.client.post("/admin/categories", child_body)
        assert child.status_code == 201
        third = await admin.client.post(
            "/admin/categories", {**child_body, "parent_id": child.json()["id"]}
        )
        assert third.json()["error"]["code"] == "invalid_category"
        loose = await admin.client.post("/admin/questions", body(top["id"], "Straight on top?"))
        assert loose.json()["error"]["code"] == "invalid_category"
        assert (await moderator.client.post("/admin/categories", names)).status_code == 403


async def test_a_moderator_question_waits_for_approval(app: FastAPI, resources: Resources) -> None:
    place = await subcategory(resources)
    async with (
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        made = await add(moderator, place, "Which river is longest?")
        assert made["status"] == "pending"
        assert await selectable(resources) == 0
        path = f"/admin/questions/{made['id']}"
        assert (await moderator.client.post(f"{path}/approve")).status_code == 403
        waiting = (await admin.client.get("/admin/questions?needs_review=true")).json()
        assert waiting["total"] == 1
        approved = await admin.client.post(f"{path}/approve")
        assert approved.json()["status"] == "active"
        assert await selectable(resources) == 1


async def test_a_moderator_edit_does_not_touch_the_live_question(
    app: FastAPI, resources: Resources
) -> None:
    place = await subcategory(resources)
    async with (
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.MODERATOR) as moderator,
        staff_member(app, UserRole.MODERATOR) as other,
    ):
        path = f"/admin/questions/{(await add(admin, place, 'Which sea is saltiest?'))['id']}"
        proposed = (await moderator.client.send("PATCH", path, {"correct_index": 2})).json()
        assert (proposed["correct_index"], proposed["status"]) == (0, "active")
        assert proposed["proposed_changes"] == {"correct_index": 2}
        assert await selectable(resources) == 1
        clash = await other.client.send("PATCH", path, {"difficulty": "hard"})
        assert clash.json()["error"]["code"] == "change_waiting"
        retire = await moderator.client.send("PATCH", path, {"status": "retired"})
        assert retire.status_code == 403

        approved = (await admin.client.post(f"{path}/approve")).json()
        assert (approved["correct_index"], approved["proposed_changes"]) == (2, None)

        await moderator.client.send("PATCH", path, {"difficulty": "hard"})
        rejected = (await admin.client.post(f"{path}/reject")).json()
        assert (rejected["difficulty"], rejected["proposed_changes"]) == ("easy", None)
        nothing = await admin.client.post(f"{path}/approve")
        assert nothing.json()["error"]["code"] == "nothing_to_review"


async def test_similar_questions_are_flagged_and_held(app: FastAPI, resources: Resources) -> None:
    place = await subcategory(resources)
    options = ["Tokyo", "Seoul", "Dhaka", "Paris"]
    async with staff_member(app, UserRole.ADMIN) as admin:
        await add(admin, place, "What is the capital city of Japan?", options_en=options)
        await add(
            admin,
            place,
            "What is the capital city of France?",
            options_en=options,
            correct_index=3,
        )
        assert (await admin.client.get("/admin/questions/duplicates")).json()["total"] == 0
        assert await selectable(resources) == 2

        newer = await add(admin, place, "Which city is the capital of Japan?", options_en=options)
        found = (await admin.client.get("/admin/questions/duplicates")).json()
        assert found["total"] == 1
        pair = found["items"][0]
        assert (pair["question"]["id"], pair["same_answer"]) == (newer["id"], True)
        assert await selectable(resources) == 2

        kept = await admin.client.post(f"/admin/questions/duplicates/{pair['id']}/dismiss")
        assert kept.json()["status"] == "dismissed"
        assert await selectable(resources) == 3

        copy = await add(admin, place, "What is the capital city of Japan now?", options_en=options)
        pairs = (await admin.client.get("/admin/questions/duplicates")).json()["items"]
        for item in pairs:
            await admin.client.post(f"/admin/questions/duplicates/{item['id']}/confirm")
        retired = (await admin.client.get(f"/admin/questions/{copy['id']}")).json()
        assert retired["status"] == "retired"


def test_punctuation_is_ignored_but_maths_is_not() -> None:
    assert content_hash("What is the capital of Japan?") == content_hash(
        "what is the  capital of japan"
    )
    assert content_hash("What is 2 + 2?") != content_hash("What is 2 - 2?")
    assert content_hash("Is it 1.5?") != content_hash("Is it 15?")


async def test_only_current_news_expires(app: FastAPI, resources: Resources) -> None:
    place = await subcategory(resources)
    soon = (eligibility.today() + timedelta(days=10)).isoformat()
    far = (eligibility.today() + timedelta(days=400)).isoformat()
    async with staff_member(app, UserRole.ADMIN) as admin:

        async def attempt(**changes: object) -> int:
            text = f"News {uuid.uuid4().hex}?"
            response = await admin.client.post("/admin/questions", body(place, text, **changes))
            return response.status_code

        assert await attempt(kind="current") == 422
        assert await attempt(kind="normal", expires_on=soon) == 422
        assert await attempt(kind="current", expires_on=far) == 422
        assert await attempt(kind="current", expires_on=soon) == 201
        made = await add(admin, place, "Who won today?", kind="current", expires_on=soon)
        path = f"/admin/questions/{made['id']}"
        kept = await admin.client.send("PATCH", path, {"kind": "important"})
        assert (kept.json()["kind"], kept.json()["expires_on"]) == ("important", None)


async def test_a_trial_import_saves_nothing_but_reports_duplicates(
    app: FastAPI, resources: Resources
) -> None:
    top = await add_category(resources, "General")
    await add_category(resources, "Basics", top)
    tail = "1,2,3,4,১,২,৩,৪,B"
    rows = csv_file(
        f"General,Basics,easy,Which number is the smallest even one?,কোন সংখ্যা?,{tail}",
        f"General,Basics,easy,Which number is the smallest even number?,কোনটি জোড়?,{tail}",
    )
    async with staff_member(app, UserRole.MODERATOR) as moderator:
        trial = (await upload(moderator.client, rows, "?dry_run=true")).json()
        assert (trial["imported"], trial["possible_duplicates"]) == (2, 1)
        assert await count_rows(resources, Question) == 0
        done = (await upload(moderator.client, rows)).json()
        assert done["imported"] == 2
    assert await count_rows(resources, Question, Question.status == "pending") == 2


SUPER_ONLY = {("PATCH", "/admin/settings/game"), ("PUT", "/admin/maintenance")}
ADMINS_ONLY_PREFIXES = (
    "/admin/rooms",
    "/admin/simulator",
    "/admin/staff",
    "/admin/questions/duplicates",
    "/admin/settings",
    "/admin/maintenance",
    "/admin/announcements",
    "/admin/reports",
)
ADMINS_ONLY = {
    ("POST", "/admin/categories"),
    ("PATCH", "/admin/categories/{category_id}"),
    ("POST", "/admin/questions/{question_id}/approve"),
    ("POST", "/admin/questions/{question_id}/reject"),
    ("POST", "/admin/players/lookup"),
    ("PATCH", "/admin/players/{player_id}"),
}
NEEDS_RIGHT = {
    ("POST", "/admin/coins/adjust"),
    ("POST", "/admin/players/{player_id}/coins"),
}


def allowed_roles(method: str, path: str) -> set[UserRole]:
    if (method, path) in SUPER_ONLY | NEEDS_RIGHT:
        return {UserRole.SUPER_ADMIN}
    if (method, path) in ADMINS_ONLY or path.startswith(ADMINS_ONLY_PREFIXES):
        return {UserRole.SUPER_ADMIN, UserRole.ADMIN}
    return {UserRole.SUPER_ADMIN, UserRole.ADMIN, UserRole.MODERATOR}


async def test_every_admin_route_checks_the_role(app: FastAPI) -> None:
    routes = [
        (method, path)
        for method, path in protected_admin_routes(app)
        if path != "/admin/me/password"
    ]
    assert set(routes) >= SUPER_ONLY | ADMINS_ONLY | NEEDS_RIGHT
    async with (
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        people = {
            UserRole.SUPER_ADMIN: boss,
            UserRole.ADMIN: admin,
            UserRole.MODERATOR: moderator,
        }
        for method, template in routes:
            path = re.sub(r"\{permission\}", "adjust_coins", template)
            path = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
            for role, person in people.items():
                response = await person.client.send(
                    method, path, key=uuid.uuid4().hex if method == "POST" else None
                )
                refused = (
                    response.status_code == 403
                    and response.json()["error"]["code"] == "not_allowed"
                )
                expected = role not in allowed_roles(method, template)
                assert refused is expected, f"{role} {method} {template}: {response.text}"

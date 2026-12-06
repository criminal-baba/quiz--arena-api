from typing import Any

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.core.resources import Resources
from app.models import AuditEvent, Question
from app.questions.importer import MAX_BYTES, REQUIRED_COLUMNS
from app.questions.samples import seed_sample_questions
from app.questions.service import count_selectable
from tests.conftest import build_settings
from tests.game_helpers import count_rows, seed_questions
from tests.helpers import ApiClient, enroll_admin


async def make_category(client: ApiClient, name: str = "General") -> str:
    top = await client.post("/admin/categories", {"name_en": name, "name_bn": "সাধারণ"})
    assert top.status_code == 201, top.text
    response = await client.post(
        "/admin/categories",
        {"name_en": "Basics", "name_bn": "মৌলিক", "parent_id": top.json()["id"]},
    )
    assert response.status_code == 201, response.text
    category_id: str = response.json()["id"]
    return category_id


def question_body(category_id: str, **changes: Any) -> dict[str, Any]:
    return {
        "subcategory_id": category_id,
        "difficulty": "easy",
        "text_en": "What is 2 + 2?",
        "text_bn": "২ + ২ = কত?",
        "options_en": ["3", "4", "5", "6"],
        "options_bn": ["৩", "৪", "৫", "৬"],
        "correct_index": 1,
        **changes,
    }


async def upload(client: ApiClient, content: str | bytes, query: str = "") -> Any:
    token = await client.csrf(admin=True)
    return await client.http.post(
        f"/admin/questions/import{query}",
        content=content.encode() if isinstance(content, str) else content,
        headers={"X-CSRF-Token": token, "Content-Type": "text/csv"},
    )


def csv_file(*rows: str) -> str:
    return "\n".join([",".join(REQUIRED_COLUMNS), *rows]) + "\n"


GOOD_ROW = "General,Basics,easy,Which number is even?,কোনটি জোড়?,1,2,3,5,১,২,৩,৫,B"


async def test_create_edit_and_retire(client: ApiClient, resources: Resources) -> None:
    await enroll_admin(client, resources)
    category_id = await make_category(client)
    created = await client.post("/admin/questions", question_body(category_id))
    assert created.status_code == 201, created.text
    path = f"/admin/questions/{created.json()['id']}"

    edited = await client.send("PATCH", path, {"difficulty": "hard", "correct_index": 2})
    assert (edited.json()["difficulty"], edited.json()["correct_index"]) == ("hard", 2)
    async with resources.session_factory() as db:
        assert await count_selectable(db, True) == 1

    retired = await client.send("PATCH", path, {"status": "retired"})
    assert retired.json()["status"] == "retired"
    async with resources.session_factory() as db:
        assert await count_selectable(db, True) == 0
        actions = set((await db.execute(select(AuditEvent.action))).scalars())
    assert {"category.created", "question.created", "question.updated"} <= actions


async def test_question_rules(client: ApiClient, resources: Resources) -> None:
    await enroll_admin(client, resources)
    category_id = await make_category(client)
    same = await client.post(
        "/admin/questions", question_body(category_id, options_en=["4", "4", "5", "6"])
    )
    three = await client.post(
        "/admin/questions", question_body(category_id, options_en=["3", "4", "5"])
    )
    no_bangla = await client.post("/admin/questions", question_body(category_id, text_bn=""))
    assert same.status_code == three.status_code == no_bangla.status_code == 422

    first = await client.post("/admin/questions", question_body(category_id))
    again = await client.post(
        "/admin/questions", question_body(category_id, text_en="what  is 2 + 2?")
    )
    assert again.json()["error"]["code"] == "duplicate_question"
    broken = await client.send(
        "PATCH",
        f"/admin/questions/{first.json()['id']}",
        {"options_bn": ["৩", "৩", "৫", "৬"]},
    )
    assert broken.status_code == 422
    duplicate = await client.post("/admin/categories", {"name_en": "general", "name_bn": "সাধারণ"})
    assert duplicate.json()["error"]["code"] == "duplicate_category"


async def test_inactive_category_removes_its_questions(
    client: ApiClient, resources: Resources
) -> None:
    await enroll_admin(client, resources)
    category_id = await make_category(client)
    await client.post("/admin/questions", question_body(category_id))
    await client.send("PATCH", f"/admin/categories/{category_id}", {"is_active": False})
    async with resources.session_factory() as db:
        assert await count_selectable(db, True) == 0


async def test_import_reports_each_bad_row(client: ApiClient, resources: Resources) -> None:
    await enroll_admin(client, resources)
    await make_category(client)
    content = csv_file(
        GOOD_ROW,
        "Nope,Basics,easy,Unknown category?,অজানা?,1,2,3,4,১,২,৩,৪,A",
        "General,Basics,extreme,Bad difficulty?,কঠিন?,1,2,3,4,১,২,৩,৪,A",
        "General,Basics,easy,Bad letter?,ভুল?,1,2,3,4,১,২,৩,৪,Z",
        GOOD_ROW,
    )
    trial = await upload(client, content, "?dry_run=true")
    assert trial.json()["imported"] == 1
    assert await count_rows(resources, Question) == 0

    report = (await upload(client, content)).json()
    assert (report["total_rows"], report["imported"]) == (5, 1)
    assert [error["row"] for error in report["errors"]] == [3, 4, 5, 6]
    assert await count_rows(resources, Question) == 1


@pytest.mark.parametrize(
    ("content", "status", "code"),
    [
        ("category,text_en\nGeneral,Hi\n", 422, "invalid_csv"),
        (b"\xff\xfe\x00bad", 422, "invalid_csv"),
        (b"x" * (MAX_BYTES + 1), 413, "file_too_large"),
    ],
)
async def test_import_refuses_unreadable_files(
    client: ApiClient, resources: Resources, content: str | bytes, status: int, code: str
) -> None:
    await enroll_admin(client, resources)
    response = await upload(client, content)
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)


async def test_sample_questions_load_once_and_never_in_production(
    resources: Resources,
) -> None:
    await seed_questions(resources)
    async with resources.session_factory() as db:
        assert await seed_sample_questions(db, resources.settings) == 0
        assert await count_selectable(db, True) == 30
        assert await count_selectable(db, False) == 0
        production = build_settings().model_copy(update={"environment": "production"})
        with pytest.raises(AppError, match="not allowed in production"):
            await seed_sample_questions(db, production)

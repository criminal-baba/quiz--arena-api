import csv
import io
import uuid

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record_event
from app.core.config import Settings
from app.core.errors import AppError
from app.models import User
from app.questions import categories, service
from app.schemas.questions import ImportReport, ImportRowError, QuestionIn

MAX_BYTES = 1_000_000
MAX_ROWS = 1000
LETTERS = ("A", "B", "C", "D")
YES = ("yes", "true", "1")
NO = ("", "no", "false", "0")
OPTION_COLUMNS = {
    language: [f"option_{letter.lower()}_{language}" for letter in LETTERS]
    for language in ("en", "bn")
}
REQUIRED_COLUMNS = (
    "category",
    "subcategory",
    "difficulty",
    "text_en",
    "text_bn",
    *OPTION_COLUMNS["en"],
    *OPTION_COLUMNS["bn"],
    "correct",
)


def read_rows(content: bytes) -> list[tuple[int, dict[str, str]]]:
    if len(content) > MAX_BYTES:
        raise AppError("file_too_large", "The CSV file is larger than 1 MB.", 413)
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise AppError("invalid_csv", "Save the file as UTF-8 CSV.", 422) from error
    reader = csv.DictReader(io.StringIO(text, newline=""))
    missing = [name for name in REQUIRED_COLUMNS if name not in (reader.fieldnames or [])]
    if missing:
        raise AppError("invalid_csv", f"Missing columns: {', '.join(missing)}.", 422)
    rows: list[tuple[int, dict[str, str]]] = []
    try:
        for row in reader:
            rows.append((reader.line_num, row))
            if len(rows) > MAX_ROWS:
                raise AppError("too_many_rows", f"Import at most {MAX_ROWS} rows.", 413)
    except csv.Error as error:
        raise AppError("invalid_csv", "The CSV file could not be read.", 422) from error
    return rows


def parse_row(row: dict[str, str], subcategory_id: uuid.UUID) -> QuestionIn:
    letter = (row.get("correct") or "").strip().upper()
    if letter not in LETTERS:
        raise ValueError("correct must be A, B, C or D")
    pick = (row.get("pick") or "").strip().lower()
    if pick not in YES + NO:
        raise ValueError("pick must be yes or no")
    return QuestionIn.model_validate(
        {
            "subcategory_id": subcategory_id,
            "difficulty": (row.get("difficulty") or "").strip().lower(),
            "kind": (row.get("type") or "").strip().lower() or "normal",
            "expires_on": (row.get("expires_on") or "").strip() or None,
            "admin_pick": pick in YES,
            "text_en": row.get("text_en") or "",
            "text_bn": row.get("text_bn") or "",
            "options_en": [row.get(name) or "" for name in OPTION_COLUMNS["en"]],
            "options_bn": [row.get(name) or "" for name in OPTION_COLUMNS["bn"]],
            "correct_index": LETTERS.index(letter),
        }
    )


def describe(error: ValueError) -> str:
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{'.'.join(str(part) for part in item['loc']) or 'row'}: {item['msg']}"
            for item in error.errors()
        )
    return str(error)


async def find_subcategory(db: AsyncSession, row: dict[str, str]) -> uuid.UUID:
    parent = await categories.find_by_name(db, row.get("category") or "", None)
    if parent is None:
        raise ValueError("category: unknown or inactive")
    child = await categories.find_by_name(db, row.get("subcategory") or "", parent.id)
    if child is None:
        raise ValueError("subcategory: unknown or inactive")
    return child.id


async def import_questions(
    db: AsyncSession,
    settings: Settings,
    content: bytes,
    *,
    actor: User | None,
    dry_run: bool = False,
    is_sample: bool = False,
) -> ImportReport:
    rows = read_rows(content)
    errors: list[ImportRowError] = []
    imported = 0
    flagged = 0
    trial = await db.begin_nested()
    for number, row in rows:
        try:
            data = parse_row(row, await find_subcategory(db, row))
            _, matches = await service.add_question(db, settings, data, actor, is_sample=is_sample)
        except ValueError as error:
            errors.append(ImportRowError(row=number, message=describe(error)))
            continue
        except AppError as error:
            message = "text_en: duplicate question"
            if error.code != "duplicate_question":
                message = error.message
            errors.append(ImportRowError(row=number, message=message))
            continue
        imported += 1
        flagged += 1 if matches else 0
    if dry_run:
        await trial.rollback()
    else:
        await trial.commit()
        if imported:
            record_event(
                db,
                "questions.imported",
                actor_user_id=actor.id if actor else None,
                details={"imported": imported, "rejected": len(errors)},
            )
    return ImportReport(
        total_rows=len(rows),
        imported=imported,
        possible_duplicates=flagged,
        dry_run=dry_run,
        errors=errors,
    )

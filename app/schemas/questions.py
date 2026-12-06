import uuid
from datetime import date, datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.models import Difficulty, QuestionKind, QuestionStatus
from app.schemas.auth import RequestModel

CategoryName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
QuestionText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)
]
OptionText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Options = Annotated[list[OptionText], Field(min_length=4, max_length=4)]


class CategoryIn(RequestModel):
    name_en: CategoryName
    name_bn: CategoryName
    parent_id: uuid.UUID | None = None


class CategoryUpdate(RequestModel):
    name_en: CategoryName | None = None
    name_bn: CategoryName | None = None
    is_active: bool | None = None


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    parent_id: uuid.UUID | None
    name_en: str
    name_bn: str
    is_active: bool


class QuestionIn(RequestModel):
    subcategory_id: uuid.UUID
    difficulty: Difficulty
    kind: QuestionKind = QuestionKind.NORMAL
    expires_on: date | None = None
    admin_pick: bool = False
    text_en: QuestionText
    text_bn: QuestionText
    options_en: Options
    options_bn: Options
    correct_index: Annotated[int, Field(ge=0, le=3)]

    @model_validator(mode="after")
    def check_question(self) -> Self:
        for options in (self.options_en, self.options_bn):
            if len({option.casefold() for option in options}) != len(options):
                raise ValueError("the four options must be different")
        if (self.kind == QuestionKind.CURRENT) != (self.expires_on is not None):
            raise ValueError("current news needs an expiry date, and no other type has one")
        return self


class QuestionUpdate(RequestModel):
    subcategory_id: uuid.UUID | None = None
    difficulty: Difficulty | None = None
    kind: QuestionKind | None = None
    expires_on: date | None = None
    admin_pick: bool | None = None
    text_en: QuestionText | None = None
    text_bn: QuestionText | None = None
    options_en: Options | None = None
    options_bn: Options | None = None
    correct_index: Annotated[int | None, Field(ge=0, le=3)] = None
    status: Literal["active", "retired"] | None = None


class QuestionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    subcategory_id: uuid.UUID
    difficulty: str
    kind: str
    expires_on: date | None
    admin_pick: bool
    text_en: str
    text_bn: str
    options_en: list[str]
    options_bn: list[str]
    correct_index: int
    status: QuestionStatus
    is_sample: bool
    created_by: uuid.UUID | None
    proposed_changes: dict[str, object] | None
    proposed_by: uuid.UUID | None
    used_at: datetime | None
    created_at: datetime


class QuestionPage(BaseModel):
    items: list[QuestionOut]
    total: int


class DuplicateOut(BaseModel):
    id: uuid.UUID
    similarity: float
    same_answer: bool
    status: str
    question: QuestionOut
    other: QuestionOut


class DuplicatePage(BaseModel):
    items: list[DuplicateOut]
    total: int


class ImportRowError(BaseModel):
    row: int
    message: str


class ImportReport(BaseModel):
    total_rows: int
    imported: int
    possible_duplicates: int
    dry_run: bool
    errors: list[ImportRowError]

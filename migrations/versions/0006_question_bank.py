import hashlib
import re
from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYMBOLS = re.compile(r"[?!¿।\"'\u201c\u201d\u2018\u2019`()\[\]{}]")
SEPARATORS = re.compile(r"(?<![0-9])[.,:;]|[.,:;](?![0-9])")


def normalize(value: str) -> str:
    cleaned = SEPARATORS.sub(" ", SYMBOLS.sub(" ", value.casefold()))
    return " ".join(cleaned.split())


def timestamp(name: str) -> sa.Column[datetime]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    upgrade_categories()
    upgrade_questions()
    create_duplicates()
    create_exposures()
    create_game_settings()
    record_past_use()


def upgrade_categories() -> None:
    op.add_column("categories", sa.Column("parent_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_categories_parent_id_categories"),
        "categories",
        "categories",
        ["parent_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.drop_constraint(op.f("uq_categories_name_en"), "categories")
    op.create_unique_constraint(
        op.f("uq_categories_parent_id_name_en"),
        "categories",
        ["parent_id", "name_en"],
        postgresql_nulls_not_distinct=True,
    )
    op.execute(
        """
        INSERT INTO categories (id, parent_id, name_en, name_bn, is_active)
        SELECT gen_random_uuid(), top.id, 'General', 'সাধারণ', true
        FROM categories AS top
        WHERE EXISTS (SELECT 1 FROM questions WHERE questions.category_id = top.id)
        """
    )
    op.execute(
        """
        UPDATE questions SET category_id = child.id
        FROM categories AS child
        WHERE child.parent_id = questions.category_id
        """
    )


def upgrade_questions() -> None:
    op.alter_column("questions", "category_id", new_column_name="subcategory_id")
    op.execute("ALTER INDEX ix_questions_category_id RENAME TO ix_questions_subcategory_id")
    op.execute(
        "ALTER TABLE questions RENAME CONSTRAINT fk_questions_category_id_categories "
        "TO fk_questions_subcategory_id_categories"
    )
    columns: tuple[sa.Column[object], ...] = (
        sa.Column("kind", sa.String(10), server_default="normal", nullable=False),
        sa.Column("expires_on", sa.Date(), nullable=True),
        sa.Column("admin_pick", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("search_text", sa.String(500), nullable=True),
        sa.Column("answer_key", sa.String(200), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("proposed_changes", postgresql.JSONB(), nullable=True),
        sa.Column("proposed_by", sa.Uuid(), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reserved_round_id", sa.Uuid(), nullable=True),
        sa.Column("shuffle_key", sa.Float(), server_default=sa.text("random()"), nullable=False),
    )
    for column in columns:
        op.add_column("questions", column)
    fill_search_columns()
    op.alter_column("questions", "search_text", nullable=False)
    op.alter_column("questions", "answer_key", nullable=False)
    for name, table, target, rule in (
        ("created_by", "users", "id", "RESTRICT"),
        ("proposed_by", "users", "id", "RESTRICT"),
        ("reserved_round_id", "rounds", "id", "SET NULL"),
    ):
        op.create_foreign_key(
            op.f(f"fk_questions_{name}_{table}"),
            "questions",
            table,
            [name],
            [target],
            ondelete=rule,
        )
    op.drop_constraint(op.f("ck_questions_status_valid"), "questions")
    op.create_check_constraint(
        op.f("ck_questions_status_valid"),
        "questions",
        "status IN ('active', 'retired', 'pending', 'rejected')",
    )
    op.create_check_constraint(
        op.f("ck_questions_kind_valid"), "questions", "kind IN ('normal', 'current', 'important')"
    )
    op.create_check_constraint(
        op.f("ck_questions_expiry_for_current"),
        "questions",
        "(kind = 'current') = (expires_on IS NOT NULL)",
    )
    for name, where in (
        ("ix_questions_fresh", "status = 'active' AND used_at IS NULL"),
        ("ix_questions_used", "status = 'active' AND used_at IS NOT NULL"),
        ("ix_questions_important", "status = 'active' AND kind = 'important'"),
    ):
        op.create_index(
            name,
            "questions",
            ["subcategory_id", "difficulty", "shuffle_key"],
            postgresql_where=sa.text(where),
        )
    op.create_index(
        "ix_questions_reserved",
        "questions",
        ["reserved_round_id"],
        postgresql_where=sa.text("reserved_round_id IS NOT NULL"),
    )
    op.create_index(
        "ix_questions_search_text",
        "questions",
        ["search_text"],
        postgresql_using="gin",
        postgresql_ops={"search_text": "gin_trgm_ops"},
    )


def fill_search_columns() -> None:
    connection = op.get_bind()
    rows = connection.execute(
        sa.text("SELECT id, text_en, options_en, correct_index, content_hash FROM questions")
    ).all()
    taken = {row.content_hash for row in rows}
    for row in rows:
        search_text = normalize(row.text_en)
        digest = hashlib.sha256((search_text or row.text_en.casefold()).encode()).hexdigest()
        if digest in taken:
            digest = row.content_hash
        taken.add(digest)
        connection.execute(
            sa.text(
                "UPDATE questions SET search_text = :search_text, answer_key = :answer_key, "
                "content_hash = :digest WHERE id = :id"
            ),
            {
                "search_text": search_text[:500],
                "answer_key": normalize(row.options_en[row.correct_index])[:200],
                "digest": digest,
                "id": row.id,
            },
        )


def create_duplicates() -> None:
    op.create_table(
        "question_duplicates",
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("other_id", sa.Uuid(), nullable=False),
        sa.Column("similarity", sa.Float(), nullable=False),
        sa.Column("same_answer", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(10), server_default="open", nullable=False),
        sa.Column("resolved_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        timestamp("created_at"),
        sa.CheckConstraint(
            "status IN ('open', 'dismissed', 'confirmed')",
            name=op.f("ck_question_duplicates_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
            name=op.f("fk_question_duplicates_question_id_questions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["other_id"],
            ["questions.id"],
            name=op.f("fk_question_duplicates_other_id_questions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["resolved_by"],
            ["users.id"],
            name=op.f("fk_question_duplicates_resolved_by_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_question_duplicates")),
        sa.UniqueConstraint(
            "question_id", "other_id", name=op.f("uq_question_duplicates_question_id_other_id")
        ),
    )
    op.create_index(op.f("ix_question_duplicates_other_id"), "question_duplicates", ["other_id"])
    op.create_index(op.f("ix_question_duplicates_status"), "question_duplicates", ["status"])


def create_exposures() -> None:
    op.create_table(
        "question_exposures",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("round_id", sa.Uuid(), nullable=False),
        timestamp("seen_at"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_question_exposures_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
            name=op.f("fk_question_exposures_question_id_questions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["round_id"],
            ["rounds.id"],
            name=op.f("fk_question_exposures_round_id_rounds"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "question_id", name=op.f("pk_question_exposures")),
    )
    op.create_index(
        op.f("ix_question_exposures_question_id"), "question_exposures", ["question_id"]
    )


def create_game_settings() -> None:
    op.create_table(
        "game_settings",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("repeat_mode", sa.String(16), server_default="once", nullable=False),
        sa.Column("admin_pick_slots", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("private_games_per_day", sa.Integer(), server_default="100", nullable=False),
        sa.Column("low_stock_days", sa.Integer(), server_default="14", nullable=False),
        sa.Column("low_stock_minimum", sa.Integer(), server_default="30", nullable=False),
        sa.Column("busy_games_per_day", sa.Integer(), server_default="50", nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        timestamp("updated_at"),
        sa.CheckConstraint("id = 1", name=op.f("ck_game_settings_single_row")),
        sa.CheckConstraint(
            "repeat_mode IN ('once', 'once_per_player')",
            name=op.f("ck_game_settings_repeat_mode_valid"),
        ),
        sa.CheckConstraint(
            "admin_pick_slots BETWEEN 0 AND 15", name=op.f("ck_game_settings_pick_slots_valid")
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_game_settings_updated_by_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_game_settings")),
    )
    op.execute("INSERT INTO game_settings (id) VALUES (1)")


def record_past_use() -> None:
    op.execute(
        """
        UPDATE questions SET used_at = seen.first_seen
        FROM (
            SELECT item.question_id, min(room.started_at) AS first_seen
            FROM round_questions AS item
            JOIN rounds AS room ON room.id = item.round_id
            WHERE room.started_at IS NOT NULL
            GROUP BY item.question_id
        ) AS seen
        WHERE questions.id = seen.question_id AND NOT questions.is_sample
        """
    )
    op.execute(
        """
        INSERT INTO question_exposures (user_id, question_id, round_id, seen_at)
        SELECT seat.user_id, item.question_id, room.id, room.started_at
        FROM round_questions AS item
        JOIN rounds AS room ON room.id = item.round_id
        JOIN registrations AS seat ON seat.round_id = room.id AND seat.status <> 'left'
        JOIN users AS player ON player.id = seat.user_id AND NOT player.is_bot
        JOIN questions AS question ON question.id = item.question_id AND NOT question.is_sample
        WHERE room.started_at IS NOT NULL
        ORDER BY room.started_at
        ON CONFLICT (user_id, question_id) DO NOTHING
        """
    )
    op.execute(
        """
        UPDATE questions SET reserved_round_id = item.round_id
        FROM round_questions AS item
        JOIN rounds AS room ON room.id = item.round_id
        WHERE questions.id = item.question_id AND NOT questions.is_sample
          AND room.status IN ('open', 'ready', 'running')
        """
    )


def downgrade() -> None:
    op.drop_table("game_settings")
    op.drop_table("question_exposures")
    op.drop_table("question_duplicates")
    for name in (
        "ix_questions_search_text",
        "ix_questions_reserved",
        "ix_questions_important",
        "ix_questions_used",
        "ix_questions_fresh",
    ):
        op.drop_index(name, table_name="questions")
    op.drop_constraint(op.f("ck_questions_expiry_for_current"), "questions")
    op.drop_constraint(op.f("ck_questions_kind_valid"), "questions")
    op.drop_constraint(op.f("ck_questions_status_valid"), "questions")
    op.execute("UPDATE questions SET status = 'retired' WHERE status IN ('pending', 'rejected')")
    op.create_check_constraint(
        op.f("ck_questions_status_valid"), "questions", "status IN ('active', 'retired')"
    )
    for name in (
        "shuffle_key",
        "reserved_round_id",
        "used_at",
        "proposed_by",
        "proposed_changes",
        "created_by",
        "answer_key",
        "search_text",
        "admin_pick",
        "expires_on",
        "kind",
    ):
        op.drop_column("questions", name)
    op.alter_column("questions", "subcategory_id", new_column_name="category_id")
    op.execute("ALTER INDEX ix_questions_subcategory_id RENAME TO ix_questions_category_id")
    op.execute(
        "ALTER TABLE questions RENAME CONSTRAINT fk_questions_subcategory_id_categories "
        "TO fk_questions_category_id_categories"
    )
    op.execute(
        """
        UPDATE questions SET category_id = child.parent_id
        FROM categories AS child
        WHERE child.id = questions.category_id AND child.parent_id IS NOT NULL
        """
    )
    op.execute("DELETE FROM categories WHERE parent_id IS NOT NULL")
    op.drop_constraint(op.f("uq_categories_parent_id_name_en"), "categories")
    op.create_unique_constraint(op.f("uq_categories_name_en"), "categories", ["name_en"])
    op.drop_constraint(op.f("fk_categories_parent_id_categories"), "categories")
    op.drop_column("categories", "parent_id")

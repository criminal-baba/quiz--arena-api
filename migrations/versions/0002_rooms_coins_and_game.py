from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "categories",
        sa.Column("name_en", sa.String(length=80), nullable=False),
        sa.Column("name_bn", sa.String(length=80), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_categories")),
        sa.UniqueConstraint("name_en", name=op.f("uq_categories_name_en")),
    )
    op.create_table(
        "idempotency_keys",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=120), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("response_status", sa.SmallInteger(), nullable=True),
        sa.Column("response_body", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_idempotency_keys_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_idempotency_keys")),
        sa.UniqueConstraint("user_id", "key", name=op.f("uq_idempotency_keys_user_id_key")),
    )
    op.create_table(
        "questions",
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("difficulty", sa.String(length=8), nullable=False),
        sa.Column("text_en", sa.String(length=500), nullable=False),
        sa.Column("text_bn", sa.String(length=500), nullable=False),
        sa.Column("options_en", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("options_bn", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("correct_index", sa.SmallInteger(), nullable=False),
        sa.Column("status", sa.String(length=8), server_default="active", nullable=False),
        sa.Column("is_sample", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "difficulty IN ('easy', 'medium', 'hard')", name=op.f("ck_questions_difficulty_valid")
        ),
        sa.CheckConstraint(
            "status IN ('active', 'retired')", name=op.f("ck_questions_status_valid")
        ),
        sa.CheckConstraint(
            "correct_index BETWEEN 0 AND 3", name=op.f("ck_questions_correct_index_valid")
        ),
        sa.CheckConstraint(
            "jsonb_array_length(options_en) = 4 AND jsonb_array_length(options_bn) = 4",
            name=op.f("ck_questions_four_options"),
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_questions_category_id_categories"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_questions")),
        sa.UniqueConstraint("content_hash", name=op.f("uq_questions_content_hash")),
    )
    op.create_index(op.f("ix_questions_category_id"), "questions", ["category_id"], unique=False)
    op.create_index(op.f("ix_questions_status"), "questions", ["status"], unique=False)
    op.create_table(
        "rounds",
        sa.Column("size", sa.SmallInteger(), nullable=False),
        sa.Column("status", sa.String(length=10), server_default="open", nullable=False),
        sa.Column("entry_fee", sa.Integer(), nullable=False),
        sa.Column("seats_taken", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("auto_managed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("has_bots", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "questions_locked", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("filled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_reason", sa.String(length=32), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('open', 'ready', 'running', 'finished', 'cancelled')",
            name=op.f("ck_rounds_status_valid"),
        ),
        sa.CheckConstraint("entry_fee >= 0", name=op.f("ck_rounds_entry_fee_not_negative")),
        sa.CheckConstraint(
            "seats_taken BETWEEN 0 AND size", name=op.f("ck_rounds_seats_within_size")
        ),
        sa.CheckConstraint("size IN (5, 10, 20, 50, 100)", name=op.f("ck_rounds_size_valid")),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_rounds_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rounds")),
    )
    op.create_index(op.f("ix_rounds_status"), "rounds", ["status"], unique=False)
    op.create_index(
        "uq_rounds_one_open_auto_room",
        "rounds",
        ["size"],
        unique=True,
        postgresql_where=sa.text("status = 'open' AND auto_managed"),
    )
    op.create_table(
        "answers",
        sa.Column("round_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("choice", sa.SmallInteger(), nullable=False),
        sa.Column("is_correct", sa.Boolean(), nullable=False),
        sa.Column("elapsed_ms", sa.Integer(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint("choice BETWEEN 0 AND 3", name=op.f("ck_answers_choice_valid")),
        sa.CheckConstraint("elapsed_ms >= 0", name=op.f("ck_answers_elapsed_not_negative")),
        sa.CheckConstraint("position BETWEEN 1 AND 15", name=op.f("ck_answers_position_valid")),
        sa.ForeignKeyConstraint(
            ["round_id"],
            ["rounds.id"],
            name=op.f("fk_answers_round_id_rounds"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_answers_user_id_users"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_answers")),
        sa.UniqueConstraint(
            "round_id", "user_id", "position", name=op.f("uq_answers_round_id_user_id_position")
        ),
    )
    op.create_index(op.f("ix_answers_user_id"), "answers", ["user_id"], unique=False)
    op.create_table(
        "coin_ledger",
        sa.Column("sequence", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("reference", sa.String(length=120), nullable=False),
        sa.Column("round_id", sa.Uuid(), nullable=True),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('signup_grant', 'entry_charge', 'entry_refund', 'admin_adjustment')",
            name=op.f("ck_coin_ledger_kind_valid"),
        ),
        sa.CheckConstraint("amount <> 0", name=op.f("ck_coin_ledger_amount_not_zero")),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_coin_ledger_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["round_id"],
            ["rounds.id"],
            name=op.f("fk_coin_ledger_round_id_rounds"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_coin_ledger_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_coin_ledger")),
        sa.UniqueConstraint("reference", name=op.f("uq_coin_ledger_reference")),
        sa.UniqueConstraint("sequence", name=op.f("uq_coin_ledger_sequence")),
    )
    op.create_index(op.f("ix_coin_ledger_round_id"), "coin_ledger", ["round_id"], unique=False)
    op.create_index(op.f("ix_coin_ledger_user_id"), "coin_ledger", ["user_id"], unique=False)
    op.create_table(
        "registrations",
        sa.Column("round_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=10), server_default="joined", nullable=False),
        sa.Column("fee_paid", sa.Integer(), nullable=False),
        sa.Column(
            "joined_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "status IN ('joined', 'left', 'refunded')", name=op.f("ck_registrations_status_valid")
        ),
        sa.ForeignKeyConstraint(
            ["round_id"],
            ["rounds.id"],
            name=op.f("fk_registrations_round_id_rounds"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_registrations_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registrations")),
    )
    op.create_index(op.f("ix_registrations_round_id"), "registrations", ["round_id"], unique=False)
    op.create_index(op.f("ix_registrations_user_id"), "registrations", ["user_id"], unique=False)
    op.create_index(
        "uq_registrations_one_seat_per_round",
        "registrations",
        ["round_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'joined'"),
    )
    op.create_table(
        "results",
        sa.Column("round_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("correct_count", sa.SmallInteger(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("total_time_ms", sa.Integer(), nullable=False),
        sa.Column("rank", sa.SmallInteger(), nullable=False),
        sa.Column("is_winner", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["round_id"],
            ["rounds.id"],
            name=op.f("fk_results_round_id_rounds"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_results_user_id_users"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_results")),
        sa.UniqueConstraint("round_id", "rank", name=op.f("uq_results_round_id_rank")),
        sa.UniqueConstraint("round_id", "user_id", name=op.f("uq_results_round_id_user_id")),
    )
    op.create_index(op.f("ix_results_user_id"), "results", ["user_id"], unique=False)
    op.create_table(
        "round_questions",
        sa.Column("round_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("text_en", sa.String(length=500), nullable=False),
        sa.Column("text_bn", sa.String(length=500), nullable=False),
        sa.Column("options_en", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("options_bn", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("correct_index", sa.SmallInteger(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "correct_index BETWEEN 0 AND 3", name=op.f("ck_round_questions_correct_index_valid")
        ),
        sa.CheckConstraint(
            "position BETWEEN 1 AND 15", name=op.f("ck_round_questions_position_valid")
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
            name=op.f("fk_round_questions_question_id_questions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["round_id"],
            ["rounds.id"],
            name=op.f("fk_round_questions_round_id_rounds"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_round_questions")),
        sa.UniqueConstraint(
            "round_id", "position", name=op.f("uq_round_questions_round_id_position")
        ),
        sa.UniqueConstraint(
            "round_id", "question_id", name=op.f("uq_round_questions_round_id_question_id")
        ),
    )
    op.create_index(
        op.f("ix_round_questions_question_id"), "round_questions", ["question_id"], unique=False
    )
    op.add_column(
        "users", sa.Column("is_bot", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )

    op.drop_constraint(op.f("ck_users_player_has_verified_phone"), "users")
    op.create_check_constraint(
        op.f("ck_users_player_has_verified_phone"),
        "users",
        "role <> 'player' OR is_bot OR (phone IS NOT NULL AND phone_verified_at IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_users_bot_is_player"), "users", "NOT is_bot OR role = 'player'"
    )
    op.execute(
        """
        CREATE FUNCTION reject_ledger_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'coin_ledger is append-only';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER coin_ledger_append_only
        BEFORE UPDATE OR DELETE ON coin_ledger
        FOR EACH ROW EXECUTE FUNCTION reject_ledger_change()
        """
    )
    op.execute(
        """
        CREATE TRIGGER coin_ledger_no_truncate
        BEFORE TRUNCATE ON coin_ledger
        FOR EACH STATEMENT EXECUTE FUNCTION reject_ledger_change()
        """
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_users_bot_is_player"), "users")
    op.drop_constraint(op.f("ck_users_player_has_verified_phone"), "users")
    op.drop_index(op.f("ix_round_questions_question_id"), table_name="round_questions")
    op.drop_table("round_questions")
    op.drop_index(op.f("ix_results_user_id"), table_name="results")
    op.drop_table("results")
    op.drop_index(
        "uq_registrations_one_seat_per_round",
        table_name="registrations",
        postgresql_where=sa.text("status = 'joined'"),
    )
    op.drop_index(op.f("ix_registrations_user_id"), table_name="registrations")
    op.drop_index(op.f("ix_registrations_round_id"), table_name="registrations")
    op.drop_table("registrations")
    op.drop_index(op.f("ix_coin_ledger_user_id"), table_name="coin_ledger")
    op.drop_index(op.f("ix_coin_ledger_round_id"), table_name="coin_ledger")
    op.drop_table("coin_ledger")
    op.drop_index(op.f("ix_answers_user_id"), table_name="answers")
    op.drop_table("answers")
    op.drop_index(
        "uq_rounds_one_open_auto_room",
        table_name="rounds",
        postgresql_where=sa.text("status = 'open' AND auto_managed"),
    )
    op.drop_index(op.f("ix_rounds_status"), table_name="rounds")
    op.drop_table("rounds")
    op.drop_index(op.f("ix_questions_status"), table_name="questions")
    op.drop_index(op.f("ix_questions_category_id"), table_name="questions")
    op.drop_table("questions")
    op.drop_table("idempotency_keys")
    op.drop_table("categories")
    op.execute("DROP FUNCTION reject_ledger_change()")
    op.execute("DELETE FROM users WHERE is_bot")
    op.drop_column("users", "is_bot")
    op.create_check_constraint(
        op.f("ck_users_player_has_verified_phone"),
        "users",
        "role <> 'player' OR (phone IS NOT NULL AND phone_verified_at IS NOT NULL)",
    )

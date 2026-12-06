from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

WINNER_LIMIT = (
    "winner_places BETWEEN 1 AND "
    "GREATEST(1, CASE WHEN size >= 50 THEN size * 48 / 100 ELSE size * 40 / 100 END)"
)
PRIVATE_ROOM_COMPLETE = (
    "NOT is_private OR (invite_code IS NOT NULL AND created_by IS NOT NULL AND NOT auto_managed)"
)


def upgrade() -> None:
    op.add_column(
        "rounds",
        sa.Column("is_private", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("rounds", sa.Column("invite_code", sa.String(8), nullable=True))
    op.add_column("rounds", sa.Column("winner_places", sa.SmallInteger(), nullable=True))
    op.execute(
        """
        UPDATE rounds
        SET winner_places = CASE size
            WHEN 5 THEN 2 WHEN 10 THEN 4 WHEN 20 THEN 8 WHEN 50 THEN 24 ELSE 48
        END
        """
    )
    op.alter_column("rounds", "winner_places", nullable=False)
    op.create_unique_constraint(op.f("uq_rounds_invite_code"), "rounds", ["invite_code"])

    op.drop_constraint(op.f("ck_rounds_size_valid"), "rounds")
    op.create_check_constraint(op.f("ck_rounds_size_valid"), "rounds", "size BETWEEN 2 AND 100")
    op.create_check_constraint(
        op.f("ck_rounds_public_size_valid"),
        "rounds",
        "is_private OR size IN (5, 10, 20, 50, 100)",
    )
    op.create_check_constraint(op.f("ck_rounds_winner_places_valid"), "rounds", WINNER_LIMIT)
    op.create_check_constraint(
        op.f("ck_rounds_private_room_complete"), "rounds", PRIVATE_ROOM_COMPLETE
    )

    op.drop_constraint(op.f("ck_registrations_status_valid"), "registrations")
    op.create_check_constraint(
        op.f("ck_registrations_status_valid"),
        "registrations",
        "status IN ('joined', 'left', 'refunded', 'removed')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_registrations_status_valid"), "registrations")
    op.execute("UPDATE registrations SET status = 'left' WHERE status = 'removed'")
    op.create_check_constraint(
        op.f("ck_registrations_status_valid"),
        "registrations",
        "status IN ('joined', 'left', 'refunded')",
    )
    for name in (
        "ck_rounds_private_room_complete",
        "ck_rounds_winner_places_valid",
        "ck_rounds_public_size_valid",
        "ck_rounds_size_valid",
    ):
        op.drop_constraint(op.f(name), "rounds")
    op.create_check_constraint(
        op.f("ck_rounds_size_valid"), "rounds", "size IN (5, 10, 20, 50, 100)"
    )
    op.drop_constraint(op.f("uq_rounds_invite_code"), "rounds")
    for column in ("winner_places", "invite_code", "is_private"):
        op.drop_column("rounds", column)

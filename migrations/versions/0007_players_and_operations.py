from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    add_last_active()
    op.create_index("ix_coin_ledger_created_at", "coin_ledger", ["created_at"])
    add_maintenance()
    create_announcements()


def add_last_active() -> None:
    op.add_column("users", sa.Column("last_active_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        """
        UPDATE users SET last_active_at = GREATEST(
            (SELECT max(item.last_seen_at) FROM sessions AS item WHERE item.user_id = users.id),
            (SELECT max(seat.joined_at) FROM registrations AS seat WHERE seat.user_id = users.id)
        )
        WHERE NOT users.is_bot
        """
    )
    players = sa.text("role = 'player' AND NOT is_bot")
    op.create_index("ix_users_player_joined", "users", ["created_at"], postgresql_where=players)
    op.create_index("ix_users_player_active", "users", ["last_active_at"], postgresql_where=players)


def add_maintenance() -> None:
    op.add_column(
        "game_settings",
        sa.Column("maintenance", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("game_settings", sa.Column("maintenance_en", sa.String(300), nullable=True))
    op.add_column("game_settings", sa.Column("maintenance_bn", sa.String(300), nullable=True))


def create_announcements() -> None:
    op.create_table(
        "announcements",
        sa.Column("title_en", sa.String(length=120), nullable=False),
        sa.Column("title_bn", sa.String(length=120), nullable=False),
        sa.Column("body_en", sa.String(length=1000), nullable=False),
        sa.Column("body_bn", sa.String(length=1000), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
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
        sa.CheckConstraint("ends_at > starts_at", name=op.f("ck_announcements_ends_after_start")),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_announcements_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_announcements")),
    )
    op.create_index(op.f("ix_announcements_ends_at"), "announcements", ["ends_at"])


def downgrade() -> None:
    op.drop_table("announcements")
    for name in ("maintenance_bn", "maintenance_en", "maintenance"):
        op.drop_column("game_settings", name)
    op.drop_index("ix_coin_ledger_created_at", table_name="coin_ledger")
    op.drop_index("ix_users_player_active", table_name="users")
    op.drop_index("ix_users_player_joined", table_name="users")
    op.drop_column("users", "last_active_at")

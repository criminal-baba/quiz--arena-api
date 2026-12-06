from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("must_change_password", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.drop_constraint(op.f("ck_users_role_valid"), "users")
    op.drop_constraint(op.f("ck_users_admin_has_username"), "users")
    op.execute("UPDATE users SET role = 'super_admin' WHERE role = 'admin'")
    op.create_check_constraint(
        op.f("ck_users_role_valid"),
        "users",
        "role IN ('player', 'super_admin', 'admin', 'moderator')",
    )
    op.create_check_constraint(
        op.f("ck_users_staff_has_username"), "users", "role = 'player' OR username IS NOT NULL"
    )
    op.create_table(
        "staff_permissions",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("permission", sa.String(length=32), nullable=False),
        sa.Column("granted_by", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "permission IN ('delete_accounts', 'adjust_coins')",
            name=op.f("ck_staff_permissions_permission_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_staff_permissions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["granted_by"],
            ["users.id"],
            name=op.f("fk_staff_permissions_granted_by_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "permission", name=op.f("pk_staff_permissions")),
    )
    op.create_index(op.f("ix_staff_permissions_granted_by"), "staff_permissions", ["granted_by"])


def downgrade() -> None:
    op.drop_index(op.f("ix_staff_permissions_granted_by"), table_name="staff_permissions")
    op.drop_table("staff_permissions")
    op.drop_constraint(op.f("ck_users_staff_has_username"), "users")
    op.drop_constraint(op.f("ck_users_role_valid"), "users")
    op.execute("UPDATE users SET is_active = false WHERE role = 'moderator'")
    op.execute("UPDATE users SET role = 'admin' WHERE role IN ('super_admin', 'moderator')")
    op.create_check_constraint(op.f("ck_users_role_valid"), "users", "role IN ('player', 'admin')")
    op.create_check_constraint(
        op.f("ck_users_admin_has_username"), "users", "role <> 'admin' OR username IS NOT NULL"
    )
    op.drop_column("users", "must_change_password")

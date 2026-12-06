from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("rounds", sa.Column("draw_commitment", sa.String(64), nullable=True))
    op.add_column("rounds", sa.Column("draw_seed_sealed", sa.Text(), nullable=True))
    op.add_column("rounds", sa.Column("draw_seed", sa.String(64), nullable=True))
    op.add_column("rounds", sa.Column("results_fingerprint", sa.String(64), nullable=True))
    op.add_column("results", sa.Column("entry_id", sa.Uuid(), nullable=True))
    op.add_column("results", sa.Column("wrong_count", sa.SmallInteger(), nullable=True))
    op.add_column("results", sa.Column("draw_number", sa.String(64), nullable=True))
    op.add_column(
        "results",
        sa.Column("decided_by_draw", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    cancel_unfinished_rooms()


def cancel_unfinished_rooms() -> None:
    op.execute(
        """
        INSERT INTO coin_ledger (id, user_id, amount, kind, reference, round_id)
        SELECT gen_random_uuid(), seat.user_id, seat.fee_paid, 'entry_refund',
               'refund:' || seat.id::text, seat.round_id
        FROM registrations AS seat
        JOIN rounds AS room ON room.id = seat.round_id
        WHERE room.status IN ('open', 'ready', 'running')
          AND seat.status = 'joined' AND seat.fee_paid > 0
        ON CONFLICT (reference) DO NOTHING
        """
    )
    op.execute(
        """
        UPDATE registrations AS seat
        SET status = 'refunded', closed_at = now()
        FROM rounds AS room
        WHERE room.id = seat.round_id AND room.status IN ('open', 'ready', 'running')
          AND seat.status = 'joined'
        """
    )
    op.execute(
        """
        INSERT INTO audit_events (id, action, target_type, target_id, details)
        SELECT gen_random_uuid(), 'room.cancelled', 'room', id::text,
               jsonb_build_object('reason', 'rules_changed')
        FROM rounds
        WHERE status IN ('open', 'ready', 'running')
        """
    )
    op.execute(
        """
        UPDATE rounds
        SET status = 'cancelled', cancel_reason = 'rules_changed',
            cancelled_at = now(), expires_at = NULL
        WHERE status IN ('open', 'ready', 'running')
        """
    )


def downgrade() -> None:
    for column in ("decided_by_draw", "draw_number", "wrong_count", "entry_id"):
        op.drop_column("results", column)
    for column in ("results_fingerprint", "draw_seed", "draw_seed_sealed", "draw_commitment"):
        op.drop_column("rounds", column)

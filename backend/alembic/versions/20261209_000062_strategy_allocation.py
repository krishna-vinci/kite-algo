"""Preserve the tighter legacy gross ceiling as the strategy allocation."""

from alembic import op

revision = "20261209_000062"
down_revision = "20261207_000061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE public.strategy_admission_policies
        SET allocation_inr = CASE
                WHEN allocation_inr IS NOT NULL AND gross_notional_inr IS NOT NULL
                THEN LEAST(allocation_inr, gross_notional_inr)
                ELSE allocation_inr
            END,
            per_instrument_notional_inr = NULL,
            gross_notional_inr = NULL,
            max_open_instruments = NULL,
            admissions_per_window = NULL,
            admission_window_seconds = NULL
    """)


def downgrade() -> None:
    # The former limits cannot be reconstructed from the remaining allocation.
    pass

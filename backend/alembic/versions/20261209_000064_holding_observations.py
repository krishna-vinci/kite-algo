"""Keep one delivery holding baseline per account and share."""

from alembic import op

revision = "20261209_000064"
down_revision = "20261209_000063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.strategy_holding_observations (
            account_id TEXT NOT NULL,
            tradingsymbol TEXT NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL,
            baseline JSONB NOT NULL,
            PRIMARY KEY (account_id, tradingsymbol)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE public.strategy_holding_observations")

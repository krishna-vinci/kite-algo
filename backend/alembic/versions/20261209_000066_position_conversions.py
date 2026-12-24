"""Durable strategy MIS-to-CNC conversions."""

from alembic import op

revision = "20261209_000066"
down_revision = "20261209_000065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.strategy_position_conversions (
            id text PRIMARY KEY,
            strategy_id text NOT NULL,
            owner_id text NOT NULL,
            account_id text NOT NULL,
            execution_environment text NOT NULL CHECK (execution_environment IN ('live', 'paper')),
            idempotency_key text NOT NULL,
            exchange text NOT NULL CHECK (exchange IN ('NSE', 'BSE')),
            tradingsymbol text NOT NULL,
            quantity integer NOT NULL CHECK (quantity > 0),
            state text NOT NULL CHECK (state IN ('sending', 'unknown', 'converted', 'refused')),
            evidence jsonb NOT NULL,
            reason text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (strategy_id, account_id, execution_environment, idempotency_key),
            FOREIGN KEY (strategy_id, owner_id, account_id)
                REFERENCES public.strategies (id, owner_id, account_scope) ON DELETE RESTRICT
        );
        CREATE INDEX idx_position_conversion_pending
            ON public.strategy_position_conversions (account_id, tradingsymbol)
            WHERE execution_environment = 'live' AND state IN ('sending', 'unknown');
    """)


def downgrade() -> None:
    op.drop_table("strategy_position_conversions", schema="public")

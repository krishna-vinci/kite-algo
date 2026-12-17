"""Durable live setup day-loss breach and idempotent reduction identity."""

from alembic import op

revision = "20261218_setup_loss"
down_revision = "20261218_account_loss_modes"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
CREATE TABLE IF NOT EXISTS public.setup_loss_breaches (
    account_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    risk_day DATE NOT NULL,
    grant_id TEXT NOT NULL REFERENCES public.hosted_execution_grants(grant_id),
    operation_id TEXT NOT NULL UNIQUE,
    threshold_inr DOUBLE PRECISION NOT NULL CHECK (threshold_inr >= 0),
    net_inr DOUBLE PRECISION NOT NULL CHECK (net_inr <= -threshold_inr),
    breached_at TIMESTAMPTZ NOT NULL,
    resolved_at TIMESTAMPTZ,
    notified_at TIMESTAMPTZ,
    PRIMARY KEY (account_id, strategy_id, risk_day)
);
    """)


def downgrade():
    op.execute("""
        LOCK TABLE public.setup_loss_breaches IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.setup_loss_breaches)
            THEN RAISE EXCEPTION 'Cannot discard setup loss breach history'; END IF;
        END $$;
        DROP TABLE public.setup_loss_breaches;
    """)

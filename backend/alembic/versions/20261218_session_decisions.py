"""One ordered decision ledger and delivery outbox per hosted setup."""

from alembic import op


revision = "20261218_session_decisions"
down_revision = "20261217_builder_launches"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
CREATE TABLE IF NOT EXISTS public.hosted_session_decisions (
    owner_id text NOT NULL,
    strategy_id text NOT NULL,
    account_id text NOT NULL,
    execution_environment text NOT NULL,
    occurrence_key text NOT NULL,
    trigger_key text NOT NULL,
    evaluation_id text NOT NULL,
    job_id text NOT NULL REFERENCES public.strategy_jobs(id),
    run_id text NOT NULL REFERENCES public.strategy_run_bindings(strategy_run_id),
    version_id text NOT NULL,
    lease_epoch bigint NOT NULL,
    attempt integer NOT NULL,
    revision bigint NOT NULL CHECK (revision >= 0),
    sequence bigint NOT NULL CHECK (sequence >= 0),
    schema_version integer NOT NULL,
    decision_time timestamptz NOT NULL DEFAULT clock_timestamp(),
    snapshot jsonb NOT NULL,
    watermark jsonb NOT NULL,
    state_before jsonb NOT NULL,
    next_state jsonb,
    decision_hash text,
    proposal jsonb,
    proposal_result jsonb,
    status text NOT NULL,
    committed_at timestamptz,
    delivered_at timestamptz,
    PRIMARY KEY (strategy_id, evaluation_id),
    UNIQUE (owner_id, strategy_id, account_id, execution_environment, revision),
    UNIQUE (owner_id, strategy_id, account_id, execution_environment, occurrence_key, trigger_key),
    FOREIGN KEY (version_id, strategy_id) REFERENCES public.hosted_strategy_versions(id, strategy_id),
    CHECK ((status = 'claimed') = (committed_at IS NULL)),
    CHECK ((status = 'claimed') = (next_state IS NULL)),
    CHECK ((status = 'claimed') = (decision_hash IS NULL)),
    CHECK ((status = 'delivered') = (delivered_at IS NOT NULL)),
    CHECK ((status = 'delivered') = (proposal_result IS NOT NULL)),
    CHECK ((status IN ('pending', 'delivered')) = (proposal IS NOT NULL)),
    CHECK (status IN ('claimed', 'pending', 'delivered', 'noop'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_hosted_session_decisions_pending
    ON public.hosted_session_decisions (owner_id, strategy_id, account_id, execution_environment)
    WHERE status IN ('claimed', 'pending');
""")


def downgrade():
    op.execute("""
        LOCK TABLE public.hosted_session_decisions IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.hosted_session_decisions)
            THEN RAISE EXCEPTION 'Cannot discard hosted session decisions'; END IF;
        END $$;
        DROP TABLE public.hosted_session_decisions;
    """)

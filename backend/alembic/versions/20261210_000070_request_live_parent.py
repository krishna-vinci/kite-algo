"""The live multi-step parent lives on the execution request; drop live_plan_executions.

A plan's live parent (frozen step specification, per-leg outcomes, settlement) is stored
on the one ``hosted_execution_requests`` row that materialized it (the "holder") instead of
in a table of its own. ``live_state`` is the parent's own lifecycle
(planned | executing | settled | blocked) and stays separate from the request's ``status``:
a request is 'executed' at dispatch while its legs and its settlement are still pending.
One holder per plan: the partial unique index on ``plan_id WHERE live_state IS NOT NULL``.
``live_updated_at`` carries the old ``updated_at`` that orders the release scan, and the
parent's ``execution_id`` is now the holder's ``request_id``.

The upgrade picks the holder of every parent: the request that holds the plan's money, else
the newest request that dispatched (executed, dispatching, dispatch_unresolved), else the
newest request of the plan. A parent that is not settled with no request at all aborts the
migration with a clear error; a settled parent with no request is dropped (history may be
removed). The downgrade recreates ``live_plan_executions`` from the holders.
"""

from alembic import op

revision = "20261210_000070"
down_revision = "20261210_000069"
branch_labels = None
depends_on = None

_LANES = "'single_instrument', 'target_weights', 'mis', 'futures_roll', 'option_structure'"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.hosted_execution_requests
            ADD COLUMN live_state TEXT,
            ADD COLUMN live_lane TEXT,
            ADD COLUMN live_step_spec JSONB NOT NULL DEFAULT '[]'::jsonb,
            ADD COLUMN live_detail JSONB NOT NULL DEFAULT '{}'::jsonb,
            ADD COLUMN live_updated_at TIMESTAMPTZ
    """)
    op.execute("""
        CREATE TEMP TABLE _live_parent_holders ON COMMIT DROP AS
        SELECT p.execution_id, p.state,
               COALESCE(
                   (SELECT r.request_id FROM public.hosted_execution_requests r
                    WHERE r.plan_id = p.plan_id AND r.hold_status <> 'none'
                    ORDER BY r.created_at, r.request_id LIMIT 1),
                   (SELECT r.request_id FROM public.hosted_execution_requests r
                    WHERE r.plan_id = p.plan_id
                      AND r.status IN ('executed', 'dispatching', 'dispatch_unresolved')
                    ORDER BY r.created_at DESC, r.request_id LIMIT 1),
                   (SELECT r.request_id FROM public.hosted_execution_requests r
                    WHERE r.plan_id = p.plan_id
                    ORDER BY r.created_at DESC, r.request_id LIMIT 1)
               ) AS request_id
        FROM public.live_plan_executions p
    """)
    op.execute("""
        DO $$
        DECLARE orphan TEXT;
        BEGIN
            SELECT string_agg(execution_id || ' (' || state || ')', ', ')
              INTO orphan
              FROM _live_parent_holders
             WHERE request_id IS NULL AND state <> 'settled';
            IF orphan IS NOT NULL THEN
                RAISE EXCEPTION
                    'migration 20261210_000070 aborted: these live plan executions are not '
                    'settled but no execution request exists to hold them: %', orphan;
            END IF;
        END $$
    """)
    op.execute("""
        UPDATE public.hosted_execution_requests AS r
        SET live_state = p.state,
            live_lane = p.lane,
            live_step_spec = p.step_spec,
            live_detail = p.detail,
            live_updated_at = p.updated_at
        FROM public.live_plan_executions p
        JOIN _live_parent_holders h ON h.execution_id = p.execution_id
        WHERE r.request_id = h.request_id
    """)
    op.execute("""
        ALTER TABLE public.hosted_execution_requests
            ADD CONSTRAINT ck_hosted_execution_request_live_state CHECK (
                live_state IS NULL
                OR live_state IN ('planned', 'executing', 'settled', 'blocked')),
            ADD CONSTRAINT ck_hosted_execution_request_live_lane CHECK (
                live_lane IS NULL OR live_lane IN (""" + _LANES + """)),
            ADD CONSTRAINT ck_hosted_execution_request_live_pair
                CHECK ((live_state IS NULL) = (live_lane IS NULL))
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_hosted_execution_request_live_plan "
        "ON public.hosted_execution_requests (plan_id) WHERE live_state IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX idx_hosted_execution_request_live_scan "
        "ON public.hosted_execution_requests (execution_environment, live_updated_at) "
        "WHERE live_state IN ('planned', 'executing', 'blocked')"
    )
    op.execute(
        "CREATE INDEX idx_hosted_execution_request_live_book "
        "ON public.hosted_execution_requests "
        "(account_id, canonical_strategy_id, execution_environment, live_state)"
    )
    op.execute("DROP TABLE public.live_plan_executions")


def downgrade() -> None:
    op.execute("""
        CREATE TABLE public.live_plan_executions (
            execution_id TEXT PRIMARY KEY,
            plan_id UUID NOT NULL,
            strategy_id TEXT NOT NULL,
            account_id TEXT NOT NULL,
            execution_environment TEXT NOT NULL,
            lane TEXT NOT NULL,
            state TEXT NOT NULL,
            step_spec JSONB NOT NULL DEFAULT '[]'::jsonb,
            detail JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_live_plan_execution_plan UNIQUE (plan_id),
            CONSTRAINT ck_live_plan_execution_state
                CHECK (state IN ('planned', 'executing', 'settled', 'blocked')),
            CONSTRAINT ck_live_plan_execution_lane CHECK (lane IN (""" + _LANES + """)),
            CONSTRAINT fk_live_plan_execution_plan FOREIGN KEY (plan_id)
                REFERENCES public.strategy_plans (plan_id) ON DELETE RESTRICT,
            CONSTRAINT fk_live_plan_execution_strategy
                FOREIGN KEY (strategy_id, account_id)
                REFERENCES public.strategies (id, account_scope) ON DELETE RESTRICT
        )
    """)
    op.execute(
        "CREATE INDEX idx_live_plan_execution_state ON public.live_plan_executions (state)"
    )
    op.execute(
        "CREATE INDEX idx_live_plan_execution_book "
        "ON public.live_plan_executions (account_id, strategy_id, execution_environment, state)"
    )
    op.execute("""
        INSERT INTO public.live_plan_executions (
            execution_id, plan_id, strategy_id, account_id, execution_environment,
            lane, state, step_spec, detail, created_at, updated_at
        )
        SELECT r.request_id, r.plan_id, r.canonical_strategy_id, r.account_id,
               r.execution_environment, r.live_lane, r.live_state, r.live_step_spec,
               r.live_detail, r.created_at, COALESCE(r.live_updated_at, r.created_at)
        FROM public.hosted_execution_requests r
        WHERE r.live_state IS NOT NULL
    """)
    for name in (
        "idx_hosted_execution_request_live_book",
        "idx_hosted_execution_request_live_scan",
        "uq_hosted_execution_request_live_plan",
    ):
        op.execute(f"DROP INDEX IF EXISTS public.{name}")
    op.execute("""
        ALTER TABLE public.hosted_execution_requests
            DROP CONSTRAINT IF EXISTS ck_hosted_execution_request_live_pair,
            DROP CONSTRAINT IF EXISTS ck_hosted_execution_request_live_lane,
            DROP CONSTRAINT IF EXISTS ck_hosted_execution_request_live_state,
            DROP COLUMN live_updated_at,
            DROP COLUMN live_detail,
            DROP COLUMN live_step_spec,
            DROP COLUMN live_lane,
            DROP COLUMN live_state
    """)

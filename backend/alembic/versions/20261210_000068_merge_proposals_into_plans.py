"""Proposals and plans become one record; drop strategy_proposals.

``strategy_plans`` keeps its name and takes the proposal columns. ``proposal_id``
becomes its primary key (the audit identity); ``plan_id`` stays the execution and
foreign-key handle but is now nullable and UNIQUE, so a refused proposal keeps its
row with every plan column NULL. Every table that referenced ``strategy_plans
(plan_id)`` keeps its foreign key, re-created around the key swap.

The constraint names in a live database drift from ``schema.sql`` (the creation
migration named them differently), so the old constraints are discovered from
``pg_constraint`` rather than assumed. The table is insert-only by trigger, so the
trigger is switched off for the backfill and back on at the end.

The downgrade recreates ``strategy_proposals`` from the merged rows, deletes the
refusal-only rows (they have no plan) and restores the old plan shape, so an old
binary reads the two tables again.
"""

from alembic import op

revision = "20261210_000068"
down_revision = "20261210_000067"
branch_labels = None
depends_on = None

_PLAN_KINDS = (
    "'single_instrument', 'target_weights', 'intent_bundle', "
    "'target_futures', 'option_structure'"
)

_DROP_OLD_PLAN_CONSTRAINTS = """
DO $$
DECLARE r record;
BEGIN
    FOR r IN
        SELECT conname FROM pg_constraint
        WHERE conrelid = 'public.strategy_plans'::regclass
          AND (contype IN ('c', 'u', 'p')
               OR (contype = 'f' AND confrelid = 'public.strategy_proposals'::regclass))
    LOOP
        EXECUTE format('ALTER TABLE public.strategy_plans DROP CONSTRAINT %I', r.conname);
    END LOOP;
END $$
"""


def _referencing_foreign_keys():
    """Every foreign key that points at ``strategy_plans``: (table, name, definition)."""
    rows = op.get_bind().exec_driver_sql(
        """
        SELECT c.conrelid::regclass::text, c.conname, pg_get_constraintdef(c.oid)
        FROM pg_constraint c
        WHERE c.contype = 'f' AND c.confrelid = 'public.strategy_plans'::regclass
        ORDER BY c.conrelid::regclass::text, c.conname
        """
    ).fetchall()
    return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]


def _drop_foreign_keys(foreign_keys) -> None:
    for table, name, _definition in foreign_keys:
        op.execute(f'ALTER TABLE {table} DROP CONSTRAINT "{name}"')


def _restore_foreign_keys(foreign_keys) -> None:
    for table, name, definition in foreign_keys:
        op.execute(f'ALTER TABLE {table} ADD CONSTRAINT "{name}" {definition}')


def upgrade() -> None:
    foreign_keys = _referencing_foreign_keys()
    op.execute("ALTER TABLE public.strategy_plans DISABLE TRIGGER trg_strategy_plans_immutable")
    _drop_foreign_keys(foreign_keys)
    op.execute(_DROP_OLD_PLAN_CONSTRAINTS)

    op.execute("""
        ALTER TABLE public.strategy_plans
            ADD COLUMN evaluation_id TEXT,
            ADD COLUMN evaluation_kind TEXT,
            ADD COLUMN job_id TEXT,
            ADD COLUMN strategy_run_id TEXT,
            ADD COLUMN target_kind TEXT,
            ADD COLUMN payload JSONB,
            ADD COLUMN payload_sha256 TEXT,
            ADD COLUMN proposal_status TEXT
    """)
    op.execute("""
        UPDATE public.strategy_plans AS p
        SET evaluation_id = q.evaluation_id,
            evaluation_kind = q.evaluation_kind,
            job_id = q.job_id,
            strategy_run_id = q.strategy_run_id,
            target_kind = q.target_kind,
            payload = q.payload,
            payload_sha256 = q.payload_sha256,
            proposal_status = q.status
        FROM public.strategy_proposals AS q
        WHERE q.proposal_id = p.proposal_id
    """)
    op.execute("""
        ALTER TABLE public.strategy_plans
            ALTER COLUMN plan_id DROP DEFAULT,
            ALTER COLUMN plan_id DROP NOT NULL,
            ALTER COLUMN plan_kind DROP NOT NULL,
            ALTER COLUMN plan_hash DROP NOT NULL,
            ALTER COLUMN logical_plan DROP NOT NULL,
            ALTER COLUMN resolved_plan DROP NOT NULL,
            ALTER COLUMN pinned_catalog_generation DROP NOT NULL
    """)
    # Proposals that never got a plan (refused, or otherwise terminal) keep their row.
    op.execute("""
        INSERT INTO public.strategy_plans (
            proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind,
            job_id, strategy_run_id, target_kind, payload, payload_sha256,
            proposal_status, created_at
        )
        SELECT q.proposal_id, q.strategy_id, q.account_id, q.evaluation_id,
               q.evaluation_kind, q.job_id, q.strategy_run_id, q.target_kind,
               q.payload, q.payload_sha256, q.status, q.created_at
        FROM public.strategy_proposals AS q
        WHERE NOT EXISTS (
            SELECT 1 FROM public.strategy_plans AS p WHERE p.proposal_id = q.proposal_id
        )
    """)
    op.execute("""
        ALTER TABLE public.strategy_plans
            ALTER COLUMN evaluation_id SET NOT NULL,
            ALTER COLUMN evaluation_kind SET NOT NULL,
            ALTER COLUMN strategy_run_id SET NOT NULL,
            ALTER COLUMN target_kind SET NOT NULL,
            ALTER COLUMN payload SET NOT NULL,
            ALTER COLUMN payload_sha256 SET NOT NULL,
            ALTER COLUMN proposal_status SET NOT NULL
    """)
    op.execute(f"""
        ALTER TABLE public.strategy_plans
            ADD CONSTRAINT strategy_plans_pkey PRIMARY KEY (proposal_id),
            ADD CONSTRAINT uq_plans_plan_id UNIQUE (plan_id),
            ADD CONSTRAINT uq_plans_strategy_evaluation UNIQUE (strategy_id, evaluation_id),
            ADD CONSTRAINT ck_plans_evaluation_kind
                CHECK (evaluation_kind IN ('scheduled_occurrence', 'session_occurrence', 'run_now')),
            ADD CONSTRAINT ck_plans_target_kind CHECK (target_kind IN ({_PLAN_KINDS})),
            ADD CONSTRAINT ck_plans_proposal_status
                CHECK (proposal_status IN ('received', 'validated', 'refused')),
            ADD CONSTRAINT ck_plans_scheduled_requires_job
                CHECK (evaluation_kind NOT IN ('scheduled_occurrence', 'session_occurrence')
                       OR job_id IS NOT NULL),
            ADD CONSTRAINT ck_plans_plan_kind
                CHECK (plan_kind IS NULL OR plan_kind IN ({_PLAN_KINDS})),
            ADD CONSTRAINT ck_plans_target_weights_scope
                CHECK (plan_kind IS NULL OR plan_kind <> 'target_weights'
                       OR (pinned_universe_revision_id IS NOT NULL AND pinned_member_hash IS NOT NULL)),
            ADD CONSTRAINT ck_plans_validated_shape CHECK (
                (proposal_status = 'validated' AND plan_id IS NOT NULL AND plan_kind IS NOT NULL
                    AND plan_kind = target_kind AND plan_hash IS NOT NULL
                    AND logical_plan IS NOT NULL AND resolved_plan IS NOT NULL
                    AND pinned_catalog_generation IS NOT NULL)
                OR (proposal_status <> 'validated' AND plan_id IS NULL AND plan_kind IS NULL
                    AND plan_hash IS NULL AND logical_plan IS NULL AND resolved_plan IS NULL
                    AND pinned_universe_revision_id IS NULL AND pinned_member_hash IS NULL
                    AND pinned_catalog_generation IS NULL))
    """)
    _restore_foreign_keys(foreign_keys)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_plans_strategy "
        "ON public.strategy_plans (strategy_id, created_at)"
    )
    op.execute(
        "CREATE INDEX idx_plans_run "
        "ON public.strategy_plans (strategy_id, account_id, strategy_run_id)"
    )
    op.execute("DROP TABLE public.strategy_proposals")
    op.execute("DROP FUNCTION IF EXISTS forbid_strategy_proposal_mutation()")
    op.execute("ALTER TABLE public.strategy_plans ENABLE TRIGGER trg_strategy_plans_immutable")


def downgrade() -> None:
    foreign_keys = _referencing_foreign_keys()
    op.execute("""
        CREATE TABLE public.strategy_proposals (
            proposal_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            strategy_id TEXT NOT NULL,
            account_id TEXT NOT NULL,
            evaluation_id TEXT NOT NULL,
            evaluation_kind TEXT NOT NULL,
            job_id TEXT,
            strategy_run_id TEXT NOT NULL,
            target_kind TEXT NOT NULL,
            payload JSONB NOT NULL,
            payload_sha256 TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_proposals_strategy_evaluation UNIQUE (strategy_id, evaluation_id),
            CONSTRAINT ck_proposals_evaluation_kind
                CHECK (evaluation_kind IN ('scheduled_occurrence', 'session_occurrence', 'run_now')),
            CONSTRAINT ck_proposals_target_kind CHECK (target_kind IN (%s)),
            CONSTRAINT ck_proposals_status CHECK (status IN ('received', 'validated', 'refused')),
            CONSTRAINT ck_proposals_scheduled_requires_job
                CHECK (evaluation_kind NOT IN ('scheduled_occurrence', 'session_occurrence')
                       OR job_id IS NOT NULL),
            CONSTRAINT fk_proposals_strategy_canonical
                FOREIGN KEY (strategy_id, account_id)
                REFERENCES public.strategies (id, account_scope) ON DELETE RESTRICT
        )
    """ % _PLAN_KINDS)
    op.execute(
        "CREATE INDEX idx_proposals_strategy "
        "ON public.strategy_proposals (strategy_id, created_at)"
    )
    op.execute("""
        INSERT INTO public.strategy_proposals (
            proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind,
            job_id, strategy_run_id, target_kind, payload, payload_sha256, status, created_at
        )
        SELECT proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind,
               job_id, strategy_run_id, target_kind, payload, payload_sha256,
               proposal_status, created_at
        FROM public.strategy_plans
    """)
    op.execute("""
        CREATE FUNCTION forbid_strategy_proposal_mutation() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'strategy_proposals are immutable (insert-only)';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_strategy_proposals_immutable
            BEFORE UPDATE OR DELETE ON public.strategy_proposals
            FOR EACH ROW EXECUTE FUNCTION forbid_strategy_proposal_mutation()
    """)

    op.execute("ALTER TABLE public.strategy_plans DISABLE TRIGGER trg_strategy_plans_immutable")
    _drop_foreign_keys(foreign_keys)
    op.execute(_DROP_OLD_PLAN_CONSTRAINTS)
    op.execute("DROP INDEX IF EXISTS public.idx_plans_run")
    # A refused proposal has no plan; its record lives on only in strategy_proposals.
    op.execute("DELETE FROM public.strategy_plans WHERE plan_id IS NULL")
    op.execute("""
        ALTER TABLE public.strategy_plans
            ALTER COLUMN plan_id SET DEFAULT gen_random_uuid(),
            ALTER COLUMN plan_id SET NOT NULL,
            ALTER COLUMN plan_kind SET NOT NULL,
            ALTER COLUMN plan_hash SET NOT NULL,
            ALTER COLUMN logical_plan SET NOT NULL,
            ALTER COLUMN resolved_plan SET NOT NULL,
            ALTER COLUMN pinned_catalog_generation SET NOT NULL,
            DROP COLUMN evaluation_id,
            DROP COLUMN evaluation_kind,
            DROP COLUMN job_id,
            DROP COLUMN strategy_run_id,
            DROP COLUMN target_kind,
            DROP COLUMN payload,
            DROP COLUMN payload_sha256,
            DROP COLUMN proposal_status
    """)
    op.execute(f"""
        ALTER TABLE public.strategy_plans
            ADD CONSTRAINT strategy_plans_pkey PRIMARY KEY (plan_id),
            ADD CONSTRAINT uq_plans_proposal UNIQUE (proposal_id),
            ADD CONSTRAINT ck_plans_plan_kind CHECK (plan_kind IN ({_PLAN_KINDS})),
            ADD CONSTRAINT ck_plans_target_weights_scope
                CHECK (plan_kind <> 'target_weights'
                       OR (pinned_universe_revision_id IS NOT NULL AND pinned_member_hash IS NOT NULL)),
            ADD CONSTRAINT fk_plans_proposal FOREIGN KEY (proposal_id)
                REFERENCES public.strategy_proposals (proposal_id) ON DELETE RESTRICT
    """)
    _restore_foreign_keys(foreign_keys)
    op.execute("ALTER TABLE public.strategy_plans ENABLE TRIGGER trg_strategy_plans_immutable")

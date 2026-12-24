"""live_plan_submissions becomes order_request_steps, linked to its execution request.

The per-step claim table is renamed in place (no copy, no dual write): every column, state,
CHECK and the ``UNIQUE (plan_id, step_no)`` send fence are unchanged; only the table, its
primary key, constraints and indexes take ``order_request_step`` names.

New: ``request_id`` references the plan's live-parent holder request (the
``hosted_execution_requests`` row with ``live_state IS NOT NULL`` for that plan, see 000070).
The upgrade backfills it from the holder. A step whose plan has no holder keeps NULL only if
it is settled history (filled, rejected, residual_abandoned, no_op); a step that is still
open (pending, withheld, releasing, partial, finalizing, rejecting, repair_required,
uncertain) with no holder aborts the migration with a clear error.

The downgrade drops ``request_id`` and renames everything back.
"""

from alembic import op

revision = "20261210_000071"
down_revision = "20261210_000070"
branch_labels = None
depends_on = None

_OPEN_STATES = (
    "'pending', 'withheld', 'releasing', 'partial', 'finalizing', "
    "'rejecting', 'repair_required', 'uncertain'"
)

# (old name, new name) for table-level constraints and indexes.
_CONSTRAINTS = (
    ("live_plan_submissions_pkey", "order_request_steps_pkey"),
    ("uq_live_plan_step", "uq_order_request_step"),
    ("ck_live_plan_submission_state", "ck_order_request_step_state"),
    ("fk_live_plan_submission_plan", "fk_order_request_step_plan"),
    ("fk_live_plan_submission_strategy", "fk_order_request_step_strategy"),
)


def upgrade() -> None:
    op.execute("ALTER TABLE public.live_plan_submissions RENAME TO order_request_steps")
    for old, new in _CONSTRAINTS:
        op.execute(
            f"ALTER TABLE public.order_request_steps RENAME CONSTRAINT {old} TO {new}"
        )
    op.execute(
        "ALTER INDEX public.idx_live_plan_submission_state "
        "RENAME TO idx_order_request_step_state"
    )
    op.execute("ALTER TABLE public.order_request_steps ADD COLUMN request_id TEXT")
    op.execute("""
        UPDATE public.order_request_steps s
        SET request_id = r.request_id
        FROM public.hosted_execution_requests r
        WHERE r.plan_id = s.plan_id AND r.live_state IS NOT NULL
    """)
    op.execute(f"""
        DO $$
        DECLARE orphan TEXT;
        BEGIN
            SELECT string_agg(plan_id::text || ' step ' || step_no || ' (' || state || ')', ', ')
              INTO orphan
              FROM public.order_request_steps
             WHERE request_id IS NULL AND state IN ({_OPEN_STATES});
            IF orphan IS NOT NULL THEN
                RAISE EXCEPTION
                    'migration 20261210_000071 aborted: these open order steps have no '
                    'live-parent execution request to belong to: %', orphan;
            END IF;
        END $$
    """)
    op.execute("""
        ALTER TABLE public.order_request_steps
            ADD CONSTRAINT fk_order_request_step_request FOREIGN KEY (request_id)
                REFERENCES public.hosted_execution_requests (request_id) ON DELETE RESTRICT
    """)
    op.execute(
        "CREATE INDEX idx_order_request_step_request "
        "ON public.order_request_steps (request_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS public.idx_order_request_step_request")
    op.execute(
        "ALTER TABLE public.order_request_steps "
        "DROP CONSTRAINT IF EXISTS fk_order_request_step_request"
    )
    op.execute("ALTER TABLE public.order_request_steps DROP COLUMN request_id")
    op.execute(
        "ALTER INDEX public.idx_order_request_step_state "
        "RENAME TO idx_live_plan_submission_state"
    )
    for old, new in reversed(_CONSTRAINTS):
        op.execute(
            f"ALTER TABLE public.order_request_steps RENAME CONSTRAINT {new} TO {old}"
        )
    op.execute("ALTER TABLE public.order_request_steps RENAME TO live_plan_submissions")

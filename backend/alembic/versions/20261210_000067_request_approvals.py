"""Approvals live on the execution request; drop strategy_approvals.

Every approval is written by ``ExecutionRequestService.dispatch`` for one
``hosted_execution_requests`` row, so the approval is stored on that row (the
"holder") instead of in a table of its own. Only ACTIVE approvals are carried
over; older approval history is not (owner-approved).

The upgrade copies each active ``strategy_approvals`` row onto the newest request
that carries its ``approval_id``, drops the foreign key from
``hosted_execution_requests.approval_id`` (the column stays, as a plain id) and
drops the table. The downgrade recreates the table in its 000051 shape, copies
the holders back and re-adds the foreign key.
"""

from alembic import op

revision = "20261210_000067"
down_revision = "20261209_000066"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.hosted_execution_requests
            ADD COLUMN approval_pins JSONB NOT NULL DEFAULT '{}'::jsonb,
            ADD COLUMN approval_status TEXT NOT NULL DEFAULT 'none',
            ADD COLUMN approval_actor_kind TEXT,
            ADD COLUMN approval_evidence JSONB,
            ADD COLUMN approval_valid_from TIMESTAMPTZ,
            ADD COLUMN approval_valid_until TIMESTAMPTZ,
            ADD CONSTRAINT ck_hosted_execution_request_approval_status
                CHECK (approval_status IN
                    ('none', 'active', 'superseded', 'revoked', 'expired'))
    """)
    op.execute("""
        UPDATE public.hosted_execution_requests AS r
        SET approval_pins = jsonb_build_object(
                'plan_hash', a.plan_hash,
                'exposure_snapshot_version', a.exposure_snapshot_version,
                'exposure_snapshot_hash', a.exposure_snapshot_hash,
                'reconciliation_version', a.reconciliation_version,
                'catalog_generation', a.catalog_generation::text,
                'session_product_snapshot', a.session_product_snapshot,
                'strategy_version_id', a.strategy_version_id,
                'version_number', a.version_number,
                'source_sha256', a.source_sha256,
                'policy_hash', a.policy_hash,
                'option_run_id', a.option_run_id,
                'based_on_generation', a.based_on_generation,
                'protection_policy_version', a.protection_policy_version,
                'reserved_option_generation', a.reserved_option_generation,
                'reservation_id', a.reservation_id::text,
                'actor_id', a.actor_id
            ),
            approval_status = 'active',
            approval_actor_kind = a.actor_kind,
            approval_evidence = a.authorization_evidence,
            approval_valid_from = a.valid_from,
            approval_valid_until = a.valid_until
        FROM public.strategy_approvals AS a
        WHERE a.status = 'active'
          AND r.request_id = (
              SELECT r2.request_id FROM public.hosted_execution_requests AS r2
              WHERE r2.approval_id = a.approval_id
              ORDER BY r2.created_at DESC, r2.request_id DESC
              LIMIT 1
          )
    """)
    op.execute(
        "ALTER TABLE public.hosted_execution_requests "
        "DROP CONSTRAINT IF EXISTS fk_hosted_execution_request_approval"
    )
    op.execute("DROP TABLE public.strategy_approvals")
    op.execute(
        "CREATE UNIQUE INDEX uq_hosted_execution_request_approval_plan_active "
        "ON public.hosted_execution_requests (plan_id) WHERE approval_status = 'active'"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_hosted_execution_request_approval_option_generation "
        "ON public.hosted_execution_requests "
        "((approval_pins->>'option_run_id'), (approval_pins->>'reserved_option_generation')) "
        "WHERE approval_status = 'active' "
        "AND (approval_pins->>'option_run_id') IS NOT NULL "
        "AND (approval_pins->>'reserved_option_generation') IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX idx_hosted_execution_request_approval_scope "
        "ON public.hosted_execution_requests "
        "(canonical_strategy_id, account_id, approval_status)"
    )
    op.execute(
        "CREATE INDEX idx_hosted_execution_request_approval_id "
        "ON public.hosted_execution_requests (approval_id)"
    )


def downgrade() -> None:
    op.execute("""
        CREATE TABLE public.strategy_approvals (
            approval_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            plan_id UUID NOT NULL,
            strategy_id TEXT NOT NULL,
            account_id TEXT NOT NULL,
            reservation_id UUID NOT NULL,
            plan_hash TEXT NOT NULL,
            exposure_snapshot_version BIGINT NOT NULL,
            exposure_snapshot_hash TEXT,
            reconciliation_version BIGINT NOT NULL,
            catalog_generation UUID NOT NULL,
            session_product_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
            strategy_version_id TEXT,
            version_number INTEGER,
            source_sha256 TEXT,
            policy_hash TEXT,
            option_run_id TEXT,
            based_on_generation BIGINT,
            protection_policy_version TEXT,
            reserved_option_generation BIGINT,
            actor_id TEXT NOT NULL,
            actor_kind TEXT NOT NULL DEFAULT 'manual',
            authorization_evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
            status TEXT NOT NULL DEFAULT 'active',
            valid_from TIMESTAMPTZ NOT NULL,
            valid_until TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT ck_appr_status CHECK (
                status IN ('active', 'expired', 'superseded', 'revoked')),
            CONSTRAINT ck_appr_actor_kind CHECK (actor_kind IN ('manual', 'automatic')),
            CONSTRAINT fk_appr_plan FOREIGN KEY (plan_id)
                REFERENCES public.strategy_plans (plan_id) ON DELETE RESTRICT,
            CONSTRAINT fk_appr_reservation FOREIGN KEY (reservation_id)
                REFERENCES public.strategy_reservations (reservation_id) ON DELETE RESTRICT,
            CONSTRAINT fk_appr_strategy_canonical
                FOREIGN KEY (strategy_id, account_id)
                REFERENCES public.strategies (id, account_scope) ON DELETE RESTRICT
        )
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_approvals_plan_active "
        "ON public.strategy_approvals (plan_id) WHERE status = 'active'"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_approvals_option_generation_active "
        "ON public.strategy_approvals (option_run_id, reserved_option_generation) "
        "WHERE status = 'active' AND option_run_id IS NOT NULL "
        "AND reserved_option_generation IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX idx_approvals_option_run ON public.strategy_approvals (option_run_id)"
    )
    op.execute(
        "CREATE INDEX idx_approvals_strategy "
        "ON public.strategy_approvals (strategy_id, created_at)"
    )
    # The holders go back as approval rows. Superseded or revoked history was never
    # carried up, so only holders of a live-shaped approval are restored.
    op.execute("""
        INSERT INTO public.strategy_approvals (
            approval_id, plan_id, strategy_id, account_id, reservation_id,
            plan_hash, exposure_snapshot_version, exposure_snapshot_hash,
            reconciliation_version, catalog_generation, session_product_snapshot,
            strategy_version_id, version_number, source_sha256, policy_hash,
            option_run_id, based_on_generation, protection_policy_version,
            reserved_option_generation, actor_id, actor_kind, authorization_evidence,
            status, valid_from, valid_until
        )
        SELECT
            r.approval_id, r.plan_id, r.canonical_strategy_id, r.account_id,
            (r.approval_pins->>'reservation_id')::uuid,
            r.approval_pins->>'plan_hash',
            (r.approval_pins->>'exposure_snapshot_version')::bigint,
            r.approval_pins->>'exposure_snapshot_hash',
            (r.approval_pins->>'reconciliation_version')::bigint,
            (r.approval_pins->>'catalog_generation')::uuid,
            COALESCE(r.approval_pins->'session_product_snapshot', '{}'::jsonb),
            r.approval_pins->>'strategy_version_id',
            (r.approval_pins->>'version_number')::integer,
            r.approval_pins->>'source_sha256',
            r.approval_pins->>'policy_hash',
            r.approval_pins->>'option_run_id',
            (r.approval_pins->>'based_on_generation')::bigint,
            r.approval_pins->>'protection_policy_version',
            (r.approval_pins->>'reserved_option_generation')::bigint,
            r.approval_pins->>'actor_id',
            COALESCE(r.approval_actor_kind, 'manual'),
            COALESCE(r.approval_evidence, '{}'::jsonb),
            r.approval_status, r.approval_valid_from, r.approval_valid_until
        FROM public.hosted_execution_requests AS r
        WHERE r.approval_status IN ('active', 'superseded', 'revoked', 'expired')
          AND r.approval_id IS NOT NULL
          AND r.approval_valid_from IS NOT NULL
          AND r.approval_valid_until IS NOT NULL
    """)
    op.execute("""
        UPDATE public.hosted_execution_requests
        SET approval_id = NULL
        WHERE approval_id IS NOT NULL
          AND approval_id NOT IN (SELECT approval_id FROM public.strategy_approvals)
    """)
    op.execute("DROP INDEX IF EXISTS public.idx_hosted_execution_request_approval_id")
    op.execute("DROP INDEX IF EXISTS public.idx_hosted_execution_request_approval_scope")
    op.execute(
        "DROP INDEX IF EXISTS public.uq_hosted_execution_request_approval_option_generation"
    )
    op.execute("DROP INDEX IF EXISTS public.uq_hosted_execution_request_approval_plan_active")
    op.execute("""
        ALTER TABLE public.hosted_execution_requests
            DROP CONSTRAINT IF EXISTS ck_hosted_execution_request_approval_status,
            DROP COLUMN approval_valid_until,
            DROP COLUMN approval_valid_from,
            DROP COLUMN approval_evidence,
            DROP COLUMN approval_actor_kind,
            DROP COLUMN approval_status,
            DROP COLUMN approval_pins,
            ADD CONSTRAINT fk_hosted_execution_request_approval
                FOREIGN KEY (approval_id)
                REFERENCES public.strategy_approvals (approval_id) ON DELETE RESTRICT
    """)

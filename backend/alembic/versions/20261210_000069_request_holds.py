"""The money hold lives on the execution request; drop strategy_reservations.

A plan's capacity hold ("reservation") is written by ``ExecutionRequestService.dispatch``
for one ``hosted_execution_requests`` row, so the hold is stored on that row (the
"holder") instead of in a table of its own. ``hold_status`` is the hold's lifecycle and
stays separate from the request's ``status``. One holder per plan: the partial unique
index on ``plan_id WHERE hold_status <> 'none'``. A request that reuses the plan's hold
points at the holder through ``reservation_id`` (now the holder's ``request_id``).

The append-only event table is kept as the audit trail, renamed
``hosted_execution_request_hold_events`` and keyed by ``request_id``. Code no longer reads
it for state: ``hold_advanced_at``, ``hold_consumed_at`` and ``hold_staged_increases``
carry those facts.

The upgrade picks a holder request for every hold (the oldest request that recorded the
reservation id, else the oldest request of the plan). A hold that still matters (active,
renewed, action_required or consumed) with no request at all aborts the migration with a
clear error; released and expired holds without a request are dropped, with their events
(history may be removed). The downgrade recreates ``strategy_reservations`` from the
holders, with ``reservation_id`` equal to the holder's request id.
"""

from alembic import op

revision = "20261210_000069"
down_revision = "20261210_000068"
branch_labels = None
depends_on = None

_EVENT_CHECK = (
    "event IN ('created', 'renewed', 'advanced', 'consumed', 'released', 'expired', "
    "'action_required', 'disposition_confirmed', 'staged_increase_authorized')"
)


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.hosted_execution_requests
            ADD COLUMN hold_status TEXT NOT NULL DEFAULT 'none',
            ADD COLUMN hold_notional_inr DOUBLE PRECISION NOT NULL DEFAULT 0,
            ADD COLUMN hold_margin_evidence JSONB,
            ADD COLUMN hold_margin_as_of TIMESTAMPTZ,
            ADD COLUMN hold_valid_until TIMESTAMPTZ,
            ADD COLUMN hold_created_at TIMESTAMPTZ,
            ADD COLUMN hold_renewed_at TIMESTAMPTZ,
            ADD COLUMN hold_advanced_at TIMESTAMPTZ,
            ADD COLUMN hold_consumed_at TIMESTAMPTZ,
            ADD COLUMN hold_released_at TIMESTAMPTZ,
            ADD COLUMN hold_release_reason TEXT,
            ADD COLUMN hold_staged_increases JSONB NOT NULL DEFAULT '{}'::jsonb
    """)
    # The request's link to its hold is a plain id from here on (the holder's
    # request id), so the foreign key goes and the column becomes text.
    op.execute(
        "ALTER TABLE public.hosted_execution_requests "
        "DROP CONSTRAINT IF EXISTS fk_hosted_execution_request_reservation"
    )
    op.execute(
        "ALTER TABLE public.hosted_execution_requests "
        "ALTER COLUMN reservation_id TYPE TEXT USING reservation_id::text"
    )
    # One holder request per reservation: the oldest request that recorded the
    # reservation id, else the oldest request of the plan.
    op.execute("""
        CREATE TEMP TABLE _hold_holders ON COMMIT DROP AS
        SELECT s.reservation_id, s.status,
               COALESCE(
                   (SELECT r.request_id FROM public.hosted_execution_requests r
                    WHERE r.reservation_id = s.reservation_id::text
                      AND r.plan_id = s.plan_id
                    ORDER BY r.created_at, r.request_id LIMIT 1),
                   (SELECT r.request_id FROM public.hosted_execution_requests r
                    WHERE r.plan_id = s.plan_id
                    ORDER BY r.created_at, r.request_id LIMIT 1)
               ) AS request_id
        FROM public.strategy_reservations s
    """)
    op.execute("""
        DO $$
        DECLARE orphan TEXT;
        BEGIN
            SELECT string_agg(reservation_id::text || ' (' || status || ')', ', ')
              INTO orphan
              FROM _hold_holders
             WHERE request_id IS NULL
               AND status IN ('active', 'renewed', 'action_required', 'consumed');
            IF orphan IS NOT NULL THEN
                RAISE EXCEPTION
                    'migration 20261210_000069 aborted: these reservations still hold or back '
                    'capacity but no execution request exists to hold them: %', orphan;
            END IF;
        END $$
    """)
    op.execute("""
        UPDATE public.hosted_execution_requests AS r
        SET hold_status = s.status,
            hold_notional_inr = s.reserved_notional_inr,
            hold_margin_evidence = s.margin_evidence,
            hold_margin_as_of = s.margin_as_of,
            hold_valid_until = s.valid_until,
            hold_created_at = s.created_at,
            hold_renewed_at = s.renewed_at,
            hold_released_at = s.released_at,
            hold_release_reason = s.release_reason,
            hold_advanced_at = (
                SELECT MIN(e.created_at) FROM public.strategy_reservation_events e
                WHERE e.reservation_id = s.reservation_id AND e.event = 'advanced'),
            hold_consumed_at = (
                SELECT MAX(e.created_at) FROM public.strategy_reservation_events e
                WHERE e.reservation_id = s.reservation_id AND e.event = 'consumed'),
            hold_staged_increases = COALESCE((
                SELECT jsonb_object_agg(k.key, k.total) FROM (
                    SELECT e.detail->>'authorization_key' AS key,
                           SUM(COALESCE((e.detail->>'increase_inr')::double precision, 0)) AS total
                    FROM public.strategy_reservation_events e
                    WHERE e.reservation_id = s.reservation_id
                      AND e.event = 'staged_increase_authorized'
                      AND e.detail->>'authorization_key' IS NOT NULL
                    GROUP BY e.detail->>'authorization_key') k), '{}'::jsonb),
            evaluation_id = COALESCE(r.evaluation_id, s.evaluation_id)
        FROM public.strategy_reservations s
        JOIN _hold_holders h ON h.reservation_id = s.reservation_id
        WHERE r.request_id = h.request_id
    """)
    # Every request that pointed at the old reservation id now points at the holder
    # (a request that recorded none still records none), and so do the pins an
    # approval carries.
    op.execute("""
        UPDATE public.hosted_execution_requests AS r
        SET reservation_id = h.request_id
        FROM _hold_holders h
        WHERE h.request_id IS NOT NULL
          AND r.reservation_id = h.reservation_id::text
    """)
    op.execute("""
        UPDATE public.hosted_execution_requests AS r
        SET approval_pins = jsonb_set(
                r.approval_pins, '{reservation_id}', to_jsonb(h.request_id::text))
        FROM _hold_holders h
        WHERE h.request_id IS NOT NULL
          AND r.approval_pins->>'reservation_id' = h.reservation_id::text
    """)
    # The audit table: re-key to the holder request (it is append-only, so the
    # trigger steps aside while the rows are rewritten).
    op.execute(
        "DROP TRIGGER IF EXISTS trg_strategy_reservation_events_immutable "
        "ON public.strategy_reservation_events"
    )
    # The foreign key's name differs between databases (migration 000028 left it
    # to the server), so every foreign key of the table goes.
    op.execute("""
        DO $$
        DECLARE fk RECORD;
        BEGIN
            FOR fk IN SELECT conname FROM pg_constraint
                      WHERE conrelid = 'public.strategy_reservation_events'::regclass
                        AND contype = 'f'
            LOOP
                EXECUTE format(
                    'ALTER TABLE public.strategy_reservation_events DROP CONSTRAINT %I',
                    fk.conname);
            END LOOP;
        END $$
    """)
    op.execute("""
        DELETE FROM public.strategy_reservation_events e
        USING _hold_holders h
        WHERE e.reservation_id = h.reservation_id AND h.request_id IS NULL
    """)
    op.execute("""
        ALTER TABLE public.strategy_reservation_events
            ALTER COLUMN reservation_id TYPE TEXT USING reservation_id::text
    """)
    op.execute("""
        UPDATE public.strategy_reservation_events e
        SET reservation_id = h.request_id
        FROM _hold_holders h
        WHERE e.reservation_id = h.reservation_id::text
    """)
    op.execute(
        "ALTER TABLE public.strategy_reservation_events RENAME COLUMN reservation_id TO request_id"
    )
    op.execute(
        "ALTER TABLE public.strategy_reservation_events "
        "RENAME TO hosted_execution_request_hold_events"
    )
    op.execute(
        "ALTER TABLE public.hosted_execution_request_hold_events "
        "RENAME CONSTRAINT ck_res_event TO ck_hosted_hold_event"
    )
    op.execute("DROP INDEX IF EXISTS public.idx_reservation_events")
    op.execute(
        "ALTER TABLE public.hosted_execution_request_hold_events "
        "ADD CONSTRAINT fk_hosted_hold_event_request FOREIGN KEY (request_id) "
        "REFERENCES public.hosted_execution_requests (request_id) ON DELETE RESTRICT"
    )
    op.execute(
        "CREATE INDEX idx_hosted_hold_events "
        "ON public.hosted_execution_request_hold_events (request_id, created_at)"
    )
    op.execute("DROP FUNCTION IF EXISTS forbid_strategy_reservation_event_mutation()")
    op.execute("""
        CREATE OR REPLACE FUNCTION forbid_hosted_hold_event_mutation() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'hosted_execution_request_hold_events are append-only (insert-only)';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_hosted_hold_events_immutable
            BEFORE UPDATE OR DELETE ON public.hosted_execution_request_hold_events
            FOR EACH ROW EXECUTE FUNCTION forbid_hosted_hold_event_mutation()
    """)
    op.execute("DROP TABLE public.strategy_reservations")
    op.execute("""
        ALTER TABLE public.hosted_execution_requests
            ADD CONSTRAINT ck_hosted_execution_request_hold_status CHECK (hold_status IN
                ('none', 'active', 'renewed', 'action_required',
                 'consumed', 'released', 'expired')),
            ADD CONSTRAINT ck_hosted_execution_request_hold_notional
                CHECK (hold_notional_inr >= 0),
            ADD CONSTRAINT ck_hosted_execution_request_hold_timestamps CHECK (
                hold_status = 'none'
                OR (hold_valid_until IS NOT NULL AND hold_created_at IS NOT NULL))
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_hosted_execution_request_hold_plan "
        "ON public.hosted_execution_requests (plan_id) WHERE hold_status <> 'none'"
    )
    op.execute(
        "CREATE INDEX idx_hosted_execution_request_hold_account "
        "ON public.hosted_execution_requests (account_id, execution_environment, hold_status)"
    )
    op.execute(
        "CREATE INDEX idx_hosted_execution_request_hold_strategy "
        "ON public.hosted_execution_requests "
        "(canonical_strategy_id, account_id, execution_environment, hold_status)"
    )
    op.execute(
        "CREATE INDEX idx_hosted_execution_request_hold_validity "
        "ON public.hosted_execution_requests (hold_status, hold_valid_until)"
    )


def downgrade() -> None:
    op.execute("""
        CREATE TABLE public.strategy_reservations (
            reservation_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            plan_id UUID NOT NULL,
            strategy_id TEXT NOT NULL,
            account_id TEXT NOT NULL,
            evaluation_id TEXT NOT NULL,
            execution_environment TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            reserved_notional_inr DOUBLE PRECISION NOT NULL,
            margin_evidence JSONB,
            margin_as_of TIMESTAMPTZ,
            valid_until TIMESTAMPTZ NOT NULL,
            renewed_at TIMESTAMPTZ,
            released_at TIMESTAMPTZ,
            release_reason TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_reservations_plan UNIQUE (plan_id),
            CONSTRAINT ck_res_execution_environment
                CHECK (execution_environment IN ('live', 'paper', 'dry_run')),
            CONSTRAINT ck_res_status CHECK (status IN (
                'active', 'renewed', 'consumed', 'released', 'expired', 'action_required')),
            CONSTRAINT ck_res_notional_non_negative CHECK (reserved_notional_inr >= 0),
            CONSTRAINT fk_res_plan FOREIGN KEY (plan_id)
                REFERENCES public.strategy_plans (plan_id) ON DELETE RESTRICT,
            CONSTRAINT fk_res_strategy_canonical
                FOREIGN KEY (strategy_id, account_id)
                REFERENCES public.strategies (id, account_scope) ON DELETE RESTRICT
        )
    """)
    op.execute(
        "CREATE INDEX idx_reservations_account_status "
        "ON public.strategy_reservations (account_id, status)"
    )
    op.execute("""
        INSERT INTO public.strategy_reservations (
            reservation_id, plan_id, strategy_id, account_id, evaluation_id,
            execution_environment, status, reserved_notional_inr, margin_evidence,
            margin_as_of, valid_until, renewed_at, released_at, release_reason, created_at
        )
        SELECT r.request_id::uuid, r.plan_id, r.canonical_strategy_id, r.account_id,
               COALESCE(r.evaluation_id, r.plan_id::text), r.execution_environment,
               r.hold_status, r.hold_notional_inr, r.hold_margin_evidence,
               r.hold_margin_as_of, r.hold_valid_until, r.hold_renewed_at,
               r.hold_released_at, r.hold_release_reason, r.hold_created_at
        FROM public.hosted_execution_requests r
        WHERE r.hold_status <> 'none'
    """)
    # Requests that reused a hold keep pointing at the holder id, which is now a
    # reservation id again.
    op.execute("""
        UPDATE public.hosted_execution_requests
        SET reservation_id = NULL
        WHERE reservation_id IS NOT NULL
          AND reservation_id NOT IN (
              SELECT reservation_id::text FROM public.strategy_reservations)
    """)
    op.execute(
        "ALTER TABLE public.hosted_execution_requests "
        "ALTER COLUMN reservation_id TYPE UUID USING reservation_id::uuid"
    )
    op.execute("""
        ALTER TABLE public.hosted_execution_requests
            ADD CONSTRAINT fk_hosted_execution_request_reservation
                FOREIGN KEY (reservation_id)
                REFERENCES public.strategy_reservations (reservation_id) ON DELETE RESTRICT
    """)
    op.execute(
        "DROP TRIGGER IF EXISTS trg_hosted_hold_events_immutable "
        "ON public.hosted_execution_request_hold_events"
    )
    op.execute(
        "DELETE FROM public.hosted_execution_request_hold_events "
        "WHERE request_id NOT IN (SELECT reservation_id::text FROM public.strategy_reservations)"
    )
    op.execute(
        "ALTER TABLE public.hosted_execution_request_hold_events "
        "DROP CONSTRAINT fk_hosted_hold_event_request"
    )
    op.execute("DROP INDEX IF EXISTS public.idx_hosted_hold_events")
    op.execute(
        "ALTER TABLE public.hosted_execution_request_hold_events "
        "RENAME TO strategy_reservation_events"
    )
    op.execute(
        "ALTER TABLE public.strategy_reservation_events "
        "RENAME COLUMN request_id TO reservation_id"
    )
    op.execute(
        "ALTER TABLE public.strategy_reservation_events "
        "RENAME CONSTRAINT ck_hosted_hold_event TO ck_res_event"
    )
    op.execute("""
        ALTER TABLE public.strategy_reservation_events
            ALTER COLUMN reservation_id TYPE UUID USING reservation_id::uuid
    """)
    op.execute(
        "ALTER TABLE public.strategy_reservation_events ADD CONSTRAINT fk_res_event_reservation "
        "FOREIGN KEY (reservation_id) "
        "REFERENCES public.strategy_reservations (reservation_id) ON DELETE RESTRICT"
    )
    op.execute(
        "CREATE INDEX idx_reservation_events "
        "ON public.strategy_reservation_events (reservation_id, created_at)"
    )
    op.execute("DROP FUNCTION IF EXISTS forbid_hosted_hold_event_mutation()")
    op.execute("""
        CREATE OR REPLACE FUNCTION forbid_strategy_reservation_event_mutation() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'strategy_reservation_events are append-only (insert-only)';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_strategy_reservation_events_immutable
            BEFORE UPDATE OR DELETE ON public.strategy_reservation_events
            FOR EACH ROW EXECUTE FUNCTION forbid_strategy_reservation_event_mutation()
    """)
    for name in (
        "idx_hosted_execution_request_hold_validity",
        "idx_hosted_execution_request_hold_strategy",
        "idx_hosted_execution_request_hold_account",
        "uq_hosted_execution_request_hold_plan",
    ):
        op.execute(f"DROP INDEX IF EXISTS public.{name}")
    op.execute("""
        ALTER TABLE public.hosted_execution_requests
            DROP CONSTRAINT IF EXISTS ck_hosted_execution_request_hold_timestamps,
            DROP CONSTRAINT IF EXISTS ck_hosted_execution_request_hold_notional,
            DROP CONSTRAINT IF EXISTS ck_hosted_execution_request_hold_status,
            DROP COLUMN hold_staged_increases,
            DROP COLUMN hold_release_reason,
            DROP COLUMN hold_released_at,
            DROP COLUMN hold_consumed_at,
            DROP COLUMN hold_advanced_at,
            DROP COLUMN hold_renewed_at,
            DROP COLUMN hold_created_at,
            DROP COLUMN hold_valid_until,
            DROP COLUMN hold_margin_as_of,
            DROP COLUMN hold_margin_evidence,
            DROP COLUMN hold_notional_inr,
            DROP COLUMN hold_status
    """)

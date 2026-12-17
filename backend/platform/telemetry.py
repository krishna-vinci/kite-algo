"""Read operating evidence for an authenticated owner and account."""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import bindparam, text
from sqlalchemy.exc import SQLAlchemyError

from backend.platform.status import LIVE_JOB_STATUSES, _age_seconds, _utc, mask_account_scope

logger = logging.getLogger(__name__)
_ORDER_EVENT_LOOKBACK = timedelta(days=1)
_IST = ZoneInfo("Asia/Kolkata")
_ACCEPTED_STATUSES = ("OPEN", "TRIGGER PENDING", "COMPLETE")


def _snapshot(db, sql, scope, **expanding):
    statement = text(sql).bindparams(*(bindparam(key, expanding=True) for key in expanding))
    return db.execute(statement, {**scope, **expanding}).mappings().one_or_none()


def _evidence(source, row):
    return {
        "state": "recorded" if row else "unknown",
        "source": source,
        **{
            key: value.isoformat() if isinstance(value, datetime) else value
            for key, value in (row or {}).items()
        },
        "next_action": None,
    }


def _writer_queue_evidence():
    # The app bootstrap owns the writer. A status read should not import and
    # instantiate it in a process where the app has not loaded it.
    module = sys.modules.get("backend.broker_api.orders.writer")
    writer = getattr(module, "kite_writer", None)
    if writer is None:
        return None
    snapshot = writer.health_snapshot()
    return {
        "scope": "process",
        "owns_writer_lock": snapshot["owns_writer_lock"],
        "ready": snapshot["ready"],
        "queued": {priority: snapshot["queued"][priority] for priority in ("reduction", "normal")},
        "in_flight": snapshot["in_flight"],
    }


def telemetry_view(session_factory, *, now: datetime, owner_id: str, account_id: str) -> dict:
    order_window_start = now - _ORDER_EVENT_LOOKBACK
    view = {
        "observed_at": now.isoformat(),
        "account_scope": mask_account_scope(account_id) if account_id else None,
        "order_event_window_start": order_window_start.isoformat(),
        "last_decision": _evidence("worker_decision_event", None),
        "supervisor_lease": _evidence("earliest_active_job_lease_expiry", None),
        "strategy_progress": _evidence("explicit_job_progress", None),
        "writer_queue": {**_evidence("in_process_kite_writer_queue", None), "scope": "process"},
        "dispatch_queue": _evidence("live_execution_requests_waiting_for_dispatch", None),
        "ingestion_lag": _evidence("canonical_event_processing", None),
        "ingestion_backlog": _evidence("oldest_pending_or_processing_canonical_event", None),
        "ingestion_failure": _evidence("historical_canonical_event_failure", None),
        "oldest_unknown": _evidence("kite_write_claim", None),
        "last_trigger": _evidence("protection_exit_claim", None),
        "broker_acceptance": _evidence("first_canonical_acceptance_observation", None),
        "partial_fill": _evidence("canonical_partial_fill_observation", None),
        "confirmed_flat": _evidence("completed_close_of_supported_account_positions", None),
    }
    if not owner_id or not account_id or account_id == "kite:unknown":
        return view
    if (writer_queue := _writer_queue_evidence()) is not None:
        view["writer_queue"] = _evidence("in_process_kite_writer_queue", writer_queue)

    day_start = now.astimezone(_IST).replace(hour=0, minute=0, second=0, microsecond=0)
    scope = {
        "owner": owner_id,
        "account": account_id,
        "order_window_start": order_window_start,
        "day_start": day_start.astimezone(timezone.utc),
    }
    try:
        with session_factory() as db:
            rows = _read_evidence(db, scope)
    except SQLAlchemyError as exc:
        logger.warning("Platform telemetry store unavailable (%s)", type(exc).__name__)
        return view

    for key, row in rows.items():
        if row is not None:
            view[key] = _evidence(view[key]["source"], row)

    if (lease := rows["supervisor_lease"]) is not None and (expiry := _utc(lease["expires_at"])):
        view["supervisor_lease"]["state"] = "active" if expiry > now else "expired"
        if expiry <= now:
            view["supervisor_lease"]["next_action"] = "Inspect the affected job and supervisor."
    if (ingestion := rows["ingestion_lag"]) is not None:
        received = _utc(ingestion["received_at"])
        processed = _utc(ingestion["processed_at"])
        if received is not None and processed is not None and processed >= received:
            view["ingestion_lag"]["delay_seconds"] = (processed - received).total_seconds()
        else:
            view["ingestion_lag"] = _evidence("canonical_event_processing", None)
    if (pending := rows["ingestion_backlog"]) is not None:
        view["ingestion_backlog"]["age_seconds"] = _age_seconds(pending["received_at"], now)
        view["ingestion_backlog"]["next_action"] = "Inspect order ingestion for this event."
    if rows["ingestion_failure"] is not None:
        view["ingestion_failure"]["next_action"] = "Inspect the canonical event and reconcile the affected order."
    if (claim := rows["oldest_unknown"]) is not None:
        view["oldest_unknown"]["claim_age_seconds"] = _age_seconds(claim["claim_created_at"], now)
        view["oldest_unknown"]["next_action"] = "Reconcile the write claim and Kite order history before retrying."
    if rows["partial_fill"] is not None:
        view["partial_fill"]["next_action"] = "Verify the remaining quantity and reconciled trades for this order."
    return view


def _read_evidence(db, scope):
    # Only the migrated PostgreSQL store has admission's settlement ledger.
    # Keep broker imports out of startup and the lightweight SQLite adapter.
    settled = "FALSE"
    if db.get_bind().dialect.name == "postgresql":
        from backend.broker_api.orders.admission import CNC_SETTLED_ORDER

        settled = CNC_SETTLED_ORDER

    return {
        "last_decision": _snapshot(db, """
            SELECT e.created_at AS recorded_at, e.strategy_run_id AS run_id, b.strategy_id, e.event_type
            FROM public.worker_execution_events e
            JOIN public.strategy_run_bindings b USING (strategy_run_id, account_id)
            WHERE b.owner_id = :owner AND b.account_id = :account
              AND e.event_kind = 'decision' AND e.event_source = 'worker'
            ORDER BY e.created_at DESC, e.cursor DESC LIMIT 1
        """, scope),
        "supervisor_lease": _snapshot(db, """
            SELECT id AS job_id, strategy_id, attempt, lease_until AS expires_at
            FROM public.strategy_jobs
            WHERE owner_id = :owner AND account_scope = :account
              AND status IN :live_statuses AND lease_until IS NOT NULL
            ORDER BY lease_until, id LIMIT 1
        """, scope, live_statuses=LIVE_JOB_STATUSES),
        "strategy_progress": _snapshot(db, """
            SELECT id AS job_id, strategy_id, last_progress_at AS recorded_at
            FROM public.strategy_jobs
            WHERE owner_id = :owner AND account_scope = :account AND last_progress_at IS NOT NULL
            ORDER BY last_progress_at DESC, id LIMIT 1
        """, scope),
        "dispatch_queue": _snapshot(db, """
            SELECT COUNT(*) AS depth, MIN(created_at) AS oldest_request_created_at
            FROM public.hosted_execution_requests
            WHERE owner_id = :owner AND account_id = :account
              AND execution_environment = 'live' AND status = 'queued'
        """, scope),
        "ingestion_lag": _snapshot(db, """
            SELECT order_id, created_at AS received_at, processed_at
            FROM public.canonical_order_events
            WHERE account_id = :account AND processing_state = 'processed'
              AND created_at >= :order_window_start AND processed_at >= created_at
            ORDER BY processed_at DESC, id DESC LIMIT 1
        """, scope),
        "ingestion_backlog": _snapshot(db, """
            SELECT order_id, created_at AS received_at, processing_state
            FROM public.canonical_order_events
            WHERE account_id = :account AND processing_state IN ('pending', 'processing')
            ORDER BY created_at, id LIMIT 1
        """, scope),
        "ingestion_failure": _snapshot(db, """
            SELECT id AS event_id, order_id, created_at AS received_at
            FROM public.canonical_order_events
            WHERE account_id = :account AND processing_state = 'failed' AND created_at >= :order_window_start
            ORDER BY created_at DESC, id DESC LIMIT 1
        """, scope),
        "oldest_unknown": _snapshot(db, f"""
            SELECT claim_id, created_at AS claim_created_at, exchange, tradingsymbol, product
            FROM public.kite_write_claims
            WHERE account_id = :account
              AND (state = 'unknown' OR (
                  state IN ('placed', 'working') AND created_at < :day_start AND NOT ({settled})
              ))
            ORDER BY created_at, claim_id LIMIT 1
        """, scope),
        "last_trigger": _snapshot(db, """
            SELECT t.triggered_at AS recorded_at, t.worker_run_id AS run_id, b.strategy_id,
                   t.option_run_id, t.claim_key
            FROM public.journal_v3_protection_triggers t
            JOIN public.strategy_run_bindings b ON b.strategy_run_id = t.worker_run_id
            WHERE b.owner_id = :owner AND b.account_id = :account
              AND NULLIF(t.state->>'exit_claimed_at', '') IS NOT NULL
            ORDER BY t.triggered_at DESC, t.claim_key DESC LIMIT 1
        """, scope),
        "broker_acceptance": _snapshot(db, """
            SELECT c.order_id, c.created_at AS recorded_at, c.status AS observed_order_status
            FROM public.canonical_order_events c
            WHERE c.account_id = :account AND c.created_at >= :order_window_start
              AND c.order_id <> '' AND c.status IN :accepted
              AND NOT EXISTS (
                  SELECT 1 FROM public.canonical_order_events prior
                  WHERE prior.account_id = c.account_id AND prior.order_id = c.order_id
                    AND prior.status IN :accepted
                    AND (prior.created_at, prior.id) < (c.created_at, c.id)
              )
            ORDER BY c.created_at DESC, c.id DESC LIMIT 1
        """, scope, accepted=_ACCEPTED_STATUSES),
        "partial_fill": _snapshot(db, """
            SELECT order_id, created_at AS recorded_at, quantity, filled_quantity
            FROM public.canonical_order_events
            WHERE account_id = :account AND created_at >= :order_window_start
              AND order_id <> '' AND filled_quantity > 0 AND filled_quantity < quantity
            ORDER BY created_at DESC, id DESC LIMIT 1
        """, scope),
        "confirmed_flat": _snapshot(db, """
            SELECT operation_id, updated_at AS close_completed_at
            FROM public.account_close_operations
            WHERE account_id = :account AND actor = :owner AND state = 'complete'
            ORDER BY updated_at DESC, operation_id DESC LIMIT 1
        """, scope),
    }

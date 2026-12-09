"""Persistence for the interval job that currently protects an MIS book."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import text


def has_exit(state):
    return bool(state.get("exit_claim_id") or state.get("exit_submitted") or state.get("triggered_rule"))


def preserve_extrema(current, proposed):
    positions = dict(current.get("position_states") or {})
    for key, leg in (proposed.get("position_states") or {}).items():
        previous = positions.get(key, {})
        old, new, side = previous.get("best_price"), leg.get("best_price"), leg.get("side")
        if old is not None and new is not None and side == previous.get("side"):
            if (side == "BUY" and old > new) or (side == "SELL" and old < new):
                leg = {**leg, "best_price": old}
        positions[key] = leg
    peaks = [value for value in (current.get("best_basket_pnl_pct"), proposed.get("best_basket_pnl_pct"))
             if value is not None]
    return {**proposed, "position_states": positions, "best_basket_pnl_pct": max(peaks, default=None)}


def owner(db, *, strategy_id, owner_id, account_scope, execution_mode, exclude_job=None, lock=False):
    return db.execute(text("""
        SELECT r.strategy_run_id, r.runtime_state_json
        FROM public.strategy_jobs j
        JOIN public.algo_worker_runs r ON r.strategy_run_id = j.run_id
        WHERE j.strategy_id = :strategy AND j.owner_id = :owner AND j.account_scope = :account
          AND j.execution_mode = :environment AND j.handoff_at IS NOT NULL
          AND j.identity_json ->> 'slot_expires_at' IS NOT NULL
          AND j.capabilities_snapshot -> 'capabilities' ->> 'trade' = 'true'
          AND r.status IN ('open', 'exiting')
          AND j.id IS DISTINCT FROM :job
        ORDER BY j.handoff_at DESC, j.id DESC
        LIMIT 1
    """ + (" FOR UPDATE OF r" if lock else "")), {
        "strategy": strategy_id, "owner": owner_id, "account": account_scope,
        "environment": execution_mode, "job": exclude_job,
    }).mappings().first()


def handoff(db, job, run_id):
    """Move the policy and its state under the same locks as credential handoff."""
    from backend.strategies.continuation import ContinuationCollector
    from backend.strategies.settlement import ExecutionBarrier

    book = dict(account_id=job.account_scope, strategy_id=job.strategy_id, execution_environment=job.execution_mode)
    ExecutionBarrier().lock_book(db, **book)
    previous = owner(db, strategy_id=job.strategy_id, owner_id=job.owner_id, account_scope=job.account_scope,
                     execution_mode=job.execution_mode, exclude_job=job.id, lock=True)
    patch = {"interval_protection": True}
    if previous is not None:
        prior = previous["runtime_state_json"]
        if has_exit(prior.get("backend_protection_state") or {}):
            return False
        evidence = ContinuationCollector._book_state(
            db, account_id=job.account_scope, strategy_id=job.strategy_id, environment=job.execution_mode,
        )
        if evidence.get("book_state") != "published" or evidence.get("mis"):
            current = db.execute(text("""
                SELECT runtime_state_json FROM public.algo_worker_runs WHERE strategy_run_id = :run_id
            """), {"run_id": run_id}).scalar_one()
            if prior.get("backend_protection"):
                patch["backend_protection"] = {
                    **prior["backend_protection"],
                    "operations": (current.get("backend_protection") or {}).get("operations", {}),
                }
            if prior.get("backend_protection_state"):
                patch["backend_protection_state"] = prior["backend_protection_state"]
        db.execute(text("""
            UPDATE public.algo_worker_runs
            SET status = 'closed', closed_at = NOW(), updated_at = NOW(),
                runtime_state_json = runtime_state_json || jsonb_build_object('interval_protection_released', true)
            WHERE strategy_run_id = :run_id
        """), {"run_id": previous["strategy_run_id"]})
    return bool(db.execute(text("""
        UPDATE public.algo_worker_runs
        SET runtime_state_json = runtime_state_json || CAST(:patch AS jsonb), updated_at = NOW()
        WHERE strategy_run_id = :run_id AND status = 'open'
    """), {"run_id": run_id, "patch": json.dumps(patch)}).rowcount)


def lock_strategy(db, run_id):
    """Take the dispatch lock before claiming an interval protection exit."""
    scope = db.execute(text("""
        SELECT s.id AS strategy, j.id AS job, j.account_scope AS account, j.execution_mode AS environment
        FROM public.hosted_strategies s
        JOIN public.strategy_jobs j ON j.strategy_id = s.id AND j.owner_id = s.owner_id
        JOIN public.algo_worker_runs r ON r.strategy_run_id = j.run_id
        WHERE r.strategy_run_id = :run_id AND j.handoff_at IS NOT NULL
          AND j.identity_json ->> 'slot_expires_at' IS NOT NULL
          AND j.capabilities_snapshot -> 'capabilities' ->> 'trade' = 'true'
        FOR UPDATE OF s
    """), {"run_id": run_id}).mappings().one_or_none()
    if scope is None:
        return None
    job = db.execute(text("""
        SELECT j.completion_state, j.exit_code, j.process_cleanup_state,
               t.last_heartbeat_at AS token_heartbeat
        FROM public.strategy_jobs j
        LEFT JOIN public.algo_worker_tokens t ON t.token_id = j.token_id
        WHERE j.id = :job FOR UPDATE OF j
    """), scope).mappings().one()
    return {**scope, **job}


def worker_still_stale(scope, run, state):
    if (scope["completion_state"] == "exited" and scope["exit_code"] == 0
            and scope["process_cleanup_state"] == "confirmed" and not run["worker_session_nonce"]):
        return False
    heartbeat = run["last_heartbeat_at"] or scope["token_heartbeat"] or run["worker_session_claimed_at"]
    operations = ((run["runtime_state"].get("backend_protection") or {}).get("operations") or {})
    if heartbeat is None or not operations.get("exit_on_worker_stale"):
        return False
    age = (datetime.fromisoformat(state["triggered_at"]) - heartbeat).total_seconds()
    return age >= int(operations["worker_stale_sec"])


def fence_jobs(db, scope):
    db.execute(text("""
        UPDATE public.strategy_jobs
        SET desired_state = 'stopped', stop_requested_at = NOW(),
            stop_requested_by = 'host:protection', updated_at = NOW(),
            status = CASE WHEN status = 'queued' THEN 'stopped' ELSE status END
        WHERE strategy_id = :strategy AND account_scope = :account AND execution_mode = :environment
          AND desired_state = 'started'
          AND (id = :job OR status IN ('queued', 'starting', 'running'))
    """), scope)

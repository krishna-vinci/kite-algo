"""Strategy-written observations. Never use these as accounting or authority."""
from __future__ import annotations

import hashlib
import json

from fastapi import HTTPException
from sqlalchemy import text

from backend.api.services.hosted_strategy_authz import authorize_account_scope
from kite_algo_worker.reports import validate_report


def report_identity(db, run_id, account, payload):
    report = payload.metadata["strategy_report"]
    try:
        validate_report(report)
    except (ValueError, TypeError):
        raise HTTPException(422, "Invalid strategy report") from None
    if (set(payload.metadata) != {"strategy_report"} or payload.decision_type != "note"
            or payload.action != "observe" or payload.related_resource_id
            or payload.related_resource_type or payload.basket_execution_id):
        raise HTTPException(422, "Reports are standalone observations")
    # An unkeyed panel can move A → B → A. Collapse consecutive repeats only.
    key = [report["title"], report["decision_id"]]
    ref = hashlib.sha256(json.dumps(key).encode()).hexdigest()
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
               {"key": f"report:{run_id}:{ref}"})
    prior = db.execute(text("""
        SELECT cursor, payload_json #> '{metadata,strategy_report}' AS report
        FROM public.worker_execution_events
        WHERE strategy_run_id=:run AND account_id=:account
          AND related_resource_type='strategy_report' AND related_resource_id=:ref
        ORDER BY cursor DESC LIMIT 1
    """), dict(run=run_id, account=account, ref=ref)).mappings().first()
    if prior and prior.report == report:
        return ref, prior.cursor
    if prior and report["decision_id"]:
        raise HTTPException(409, "A different report already exists for this decision")
    return ref, None


def strategy_reports(db, owner, strategy_id, mode, job_id=None):
    # Pick the job first. A new run with no report must not inherit the previous run's panels.
    events = db.execute(text("""
        WITH job AS (
            SELECT j.id, j.run_id, j.account_scope, j.version_id
            FROM public.strategy_jobs j
            JOIN public.hosted_strategies h ON h.id=j.strategy_id AND h.owner_id=j.owner_id
            WHERE j.owner_id=:owner AND j.strategy_id=:sid AND j.execution_mode=:mode
              AND j.account_scope=h.default_account_scope AND (:job IS NULL OR j.id=:job)
            ORDER BY j.created_at DESC, j.id DESC LIMIT 1
        )
        SELECT job.id AS job_id, job.run_id, job.version_id, job.account_scope, e.created_at,
               e.payload_json #> '{metadata,strategy_report}' AS report
        FROM job JOIN public.worker_execution_events e
          ON e.strategy_run_id=job.run_id AND e.account_id=job.account_scope
        JOIN public.strategy_run_bindings b USING (strategy_run_id, account_id)
        WHERE e.related_resource_type='strategy_report' AND e.event_source='worker'
          AND b.owner_id=:owner AND b.strategy_id=:sid AND b.execution_environment=:mode
          AND e.event_type='decision.note' AND e.event_kind='decision'
        ORDER BY e.cursor DESC LIMIT 32
    """), dict(owner=owner, sid=strategy_id, mode=mode, job=job_id)).mappings()
    latest = {}
    for row in events:
        try:
            validate_report(row.report)
        except (ValueError, TypeError):
            continue
        latest.setdefault(row.report["title"], dict(
            row.report, recorded_at=row.created_at, job_id=row.job_id, run_id=row.run_id,
            version_id=row.version_id, mode=mode,
        ))
        if len(latest) == 8:
            break
    result = {"reports": list(latest.values())}
    if latest:
        account = authorize_account_scope(row.account_scope)
        steps = _execution(db, job=row.job_id, run=row.run_id, account=account, sid=strategy_id, mode=mode)
        if steps:
            result["execution"] = steps[:50]
            result["execution_truncated"] = len(steps) > 50
    return result


def _execution(db, **scope):
    """Read platform evidence for this job, never quantities supplied by a report."""
    steps = db.execute(text("""
        WITH plans AS (
            SELECT plan_id, created_at FROM public.strategy_plans
            WHERE job_id=:job AND strategy_run_id=:run AND account_id=:account AND strategy_id=:sid
              AND plan_kind IN ('single_instrument', 'target_weights') AND payload->>'product'='CNC'
        )
        SELECT p.created_at, s.step_no, s.detail->>'tradingsymbol' AS symbol, s.detail->>'side' AS side,
               s.detail->'quantity' AS requested, coalesce(f.status, e.event) AS state,
               to_jsonb(coalesce(f.filled_quantity, e.filled_quantity)) AS filled,
               greatest(s.created_at, e.created_at, f.updated_at) AS recorded_at
        FROM plans p JOIN public.strategy_plan_execution_events s USING (plan_id)
        LEFT JOIN LATERAL (
            SELECT event, filled_quantity, paper_order_id, created_at
            FROM public.strategy_plan_execution_events
            WHERE plan_id=p.plan_id AND step_no=s.step_no AND event <> 'submitted'
            ORDER BY created_at DESC LIMIT 1
        ) e ON true
        LEFT JOIN public.paper_order_fill_progress f
          ON f.account_scope=:account AND f.paper_order_id=e.paper_order_id
        WHERE :mode='paper' AND s.event='submitted'
        UNION ALL
        SELECT p.created_at, s.step_no, s.detail #>> '{step_spec,tradingsymbol}',
               s.detail #>> '{step_spec,side}',
               coalesce(s.detail->'released_quantity', s.detail #> '{execution_order,quantity}',
                        s.detail #> '{step_spec,quantity}'),
               CASE WHEN s.state='pending' AND nullif(s.broker_order_ids ->> 0, '') IS NULL
                    THEN 'unknown' ELSE s.state END,
               coalesce(s.detail #> '{cursor,filled_quantity}', s.detail->'filled_quantity'),
               s.updated_at
        FROM plans p JOIN public.order_request_steps s USING (plan_id)
        WHERE :mode='live' AND s.execution_environment='live' AND s.strategy_id=:sid
          AND s.account_id=:account AND s.state NOT IN ('no_op', 'withheld')
        ORDER BY created_at DESC, step_no LIMIT 51
    """), scope).mappings()
    rows = []
    for step in steps:
        qty, filled = step.requested, step.filled
        if type(qty) is not int or qty <= 0 or not step.symbol or step.side not in ('BUY', 'SELL'):
            continue
        if type(filled) is not int or filled <= 0:
            filled = None
        # A submission claim alone does not prove acceptance. A failed paper
        # call can mean a lost reply. Neither is evidence of a zero fill.
        status, pending = "unknown", None
        if step.state == "filled" and filled == qty:
            status = "filled"
        elif step.state in ("rejected", "cancelled", "residual_abandoned"):
            status = "failed"
        elif step.state in ("pending", "open", "partial", "partially_filled"):
            status = "pending"
            if filled and filled < qty:
                pending = qty - filled
        rows.append(dict(symbol=step.symbol, side=step.side, requested_quantity=qty,
                         filled_quantity=filled, pending_quantity=pending, status=status,
                         recorded_at=step.recorded_at))
    return rows

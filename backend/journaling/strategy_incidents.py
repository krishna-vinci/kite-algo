"""Collapse repeated execution and protection events into journal incidents."""

from backend.broker_api.core.timestamps import parse_kite_timestamp
from backend.journaling.repositories.strategy_trades import _rows


def collect_incidents(db, *, account, environment, strategies, runs, start, end):
    grouped = {}

    def add(kind, reason, at, strategy=None, option_run=None, *, first_at=None):
        if at is None or not start <= at <= end:
            return
        reason = str(reason or "unknown")
        key = (kind, reason, strategy, option_run)
        incident = grouped.setdefault(key, {
            "kind": kind, "reason": reason, "count": 0, "strategy_id": strategy,
            "option_run_id": option_run, "first_at": first_at or at, "last_at": at,
        })
        incident["count"] += 1
        incident["first_at"] = min(incident["first_at"], first_at or at)
        incident["last_at"] = max(incident["last_at"], at)

    args = {
        "account": account, "environment": environment, "start": start, "end": end,
        "strategies": list(strategies),
    }
    for run_id, run in runs.items():
        attempts = {}
        for order in run["orders"]:
            if order.get("stage_digest"):
                attempts[(order["stage_digest"], order.get("attempt", 1))] = order
        strategy = run["strategy_id"]
        for (_, attempt), order in attempts.items():
            at = parse_kite_timestamp(order.get("resolved_at") or order.get("recorded_at"))
            if order.get("state") in {"rejected", "not_sent"}:
                add("stage_refusal", order.get("reason"), at, strategy, run_id)
            if order.get("state") == "unknown":
                add("network_gap", order.get("reason"), at, strategy, run_id)
            if isinstance(attempt, int) and attempt > 1:
                add("retry", "option_exit_stage", at, strategy, run_id)

    for row in _rows(db, """
        SELECT r.strategy_id, b.option_run_id, r.refusal_code, r.created_at
        FROM public.hosted_execution_requests r
        LEFT JOIN public.strategy_plan_option_runs b ON b.plan_id = r.plan_id
        WHERE r.account_id = :account AND r.execution_environment = :environment
          AND r.strategy_id = ANY(:strategies) AND r.refusal_code IS NOT NULL
          AND r.created_at BETWEEN :start AND :end
    """, args):
        add("refusal", row["refusal_code"], row["created_at"], row["strategy_id"], row["option_run_id"])

    for row in _rows(db, """
        SELECT j.strategy_id, j.evidence_json ->> 'option_run_id' AS option_run_id, j.reason_code, j.created_at
        FROM public.strategy_job_reconciliations j JOIN public.strategy_jobs job ON job.id = j.job_id
        WHERE job.account_scope = :account AND job.execution_mode = :environment
          AND j.strategy_id = ANY(:strategies) AND j.outcome = 'option_run_repair'
          AND j.created_at BETWEEN :start AND :end
    """, args):
        add("repair", row["reason_code"], row["created_at"], row["strategy_id"], row["option_run_id"])

    for row in _rows(db, """
        SELECT b.strategy_id, e.created_at, e.payload_json, opt.option_run_id
        FROM public.worker_execution_events e
        JOIN public.strategy_run_bindings b USING (strategy_run_id)
        LEFT JOIN LATERAL (
            SELECT option_run_id FROM public.strategy_plan_option_runs
            WHERE worker_run_id = b.strategy_run_id AND phase = 'entry' AND created_at <= e.created_at
            ORDER BY created_at DESC LIMIT 1
        ) opt ON true
        WHERE b.account_id = :account AND b.execution_environment = :environment
          AND b.strategy_id = ANY(:strategies) AND e.created_at BETWEEN :start AND :end
          AND e.event_type = 'OPTION_PROTECTION_METRIC_UNAVAILABLE'
    """, args):
        first_at = parse_kite_timestamp((row["payload_json"] or {}).get("first_seen_at"))
        add("network_gap", "protection_market_data_unavailable", row["created_at"],
            row["strategy_id"], row["option_run_id"], first_at=first_at)

    if environment == "live":
        for row in _rows(db, """
            SELECT b.strategy_id, r.to_option_run_id, r.reason, r.created_at, f.fill_timestamp
            FROM public.journal_fill_reassignments r
            JOIN public.strategy_run_bindings b ON b.strategy_run_id = r.to_worker_run_id
            JOIN public.order_trade_fills f ON f.account_id = r.account_id AND f.trade_id = r.trade_id
            WHERE r.account_id = :account AND b.strategy_id = ANY(:strategies)
              AND f.fill_timestamp BETWEEN :start AND :end
        """, args):
            add("repair", row["reason"], row["fill_timestamp"], row["strategy_id"], row["to_option_run_id"])
        for row in _rows(db, """
            SELECT c.created_at, c.state, c.broker_status, c.source, b.strategy_id
            FROM public.kite_write_claims c
            LEFT JOIN public.live_order_intents i
              ON i.account_id = c.account_id AND i.client_order_ref = c.client_order_ref
            JOIN public.strategy_run_bindings b ON b.strategy_run_id = i.strategy_run_id
            WHERE c.account_id = :account AND b.strategy_id = ANY(:strategies)
              AND c.created_at BETWEEN :start AND :end AND c.state IN ('unknown', 'not_sent', 'rejected')
        """, args):
            kind = "network_gap" if row["state"] == "unknown" else "refusal"
            add(kind, row["broker_status"] or row["state"], row["created_at"], row["strategy_id"])

    return sorted(grouped.values(), key=lambda incident: (incident["first_at"], incident["kind"], incident["reason"]))

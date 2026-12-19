"""Read timing and fill evidence for the authorized job's current worker run."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

from backend.broker_api.core.timestamps import parse_kite_timestamp
from backend.journaling.repositories.strategy_trades import FACTS, LIVE_FILLS, PAPER_FILLS
from backend.journaling.strategy_replay import _reference, allocate_charges

LIMIT = 20


def _rows(db, statement, args):
    return db.execute(text(statement), args).mappings().all()


def _iso(value):
    return value.isoformat() if value is not None else None


def _aware(value):
    if not isinstance(value, datetime):
        if not isinstance(value, str):
            return None
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return value if value.utcoffset() is not None else None


def _elapsed(start, end):
    return round((end - start).total_seconds() * 1000) if start and end and end >= start else None


def _observed_input(decision):
    cutoff = decision.get("decision_time")
    observed = _aware(decision.get("input_at"))
    return observed if observed is not None and cutoff is not None and observed <= cutoff else None


def _benchmark(plan, *, exchange, symbol, product, side, token):
    # Reuse the journal's frozen reference, with the stronger coordinate pin
    # available here. Do not substitute release-price or fill-price evidence.
    resolved = plan.get("resolved_plan") or {}
    candidates = resolved.get("legs") or resolved.get("targets") or []
    legs = [leg for leg in candidates if isinstance(leg, dict)
            and (leg.get("broker_exchange") or leg.get("exchange")) == exchange
            and leg.get("product") == product
            and (token is None or str(leg.get("broker_token") or leg.get("instrument_token") or "") in ("", str(token)))]
    try:
        value = _reference({"plan": {"resolved_plan": {"legs": legs}}, "symbol": symbol, "side": side})
    except (InvalidOperation, ValueError):
        return None
    return value if value is not None and value.is_finite() and value > 0 else None


def _charges(fills, environment):
    """Apply the journal's order allocation once, without inventing a zero fee."""
    if not fills:
        return None, "unknown"
    rows = [{"charges": None, "cost": None, "charges_status": None, **fill} for fill in fills]
    for row in rows:
        if row.get("charges_status") not in ("reconciled", "estimated", "broker_quoted"):
            row["charges"] = None
        if row.get("charges") is None:
            cost = row.get("cost")
            if not isinstance(cost, dict) or cost.get("charges_status") not in ("estimated", "broker_quoted", "reconciled"):
                return None, "unknown"
    try:
        allocate_charges(rows, environment)
        total = sum(row["charges"] for row in rows)
    except (InvalidOperation, TypeError, ValueError):
        return None, "unknown"
    actual = all(row.get("charges_status") == "reconciled" and row.get("charges") is not None for row in fills)
    return (float(total), "actual" if actual else "estimated") if total.is_finite() else (None, "unknown")


def _leg_view(plan, step, orders, placements, fills, *, ambiguous=False, decision_at=None, environment="live"):
    detail = step.get("spec") or {}
    exchange = detail.get("broker_exchange") or detail.get("exchange")
    symbol = detail.get("broker_symbol") or detail.get("tradingsymbol")
    product = detail.get("product")
    side = detail.get("side")
    coordinates = {(fill["exchange"], fill["symbol"], fill["product"], fill["side"], fill["instrument_token"])
                   for fill in fills}
    token = None
    if len(coordinates) == 1:
        fill_exchange, fill_symbol, fill_product, fill_side, token = next(iter(coordinates))
        if any(expected and expected != actual for expected, actual in zip(
            (exchange, symbol, product, side), (fill_exchange, fill_symbol, fill_product, fill_side)
        )):
            ambiguous = True
        else:
            exchange, symbol, product, side = fill_exchange, fill_symbol, fill_product, fill_side
    elif coordinates:
        ambiguous = True

    ack = None if ambiguous else min((order["ack"] for order in orders if order["ack"] is not None), default=None)
    placed = None if ambiguous else min((placements[order["id"]] for order in orders if order["id"] in placements), default=None)
    first = None if ambiguous else min((fill["first_fill_at"] for fill in fills), default=None)
    last = None if ambiguous else max((fill["last_fill_at"] for fill in fills), default=None)
    quantity = None if ambiguous or not fills else sum(fill["quantity"] for fill in fills)
    average = sum(fill["notional"] for fill in fills) / quantity if quantity and quantity > 0 else None
    reference = _benchmark(plan, exchange=exchange, symbol=symbol, product=product, side=side, token=token) if not ambiguous else None
    slippage = (average - reference) * (1 if side == "BUY" else -1) if (
        side in ("BUY", "SELL") and average is not None and reference is not None
    ) else None
    release = {} if ambiguous else step.get("execution_order") or {}
    requested = step.get("released_quantity")
    if requested is None:
        requested = release.get("quantity", detail.get("quantity"))
    outstanding = requested - quantity if requested is not None and quantity is not None and requested >= quantity else None
    charges, status = _charges([] if ambiguous else fills, environment)
    return {
        "requested_quantity": requested, "outstanding_quantity": outstanding,
        "bid": release.get("bid"), "ask": release.get("ask"),
        "quote_as_of": _iso(_aware(release.get("quote_as_of"))),
        "decision_to_last_fill_ms": _elapsed(decision_at, last),
        "charges_inr": charges, "charges_status": status,
        "step_no": step["step_no"], "state": step.get("state"), "exchange": exchange,
        "symbol": symbol, "product": product, "side": side,
        "target_quantity": detail.get("quantity"), "filled_quantity": quantity,
        "writer_claimed_at": _iso(step.get("writer_claimed_at")), "broker_sent_at": None,
        "broker_placed_at": _iso(placed), "ack_recorded_at": _iso(ack),
        "first_fill_at": _iso(first), "last_fill_at": _iso(last),
        "claim_to_ack_ms": _elapsed(step.get("writer_claimed_at"), ack),
        "ack_to_first_fill_ms": _elapsed(ack, first), "fill_span_ms": _elapsed(first, last),
        "decision_price": float(reference) if reference is not None else None,
        "average_fill_price": float(average) if average is not None else None,
        "slippage_per_unit": float(slippage) if slippage is not None else None,
        "fill_coverage": "ambiguous" if ambiguous else "observed" if quantity else "unknown",
        "broker_order_ids": [] if ambiguous else [row["id"] for row in orders],
    }


def _step_evidence(db, args):
    snapshots = _rows(db, """
        SELECT s.plan_id, s.step_no, s.state, s.request_id, s.broker_order_ids,
               s.detail -> 'step_spec' AS spec, s.detail -> 'execution_order' AS execution_order,
               s.detail -> 'released_quantity' AS released_quantity, c.created_at AS writer_claimed_at
        FROM public.order_request_steps s
        LEFT JOIN public.kite_write_claims c ON c.claim_id=s.detail ->> 'kite_write_claim_id'
            AND c.account_id=s.account_id
        WHERE s.plan_id=ANY(:plans) AND s.account_id=:account AND s.strategy_id=:strategy
          AND s.execution_environment=:environment
    """, args) if args["environment"] == "live" else []
    steps = {(row["plan_id"], row["step_no"]): dict(row) for row in snapshots}
    orders = defaultdict(dict)
    for key, step in steps.items():
        for order in step["broker_order_ids"]:
            orders[key][order] = None
    if steps:
        members = _rows(db, """
            SELECT s.plan_id, s.step_no, member.broker_order_id
            FROM public.order_request_steps s
            JOIN public.kite_write_claims c ON c.claim_id=s.detail ->> 'kite_write_claim_id'
                AND c.account_id=s.account_id
            JOIN public.kite_write_claim_orders member ON member.claim_id=c.claim_id AND member.account_id=c.account_id
            WHERE s.plan_id=ANY(:plans) AND s.account_id=:account AND s.strategy_id=:strategy
              AND s.execution_environment=:environment
        """, args)
        for member in members:
            orders[(member["plan_id"], member["step_no"])][member["broker_order_id"]] = None
    # A submitted event with an actual order ID records the platform's ACK.
    # A bare submitted/uncertain event never establishes broker acceptance.
    column = "broker_order_id" if args["environment"] == "live" else "paper_order_id"
    trail = _rows(db, f"""
        SELECT plan_id, step_no, {column} AS order_id,
               min(created_at) FILTER (WHERE event='submitted' AND
                   coalesce(detail ->> 'state', '') NOT IN ('uncertain', 'releasing')) AS ack
        FROM public.strategy_plan_execution_events
        WHERE plan_id=ANY(:plans) AND {column} IS NOT NULL
        GROUP BY plan_id, step_no, {column}
    """, args)
    for row in trail:
        key = (row["plan_id"], row["step_no"])
        steps.setdefault(key, {"step_no": row["step_no"]})
        orders[key][row["order_id"]] = row["ack"]
    if args["environment"] == "paper" and orders:
        sizes = {row["order_id"]: row["quantity"] for row in _rows(db, """
            SELECT order_id, quantity FROM public.paper_orders
            WHERE account_scope=:account AND order_id=ANY(:orders)
        """, {**args, "orders": [order for ids in orders.values() for order in ids]})}
        for key, ids in orders.items():
            if ids.keys() <= sizes.keys():
                steps[key]["spec"] = {"quantity": sum(sizes[order] for order in ids)}
    return steps, orders


def _order_evidence(db, args, ids):
    if not ids:
        return {}, {}
    args = {**args, "orders": list(ids), "cutoff": datetime.now(timezone.utc)}
    # Keep the journal's physical fill semantics and coordinate normalization.
    fill_source = LIVE_FILLS if args["environment"] == "live" else PAPER_FILLS
    args["source_types"] = ["live_fill", "broker_import"] if args["environment"] == "live" else ["paper_trade"]
    rows = _rows(db, f"""
        WITH ledger AS (
            SELECT * FROM ({fill_source} AND f.order_id=ANY(:orders)) AS fills
            WHERE quantity > 0 AND price > 0 AND at >= :started_after
        )
        {FACTS}
    """, args)
    fills = defaultdict(list)
    for row in rows:
        fills[row["order_id"]].append({
            **row, "first_fill_at": row["at"], "last_fill_at": row["at"],
            "notional": row["price"] * row["quantity"],
        })
    placements = defaultdict(set)
    if args["environment"] == "live":
        evidence = _rows(db, """
            SELECT DISTINCT order_id, payload_json ->> 'order_timestamp' AS placed_at
            FROM public.canonical_order_events
            WHERE account_id=:account AND order_id=ANY(:orders) AND payload_json ? 'order_timestamp'
        """, args)
        for row in evidence:
            at = parse_kite_timestamp(row["placed_at"])
            if at is not None and at >= args["started_after"]:
                placements[row["order_id"]].add(at)
    return fills, {key: next(iter(values)) for key, values in placements.items() if len(values) == 1}


def execution_diagnostics(db, job):
    result = {"job_id": job.id, "run_id": job.run_id, "environment": job.execution_mode, "truncated": False, "evaluations": []}
    if not job.run_id or job.execution_mode not in ("live", "paper"):
        return result
    args = {"job": job.id, "run": job.run_id, "owner": job.owner_id, "strategy": job.strategy_id,
            "account": job.account_scope, "environment": job.execution_mode, "limit": LIMIT + 1}
    plans = _rows(db, """
        SELECT plan_id, evaluation_id, proposal_status, created_at, resolved_plan
        FROM public.strategy_plans
        WHERE job_id=:job AND strategy_run_id=:run AND account_id=:account AND strategy_id=:strategy
        ORDER BY created_at DESC, proposal_id DESC LIMIT :limit
    """, args)
    ledger = _rows(db, """
        SELECT evaluation_id, status, decision_time, committed_at,
               coalesce(snapshot #>> '{input,received_at}', snapshot #>> '{input,occurred_at}',
                        snapshot #>> '{input,closed_at}', watermark ->> 'observed_at') AS input_at
        FROM public.hosted_session_decisions
        WHERE job_id=:job AND run_id=:run AND owner_id=:owner AND account_id=:account
          AND strategy_id=:strategy AND execution_environment=:environment
        ORDER BY decision_time DESC, evaluation_id DESC LIMIT :limit
    """, args) if db.scalar(text("SELECT to_regclass('public.hosted_session_decisions')")) else []
    joined = {row["evaluation_id"]: {"plan": {}, "decision": row} for row in ledger}
    for row in plans:
        joined.setdefault(row["evaluation_id"], {"decision": {}})["plan"] = row
    items = sorted(joined.items(), key=lambda item: (
        item[1]["decision"].get("decision_time") or item[1]["plan"]["created_at"], item[0]
    ), reverse=True)
    result["truncated"] = len(items) > LIMIT
    items = items[:LIMIT]
    args["plans"] = [item["plan"]["plan_id"] for _, item in items if item["plan"].get("plan_id")]

    requests = defaultdict(list)
    steps, orders_by_step, fills_by_order, placements = {}, {}, {}, {}
    if args["plans"]:
        args["started_after"] = min(item["plan"]["created_at"] for _, item in items if item["plan"].get("plan_id")) - timedelta(seconds=1)
        for row in _rows(db, """
            SELECT plan_id, request_id, created_at, dispatch_started_at
            FROM public.hosted_execution_requests
            WHERE plan_id=ANY(:plans) AND job_id=:job AND strategy_run_id=:run AND owner_id=:owner
              AND strategy_id=:strategy AND account_id=:account AND execution_environment=:environment
        """, args):
            requests[row["plan_id"]].append(row)
        steps, orders_by_step = _step_evidence(db, args)
        owners = defaultdict(set)
        for key, orders in orders_by_step.items():
            for order in orders:
                owners[order].add(key)
        ambiguous_orders = {order for order, keys in owners.items() if len(keys) > 1}
        fills_by_order, placements = _order_evidence(db, args, owners.keys() - ambiguous_orders)
    else:
        ambiguous_orders = set()
    for evaluation_id, item in items:
        plan, decision = item["plan"], item["decision"]
        plan_id = plan.get("plan_id")
        pending = requests[plan_id]
        request_ids = {step.get("request_id") for key, step in steps.items() if key[0] == plan_id and step.get("request_id")}
        if request_ids:
            pending = [row for row in pending if row["request_id"] in request_ids]
        request = pending[0] if len(pending) == 1 else {}
        input_at = _observed_input(decision)
        decision_at = decision.get("committed_at")
        legs = []
        for key in sorted(key for key in steps if key[0] == plan_id):
            orders = orders_by_step[key]
            legs.append(_leg_view(plan, steps[key], [{"id": order, "ack": ack} for order, ack in sorted(orders.items())],
                                  placements, [fill for order in orders for fill in fills_by_order.get(order, ())],
                                  decision_at=decision_at, environment=job.execution_mode,
                                  ambiguous=bool(orders.keys() & ambiguous_orders)))
        result["evaluations"].append({
            "evaluation_id": evaluation_id, "plan_id": plan_id, "request_id": request.get("request_id"),
            "status": decision.get("status") or plan.get("proposal_status"),
            "input_at": _iso(input_at), "decision_at": _iso(decision_at), "proposal_at": _iso(plan.get("created_at")),
            "queued_at": _iso(request.get("created_at")), "dispatch_started_at": _iso(request.get("dispatch_started_at")),
            "input_to_decision_ms": _elapsed(input_at, decision_at),
            "dispatch_queue_ms": _elapsed(request.get("created_at"), request.get("dispatch_started_at")),
            "legs": legs,
        })
    return result

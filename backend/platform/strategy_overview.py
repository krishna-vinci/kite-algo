"""Owner-facing Strategies rows shared by the list, detail header and dock."""

from collections import defaultdict
from datetime import date, datetime, timezone
import json

from sqlalchemy import bindparam, select, text

from backend.options.execution.durable_store import DurableOptionRunStore
from backend.options.protection.policy_edit import number, option_rule_views, rule_view
from backend.options.protection.staged_exit import StagedStructureExit, known_run_legs, unresolved_stage_claim
from backend.options.strategy.ready_made import READY_MADE_STRUCTURES
from backend.platform.owner_views import _last_log_lines, _latest_per_strategy, pending_practice_books
from backend.platform.reason_text import is_missed_run, reason_text
from backend.platform.strategy_pnl import StrategyPnlContext, get_strategy_pnl, mark, pnl_context
from backend.strategies.admission import margin_max_age_seconds
from backend.strategies.attribution_models import (
    OptionProtectionOwner, OrderRequestStep, StrategyPlan, StrategyPlanOptionRun,
    StrategyPositionProjection, StrategyScheduleOccurrence,
)
from backend.strategies.financing import PENDING_COMMITMENT_STATUSES
from backend.strategies.market_session import IST
from backend.strategies.models import HostedExecutionRequest, HostedStrategy, HostedStrategySchedule, StrategyJob
from backend.strategies.risk_policy import worst_case_loss_inr

_STATE_TEXT = {
    "holding": "The strategy is holding open positions.",
    "entering": "The strategy is entering the trade.",
    "exiting": "The strategy is closing its positions.",
    "waiting_approval": "This trade is waiting for your approval.",
    "running": "The strategy is running.",
    "scheduled": "The strategy is scheduled.",
    "paused": "The schedule is paused. Resume it to run again.",
    "done": "The strategy has finished.",
    "error": "The strategy needs attention.",
}
_ACTION_TEXT = {
    "APPROVAL_WAITING": _STATE_TEXT["waiting_approval"],
    "APPROVAL_STALE": "A trade request can no longer be approved. Reject it, then run the strategy again.",
    "EXIT_STUCK": "The exit has not finished. Check the remaining positions.",
    "ORDER_OUTCOME_UNKNOWN": "The broker has not confirmed the outcome of an order.",
    "POSITION_UNACCOUNTED": "The app cannot account for an open position.",
    "FAILED_WITH_OPEN_POSITION": "The run failed while the strategy still holds positions.",
}
_TERMINAL = {"exited", "settled"}


def paused_text(switched_on):
    return _STATE_TEXT["paused"] if switched_on else "The strategy is switched off. Switch it on to run again."


def approval_block(request, job, latest_job_id, now):
    """Why Approve would be refused now, as (stale, text), or None when the attempt still has authority.

    Mirrors ``ExecutionRequestService._attempt_refusal`` for display only. The server still decides on approval.
    """
    from backend.strategies.execution_requests import ATTEMPT_AUTHORITY_STATUSES, ExecutionRequestService

    if job is None:
        return True, "The app cannot confirm which run asked for this trade, so it cannot be approved. Reject it."
    if ExecutionRequestService._interval_request_expired(job, now):
        return True, "The time slot for this trade has passed, so it cannot be approved. Reject it."
    ended = True, "The run that asked for this trade has stopped or been replaced. Reject it, then run the strategy again."
    if (
        job.id != latest_job_id or job.desired_state != "started" or job.stop_requested_at is not None
        or (job.run_id or "") != (request.strategy_run_id or "")
        or (request.token_id and job.token_id != request.token_id)
        or (request.lease_epoch is not None and job.lease_epoch != request.lease_epoch)
        or (request.attempt is not None and job.attempt != request.attempt)
    ):
        return ended
    if job.status in ATTEMPT_AUTHORITY_STATUSES:
        lease = _timestamp(job.lease_until)
        return None if lease and lease > now else ended
    if job.status == "stopped" and ExecutionRequestService._clean_exit_job(job):
        return None
    if (
        job.status in {"stopped", "recovery_required"} and job.completion_state == "exited" and job.exit_code == 0
        and job.process_cleanup_state != "unresolved" and job.reconciled_at is None
    ):
        return False, "The run finished, but its clean exit is not confirmed yet. Approval opens once it is."
    return ended


def open_requests(db, owner, ids, latest_job_ids, now):
    """Requests waiting for the owner, why some cannot be approved, and books with an unknown order outcome."""
    rows = db.scalars(select(HostedExecutionRequest).where(
        HostedExecutionRequest.owner_id == owner, HostedExecutionRequest.strategy_id.in_(ids),
        HostedExecutionRequest.status.in_(("awaiting_approval", "dispatch_unresolved")),
    ).order_by(HostedExecutionRequest.created_at, HostedExecutionRequest.request_id)).all()
    unknown = {(row.strategy_id, row.execution_environment) for row in rows if row.status == "dispatch_unresolved"}
    unknown.update(db.execute(select(OrderRequestStep.strategy_id, OrderRequestStep.execution_environment).where(
        OrderRequestStep.strategy_id.in_(ids), OrderRequestStep.state == "uncertain",
    )).all())
    waiting = [row for row in rows if row.status == "awaiting_approval"]
    jobs = {(job.strategy_id, job.id): job for job in db.scalars(select(StrategyJob).where(
        StrategyJob.owner_id == owner, StrategyJob.id.in_({row.job_id for row in waiting if row.job_id}),
    ))}
    approvals, blocked = {}, defaultdict(dict)
    for row in waiting:
        sid, key = row.strategy_id, (row.strategy_id, row.execution_environment)
        block = approval_block(row, jobs.get((sid, row.job_id)), latest_job_ids.get(sid), now)
        if block:
            blocked[sid][row.request_id] = block
        # An old request nobody can approve must not hide one that still can be.
        if key not in approvals or (approvals[key].request_id in blocked[sid] and not block):
            approvals[key] = row
    return approvals, blocked, unknown


def linked_runs(db, factory, ids, *, lock=False):
    store = DurableOptionRunStore(session_factory=factory)
    grouped = defaultdict(list)
    links = db.scalars(select(StrategyPlanOptionRun).where(
        StrategyPlanOptionRun.strategy_id.in_(ids), StrategyPlanOptionRun.phase == "entry",
    ).order_by(StrategyPlanOptionRun.created_at.desc(), StrategyPlanOptionRun.option_run_id)).all()
    # Archive locks runs in stable order before deciding there is no exposure.
    if lock:
        links.sort(key=lambda row: row.option_run_id)
    for link in links:
        grouped[link.strategy_id].append((
            link, store.get_run_in_session(db, link.option_run_id, for_update=lock),
        ))
    return grouped


def _timestamp(value):
    if not value:
        return None
    try:
        value = datetime.fromisoformat(value) if isinstance(value, str) else value
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    except (AttributeError, TypeError, ValueError):
        return None


def _protection_check(run, open_ids):
    """A persisted observation belongs to one structure, never a whole setup."""
    if not run or open_ids != {run.strategy_run_id}:
        return None
    observations = run.metadata.get("protection_metric_observations") or {}
    times = [_timestamp(v.get("checked_at") or v.get("observed_at"))
             for v in observations.values() if isinstance(v, dict)]
    incident = (run.metadata.get("manual_intervention") or {}).get("incident") or {}
    return {
        "checked_at": max((stamp for stamp in times if stamp), default=None),
        "incomplete": bool(run.metadata.get("protection_metric_errors")),
        "intervention": incident.get("state"),
        "deadline": _timestamp(incident.get("deadline")) if incident.get("state") == "waiting" else None,
    }


def _contract(leg, run):
    return (leg.get("exchange"), leg.get("tradingsymbol"), leg.get("product") or run.product)


def broker_flat_coordinates(db, accounts, now):
    """Explicit flat coordinates from the account's recent broker reconciliation."""
    flat = defaultdict(set)
    if accounts and db.bind.dialect.name == "postgresql":
        query = text("""
            SELECT account_id, exchange, tradingsymbol, product, last_reconciled_at
            FROM public.account_positions
            WHERE account_id IN :accounts AND net_quantity = 0 AND last_reconciled_at IS NOT NULL
        """).bindparams(bindparam("accounts", expanding=True))
        for account, exchange, symbol, product, seen in db.execute(query, {"accounts": sorted(accounts)}):
            if 0 <= (now - seen).total_seconds() <= 300:
                flat[account].add((exchange, symbol, product))
    return flat


class BrokerView:
    """What the account's latest broker reconciliation says is open, by contract."""

    def __init__(self, fresh=False, open_coordinates=()):
        self.fresh = fresh
        self.open = set(open_coordinates)


def broker_exposure(db, accounts, now):
    """Per account: is the broker reconciliation fresh, and which contracts it shows as open."""
    views = defaultdict(BrokerView)
    if accounts and db.bind.dialect.name == "postgresql":
        query = text("""
            SELECT account_id, exchange, tradingsymbol, product, net_quantity, last_reconciled_at
            FROM public.account_positions WHERE account_id IN :accounts
        """).bindparams(bindparam("accounts", expanding=True))
        for account, exchange, symbol, product, quantity, seen in db.execute(query, {"accounts": sorted(accounts)}):
            if quantity:
                views[account].open.add((exchange, symbol, product))
            if seen is not None and 0 <= (now - seen).total_seconds() <= 300:
                views[account].fresh = True
    return views


def _flat_rule(broker, live):
    """Is a leg flat? The broker never shows it open and, for a closed run or a fresh broker view, that settles it."""
    def flat(coordinate, terminal):
        if coordinate in broker.open:
            return False
        return terminal or (live and broker.fresh)
    return flat


def covered_option_coordinates(runs, broker_flat):
    covered = set()
    for link, run in runs:
        ledger = StagedStructureExit.own_open_by_leg(run)
        for leg in known_run_legs(run):
            coordinate = _contract(leg, run)
            if ledger.get(str(leg.get("leg_id"))) != 0:
                continue
            if link.execution_environment != "live" or coordinate in broker_flat:
                covered.add(coordinate)
    return covered


def _option_holdings(runs, ticks, broker_flat, *, broker=None, residue=None):
    """Held legs. With `broker`, a leg whose run is closed (or the fresh broker shows flat) is not held;
    its ledger leftover goes to `residue` as an incident note."""
    holdings, covered = [], covered_option_coordinates(runs, broker_flat)
    for link, run in runs:
        net = StagedStructureExit.own_open_by_leg(run)
        legs = known_run_legs(run)
        is_flat = _flat_rule(broker, link.execution_environment == "live") if broker is not None else None
        for leg in legs:
            quantity = net.get(str(leg.get("leg_id")), 0)
            coordinate = _contract(leg, run)
            if is_flat is not None and is_flat(coordinate, run.status in _TERMINAL):
                covered.add(coordinate)
                if quantity and residue is not None:
                    residue.append((run.strategy_run_id, leg.get("tradingsymbol"), quantity))
                continue
            if not quantity:
                continue
            covered.add(coordinate)
            prices = [
                (number(fill.get("price") or fill.get("average_price")), abs(int(fill["quantity"])))
                for fill in run.trades if fill.get("leg_id") == leg.get("leg_id")
                and fill.get("transaction_type") == ("BUY" if quantity > 0 else "SELL")
            ]
            average = None
            if prices and all(price is not None for price, _ in prices):
                volume = sum(qty for _, qty in prices)
                if volume:
                    average = round(sum(price * qty for price, qty in prices) / volume, 4)
            item = _holding(*coordinate, quantity, average, mark(ticks, leg.get("instrument_token")), link.option_run_id)
            meta = leg.get("metadata") or {}
            item.update(
                underlying=(run.protection or {}).get("underlying"),
                strike=number(leg.get("strike") or meta.get("strike")),
                option_type=leg.get("option_type") or meta.get("option_type"),
                expiry=leg.get("expiry_key") or meta.get("expiry_key"),
                lot_size=leg.get("lot_size"),
            )
            holdings.append(item)
    return holdings, covered


def _holding(exchange, symbol, product, quantity, average, price, run_id=None):
    return {
        "exchange": exchange, "symbol": symbol, "product": product, "quantity": quantity,
        "average_price": average, "live_price": price, "run_id": run_id,
        "pnl": round(quantity * (price - average), 2) if price is not None and average is not None else None,
    }


def _template(params, run, plan):
    protection = (run.protection or {}) if run else {}
    payload = (plan.payload or {}) if plan else {}
    shape = params.get("structure") or protection.get("structure_id") or payload.get("structure_id")
    if shape not in READY_MADE_STRUCTURES:
        return None, None
    underlying = params.get("underlying") or protection.get("underlying") or payload.get("underlying")
    return shape, f"{str(underlying).lower()}_{shape}" if underlying else shape


def _short_holdings(holdings, run, shape):
    if not holdings:
        return ""
    if shape and run and all(item["run_id"] == run.strategy_run_id for item in holdings):
        lots = []
        strikes = []
        for leg in run.legs:
            meta = leg.get("metadata") or {}
            strike = number(leg.get("strike") or meta.get("strike"))
            if strike:
                strikes.append(strike)
            size = int(leg.get("lot_size") or 0)
            held = next((item["quantity"] for item in holdings if item["symbol"] == leg.get("tradingsymbol")), 0)
            if size and held:
                lots.append(abs(held) // size)
        name = shape.replace("_", " ").capitalize()
        if len(strikes) > 1 and min(strikes) != max(strikes):
            name += f" {min(strikes):g}–{max(strikes):g}"
        if lots and min(lots) == max(lots) and len(lots) == len(run.legs):
            return f"{name}, {lots[0]} {'lot' if lots[0] == 1 else 'lots'}"
        return f"{name}, {len(holdings)} open legs"
    preview = ", ".join(f"{abs(row['quantity'])} {row['symbol']}" for row in holdings[:2])
    return preview if len(holdings) <= 2 else f"{preview} + {len(holdings) - 2} more"


def _code_rule_views(runtime, holdings):
    config = runtime.get("backend_protection") or {}
    state = runtime.get("backend_protection_state") or {}
    rules = []
    for position in config.get("positions") or []:
        symbol = position.get("tradingsymbol") or position.get("symbol")
        held = next((row for row in holdings if row["symbol"] == symbol and row["product"] == position["product"]), None)
        price, cost = (held or {}).get("live_price"), number(position.get("entry_price"))
        pct = None
        if price is not None and cost and held:
            pct = 100 * (price - cost) / cost * (1 if held["quantity"] > 0 else -1)
        token = position.get("instrument_token")
        key = f"token:{token}:{position['product']}" if token else f"symbol:{symbol}:{position['product']}"
        pstate = (state.get("position_states") or {}).get(key) or {}
        best = number(pstate.get("best_pnl_pct"))
        for field, label, op, multiplier in (
            ("stoploss_pct", "Stop loss", "lte", -1), ("target_pct", "Profit target", "gte", 1),
            ("trailing_stoploss_pct", "Trailing stop", "lte", -1),
        ):
            level = number(position.get(field))
            if level is None or (field == "trailing_stoploss_pct" and best is None):
                continue
            threshold = level * multiplier if field != "trailing_stoploss_pct" else best - level
            rules.append(rule_view(
                dict(key=field, label=f"{symbol} {label.lower()}", metric="pnl_pct", threshold=threshold, operator=op),
                {"pnl_pct": pct},
            ))
    basket = config.get("basket") or {}
    for field, label, op, multiplier in (
        ("stoploss_pct", "Basket stop loss", "lte", -1), ("target_pct", "Basket target", "gte", 1),
    ):
        level = number(basket.get(field))
        if level is not None:
            rules.append(rule_view(
                dict(key=field, label=label, metric="pnl_pct", threshold=level * multiplier, operator=op),
                {"pnl_pct": state.get("current_basket_pnl_pct")},
            ))
    return rules


def _nearest(views):
    # Compare fractional distance to each level across unlike units.
    def rank(view):
        level = number(view["level"])
        if level is None:
            level = int(view["level"][:2]) * 60 + int(view["level"][3:])
        distance = view["distance"]
        return (distance > 0, view["armed"] is False, distance / max(abs(level), 1))
    # An overdue clock rule is stale ("578 min past the exit"), never the nearest exit.
    return min((view for view in views if view and view["distance"] is not None
                and not (view.get("unit") == "time" and view["distance"] < 0)),
               key=rank, default=None)


def _next_text(params, run, schedule, next_run, one_off):
    if one_off:
        expiry = ((run.protection or {}).get("expiry") if run else None) or params.get("expiry")
        try:
            parsed = date.fromisoformat(str(expiry))
        except ValueError:
            return None
        return f"Managed until {parsed.day} {parsed:%b} expiry. Closes by its rules."
    if schedule is not None and schedule.enabled and schedule.manual_paused_at is None:
        following = next_run(schedule)
        if following is not None:
            local = following.astimezone(IST)
            return f"Next run {local.day} {local:%b} at {local:%H:%M} IST."
    return None


def _close_text(runtime, run, pnl):
    triggered = str((runtime.get("backend_protection_state") or {}).get("triggered_rule") or "")
    if run is not None:
        triggered = str(run.metadata.get("paper_protection_exit") or triggered)
    label = "Closed"
    for words, name in (
        (("max_loss",), "Max loss"), (("trailing",), "Trailing stop"),
        (("time_exit",), "Time exit"), (("index_lower", "index_upper"), "Range break"),
        (("target",), "Target"), (("stop",), "Stop loss"), (("owner",), "Owner exit"),
    ):
        if any(word in triggered for word in words):
            label = name
            break
    if pnl["total"]:
        value = pnl["total"]
        label += f" {'−' if value < 0 else '+'}₹{abs(value):,.2f}".rstrip("0").rstrip(".")
    return label


def _action_code(*, unknown, stuck, unaccounted, failed_open, pending, stale):
    """The most dangerous fact wins. A waiting approval never hides one."""
    return next((code for code, applies in (
        ("ORDER_OUTCOME_UNKNOWN", unknown), ("EXIT_STUCK", stuck), ("POSITION_UNACCOUNTED", unaccounted),
        ("FAILED_WITH_OPEN_POSITION", failed_open), ("APPROVAL_STALE", pending and stale), ("APPROVAL_WAITING", pending),
    ) if applies), None)


def _status(strategy, schedule, option_status, holdings, job_active, action, failed, one_off, finished):
    if strategy.archived_at is not None:
        return "archived", "done"
    if option_status in {"exiting", "partial_exit", "exit_previewed"}:
        return "active", "exiting"
    if option_status in {"entering", "partial_entry", "adjusting"}:
        return "active", "entering"
    # An old request is a note on a strategy that still holds or runs, not its state.
    if action not in {None, "APPROVAL_WAITING"} and not (action == "APPROVAL_STALE" and (holdings or job_active)):
        return "active", "error"
    if holdings:
        return "active", "holding"
    if action == "APPROVAL_WAITING":
        return "active", "waiting_approval"
    if job_active:
        return "active", "running"
    if one_off and (finished or failed):
        return "done", "done"
    if strategy.status != "active" or (
        schedule is not None and (not schedule.enabled or schedule.manual_paused_at is not None)
    ):
        return "paused", "paused"
    if schedule is not None:
        return "scheduled", "scheduled"
    return "done", "done"


def _runtimes(db, ids):
    if not ids:
        return {}
    query = text(
        "SELECT strategy_run_id, runtime_state_json FROM public.algo_worker_runs WHERE strategy_run_id IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    return {
        row_id: json.loads(state) if isinstance(state, str) else state or {}
        for row_id, state in db.execute(query, {"ids": sorted(ids)})
    }


def _setup_risk(holdings, holds, now):
    """Pending amounts and gross units in this setup's default book only."""
    groups = defaultdict(lambda: [0, 0])
    covered = 0
    for row in holdings:
        underlying = row.get("underlying")
        unit = {"CE": "call units", "PE": "put units"}.get(row.get("option_type")) if row["run_id"] else "shares"
        if not isinstance(underlying, str) or not underlying.strip() or not unit:
            continue
        covered += 1
        qty = row["quantity"]
        totals = groups[underlying, row["exchange"], row["product"], unit]
        totals[0 if qty > 0 else 1] += abs(qty)

    latest = max(
        (hold for hold in holds if hold.hold_margin_as_of is not None),
        key=lambda hold: hold.hold_margin_as_of, default=None,
    )
    observed = _timestamp(latest.hold_margin_as_of) if latest else None
    available = None
    if (observed and latest.execution_environment == "live"
            and 0 <= (now - observed).total_seconds() <= margin_max_age_seconds()):
        evidence = latest.hold_margin_evidence
        usable = evidence.get("usable") if isinstance(evidence, dict) else None
        available = number(usable) if not isinstance(usable, bool) else None
    return {
        "pending_inr": sum(hold.hold_notional_inr for hold in holds),
        "available_margin_inr": available, "margin_as_of": observed if available is not None else None,
        "covered": covered, "total": len(holdings),
        "concentration": [
            {"underlying": name, "exchange": exchange, "product": product, "unit": unit,
             "long_qty": long_qty, "short_qty": short_qty}
            for (name, exchange, product, unit), (long_qty, short_qty) in sorted(groups.items())
        ],
    }


def overview(session_factory, owner, *, next_run, ticks, now):
    with session_factory() as db:
        strategies = db.scalars(select(HostedStrategy).where(
            HostedStrategy.owner_id == owner,
        ).order_by(HostedStrategy.created_at.desc(), HostedStrategy.id)).all()
        ids = [row.id for row in strategies]
        if not ids:
            return {"strategies": []}
        schedules = {row.strategy_id: row for row in db.scalars(select(HostedStrategySchedule).where(
            HostedStrategySchedule.strategy_id.in_(ids),
        ))}
        latest_job = _latest_per_strategy(db, StrategyJob, StrategyJob.created_at, ids)
        latest_request = _latest_per_strategy(db, HostedExecutionRequest, HostedExecutionRequest.created_at, ids)
        occurrences = _latest_per_strategy(db, StrategyScheduleOccurrence, StrategyScheduleOccurrence.due_at, ids)
        logs = _last_log_lines(db, (job.id for job in latest_job.values()))
        requests_by_strategy, blocked, unknown = open_requests(
            db, owner, ids, {sid: job.id for sid, job in latest_job.items()}, now,
        )
        active = set(db.scalars(select(StrategyJob.strategy_id).where(
            StrategyJob.strategy_id.in_(ids), StrategyJob.status.in_(("queued", "starting", "running", "fencing")),
        )))
        holds = defaultdict(list)
        request = HostedExecutionRequest
        for hold in db.execute(select(
            request.strategy_id, request.account_id, request.execution_environment, request.hold_notional_inr,
            request.hold_margin_as_of, request.hold_margin_evidence,
        ).where(request.owner_id == owner, request.strategy_id.in_(ids),
                request.hold_status.in_(PENDING_COMMITMENT_STATUSES))):
            holds[hold.strategy_id, hold.account_id, hold.execution_environment].append(hold)
        pending = pending_practice_books(db, ids)
        books = defaultdict(list)
        for row in db.scalars(select(StrategyPositionProjection).where(
            StrategyPositionProjection.strategy_id.in_(ids), StrategyPositionProjection.net_quantity != 0,
        )):
            books[(row.strategy_id, row.execution_environment)].append(row)
        runs = linked_runs(db, session_factory, ids)
        accounts = {row.default_account_scope for row in strategies}
        broker = broker_exposure(db, accounts, now) if runs else {}
        owner_rows = {row.option_run_id: row for row in db.scalars(select(OptionProtectionOwner).where(
            OptionProtectionOwner.strategy_id.in_(ids),
        ))}
        runtime_ids = {row.run_id for row in latest_job.values() if row.run_id}
        runtime_ids.update(row.owner_run_id for row in owner_rows.values() if row.owner_run_id)
        runtime_ids.update(
            record["worker_run_id"] for options in runs.values() for _, run in options
            for record in run.orders if record.get("worker_run_id")
        )
        runtimes = _runtimes(db, runtime_ids)
        plans = {row.plan_id: row for row in db.scalars(select(StrategyPlan).where(StrategyPlan.plan_id.in_({
            row.plan_id for row in [*latest_request.values(), *requests_by_strategy.values()]
        })))}
        broker_flat = broker_flat_coordinates(db, {row.default_account_scope for row in strategies}, now) if runs else {}


    context = StrategyPnlContext(session_factory, ticks, now)
    if len(strategies) > 1:
        context.preload(owner, {row.default_execution_mode for row in strategies} & {"paper", "live"})
    token = pnl_context.set(context)
    try:
        return {"strategies": [
            _view(strategy, schedules, latest_job, latest_request, occurrences, logs, requests_by_strategy, blocked, unknown,
                  active, books, runs, owner_rows, runtimes, plans, broker_flat, broker, next_run, ticks, now, holds, pending)
            for strategy in strategies
        ]}
    finally:
        pnl_context.reset(token)


def _view(strategy, schedules, jobs, requests, occurrences, logs, approvals, blocked, unknown, active, books,
          runs, owner_rows, runtimes, plans, broker_flat, broker, next_run, ticks, now, holds, pending):
    sid, mode = strategy.id, strategy.default_execution_mode
    key = sid, mode
    schedule, job, request, occurrence = schedules.get(sid), jobs.get(sid), requests.get(sid), occurrences.get(sid)
    updating = mode == "paper" and (sid, strategy.default_account_scope) in pending
    pnl = (dict(today=None, total=None, realized=None, unrealized=None, as_of=now)
           if updating else get_strategy_pnl(sid, mode))
    averages = pnl_context.get().averages.get(key, {})
    selected = [(link, run) for link, run in runs.get(sid, []) if link.execution_environment == mode]
    residue = []
    holdings, covered = _option_holdings(
        selected, ticks, broker_flat.get(strategy.default_account_scope, set()),
        broker=broker.get(strategy.default_account_scope, BrokerView()) if selected else None, residue=residue,
    )
    book = [row for row in books[key] if (row.exchange, row.tradingsymbol, row.product) not in covered]
    for row in book:
        item = _holding(
            row.exchange, row.tradingsymbol, row.product, int(row.net_quantity),
            averages.get((row.instrument_token, row.product)), mark(ticks, row.instrument_token),
        )
        if row.identity_kind == "canonical" and row.exchange in {"NSE", "BSE"}:
            item["underlying"] = row.tradingsymbol
        holdings.append(item)
    open_ids = {row["run_id"] for row in holdings}
    run = next((run for link, run in selected if link.option_run_id in open_ids or run.status in {
        "entering", "adjusting", "partial_entry", "exiting", "partial_exit",
    }), selected[0][1] if selected else None)
    pending_row = approvals.get(key)
    plan_request = pending_row or request
    plan = plans.get(plan_request.plan_id) if plan_request else None
    params = {**(job.params_snapshot or {} if job else {}), **(schedule.params_snapshot or {} if schedule else {})}
    shape, template_key = _template(params, run, plan)
    one_off = bool(shape and params.get("legs"))
    approval = None
    if pending_row:
        resolved = (plan.resolved_plan or {}) if plan else {}
        legs = resolved.get("legs") or []
        maximum_loss = worst_case_loss_inr(legs) if shape and legs else None
        description = [
            f"{str(leg.get('side') or '').capitalize()} {leg['quantity']} {float(leg['strike']):g} {leg['option_type']}"
            for leg in legs if leg.get("strike") and leg.get("side") and leg.get("option_type") and leg.get("quantity")
        ]
        approval = {
            "request_id": pending_row.request_id,
            "summary": ", ".join(description) or strategy.name,
            "max_loss_inr": round(maximum_loss, 2) if maximum_loss is not None else None,
        }
    stage = unresolved_stage_claim(run.orders) if run and run.status not in _TERMINAL else None
    owner_row = owner_rows.get(run.strategy_run_id) if run else None
    stage_worker = next((
        record["worker_run_id"] for record in reversed(run.orders) if record.get("worker_run_id")
    ), None) if run else None
    runtime_id = (owner_row.owner_run_id if owner_row else None) or stage_worker or (job.run_id if job else None)
    runtime = runtimes.get(runtime_id, {})
    raw = (request.refusal_code if request else None) or (job.last_error if job else None)
    last_line = logs.get(job.id) if job else None
    if one_off:
        # A one-off builder trade has no schedule, so a "missed run" note is noise.
        raw = None if is_missed_run(raw) else raw
        last_line = None if is_missed_run(last_line) else last_line
        if occurrence and is_missed_run(occurrence.skip_reason):
            occurrence = None
    working_exit = runtime.get("backend_protection_state") or {}
    working_reason = working_exit.get("exit_submission_status")
    if not raw and working_reason in {"stage_fills_pending", "stage_send_unknown", "staged_exit_failed"}:
        raw = working_reason
    failed = bool(
        job and job.status in {"failed", "hung", "recovery_required"}
        or request and request.status == "refused"
        or run and run.status in {"cleanup_required", "partial_entry"}
    )
    exiting = bool(run and run.status not in _TERMINAL and holdings and (
        run.status in {"exit_previewed", "exiting", "partial_exit"}
        or owner_row and owner_row.state == "active" and owner_row.action_state != "none"
        or working_exit.get("exit_claim_id") or working_exit.get("triggered_rule")
    ))
    since = _timestamp((stage or {}).get("recorded_at") or working_exit.get("exit_claimed_at"))
    if since is None and owner_row:
        since = _timestamp(owner_row.updated_at)
    status = run.status if run else None
    if exiting:
        status = "exiting"
    elif run and not holdings and status in {"exiting", "partial_exit", "exit_previewed"}:
        status = "exited"  # flat at the broker and in the ledger: the exit is over, whatever the stored status says
    run_flat = bool(run and not holdings and (
        status in _TERMINAL or run.trades and status not in {"entering", "adjusting", "exiting"}
    ))
    finished = run_flat
    block = blocked.get(sid, {}).get(pending_row.request_id) if pending_row else None
    code = _action_code(
        unknown=(key in unknown or stage and stage.get("state") == "unknown") and not run_flat,
        stuck=exiting and holdings and since and (now - since).total_seconds() >= 30,
        unaccounted=any(row.unresolved_reason or row.identity_kind == "raw" for row in book) or (
            holdings and run and run.status in _TERMINAL
        ),
        failed_open=holdings and failed, pending=pending_row is not None, stale=block is not None and block[0],
    )
    action_text = block[1] if block and code in {"APPROVAL_STALE", "APPROVAL_WAITING"} else _ACTION_TEXT.get(code)

    tab, state = _status(strategy, schedule, status, holdings, sid in active, code, failed, one_off, finished)
    if updating and not code and not run and strategy.archived_at is None:
        tab, state = "active", "running"
    if strategy.archived_at is not None:
        code = None
    if raw:
        last_event = reason_text(raw)
    elif finished:
        last_event = "The option trade is closed."
    elif run and status == "entered":
        last_event = reason_text("is entered. All legs are filled")
    elif occurrence and occurrence.status == "skipped":
        last_event = reason_text(occurrence.skip_reason, fallback="The scheduled run was skipped.")
    elif last_line:
        last_event = reason_text(last_line, fallback="The strategy evaluated its rules.")
    else:
        last_event = None
    incident = None
    if residue and not holdings:
        incident = {
            "code": "LEDGER_RESIDUE",
            "text": "The run's ledger shows " + ", ".join(f"{qty:+d} {sym}" for _, sym, qty in residue[:4])
            + " but the broker shows no position. Check the journal.",
        }
    triggers = []
    if holdings:
        triggers = [view for link, option in selected if link.option_run_id in open_ids
                    for view in option_rule_views(option, now)]
        triggers.extend(_code_rule_views(runtime, holdings))
    schedule_enabled = bool(schedule.enabled and schedule.manual_paused_at is None) if schedule is not None else None
    return {
        "strategy_id": sid, "name": strategy.name, "type": "options_trade" if shape else "code",
        "template_key": template_key, "mode": mode, "tab": tab, "state": state,
        "state_text": "Updating Practice holdings from fills." if updating and not code else "The strategy is archived." if tab == "archived" else (
            "The strategy is holding open positions and its schedule is paused."
            if state == "holding" and schedule_enabled is False
            else paused_text(strategy.status == "active") if state == "paused" else _STATE_TEXT[state]
        ),
        "needs_action": {"code": code, "text": action_text} if code else None,
        "authorization_mode": strategy.authorization_mode,
        "blocked_approvals": {request_id: text for request_id, (_, text) in blocked.get(sid, {}).items()},
        "incident": incident,
        "risk": _setup_risk(holdings, holds[sid, strategy.default_account_scope, mode], now),
        "holds_text": "Updating holdings" if updating else _short_holdings(holdings, run, shape), "holdings": holdings, "pnl": pnl,
        "nearest_exit": _nearest(triggers),
        "protection_check": _protection_check(run, open_ids),
        "next_run_text": _next_text(params, run, schedule, next_run, one_off),
        "outcome_text": (
            _close_text(runtime, run, pnl) if finished else (
                reason_text(raw, fallback="The run ended without an open position.") if raw else "Finished."
            )
        ) if tab in {"done", "archived"} else None,
        "last_event_text": last_event, "raw_error": raw, "pending_approval": approval,
        "schedule_enabled": schedule_enabled,
        "archived_at": _timestamp(strategy.archived_at), "option_run_id": run.strategy_run_id if run else None,
        "has_active_job": sid in active,
        "option_spot": number((run.metadata.get("protection_metrics") or {}).get("index_ltp")) if run else None,
    }

"""Fold journal facts into structures and strategy-wide position episodes."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from backend.broker_api.core.timestamps import IST, parse_kite_timestamp
from backend.execution_accounting.contracts import ExecutionCostContract
from backend.strategies.risk_policy import classify_structure_family


ZERO = Decimal(0)
MARK_MAX_AGE = timedelta(minutes=2)


def money(value):
    return Decimal(str(value)) if value is not None else ZERO


def local_day(at):
    return at.astimezone(IST).date()


def allocate_charges(fills, environment):
    by_order = defaultdict(list)
    for fill in fills:
        by_order[fill["order_id"]].append(fill)
    for order_fills in by_order.values():
        quantity = sum(fill["quantity"] for fill in order_fills)
        order_cost = next((fill["cost"] for fill in order_fills if fill["cost"]), None)
        estimate = ExecutionCostContract.model_validate(order_cost).total_charges if order_cost else ZERO
        duplicate_order_cost = len({fill["charges"] for fill in order_fills}) == 1
        for fill in order_fills:
            fact_cost = money(fill["charges"])
            if environment == "live" and estimate and fill["charges_status"] != "reconciled":
                # The live intent cost contract covers the order, including partial fills.
                fill["charges"] = estimate * fill["quantity"] / quantity
            elif environment == "live" and not estimate and fill["charges_status"] != "reconciled" and duplicate_order_cost:
                fill["charges"] = fact_cost * fill["quantity"] / quantity
            elif (
                environment == "paper" and fill["charges"] is None
                and ((fill["cost"] or {}).get("raw") or {}).get("scope") == "fill"
            ):
                # A partial option fill has its own turnover and may have zero brokerage.
                fill["charges"] = ExecutionCostContract.model_validate(fill["cost"]).total_charges
            else:
                fill["charges"] = fact_cost if fill["charges"] is not None else estimate


def _reference(fill):
    plan = fill.get("plan")
    if not plan:
        return None
    resolved = plan["resolved_plan"] or {}
    legs = resolved.get("legs") or resolved.get("targets") or []
    matches = [
        leg for leg in legs if isinstance(leg, dict)
        and (leg.get("broker_symbol") or leg.get("tradingsymbol")) == fill["symbol"]
        and str(leg.get("side") or fill["side"]).upper() == fill["side"]
        and leg.get("reference_price") is not None
    ]
    if len(matches) == 1:
        return money(matches[0]["reference_price"])
    return None


@dataclass
class Position:
    quantity: int = 0
    average: Decimal = ZERO


@dataclass
class Episode:
    strategy_id: str
    option_run_id: str | None
    key: str
    opened_at: datetime
    closed_at: datetime | None = None
    fills: list[dict] = field(default_factory=list)
    positions: dict[tuple[int, str], Position] = field(default_factory=dict)
    realized: dict = field(default_factory=lambda: defaultdict(Decimal))
    last_changed_at: datetime | None = None
    missing_intraday_close: bool = False

    def book(self, fill, quantity, offset=0):
        signed = quantity if fill["side"] == "BUY" else -quantity
        coordinate = (fill["instrument_token"], fill["product"])
        pos = self.positions.setdefault(coordinate, Position())
        price = money(fill["price"])
        if pos.quantity * signed < 0:
            pnl = (price - pos.average) * min(abs(pos.quantity), quantity)
            self.realized[local_day(fill["at"])] += pnl if pos.quantity > 0 else -pnl
            if quantity >= abs(pos.quantity):
                pos.average = price if quantity > abs(pos.quantity) else ZERO
        else:
            total_cost = abs(pos.quantity) * pos.average + quantity * price
            pos.average = total_cost / abs(pos.quantity + signed)
        pos.quantity += signed
        self.last_changed_at = fill["at"]
        self.fills.append({
            **fill, "quantity": quantity, "offset": offset, "price": price,
            "charges": money(fill["charges"]) * quantity / fill["quantity"],
            "reference_price": None if fill["correction"] else _reference(fill),
        })
        self.closed_at = fill["at"] if not self.open_positions else None

    @property
    def open_positions(self):
        return {key: pos for key, pos in self.positions.items() if pos.quantity}

    def adjust(self, at, token, product, delta, *, conversion=False, average=ZERO):
        position = self.positions.setdefault((token, product), Position())
        if not conversion and position.quantity <= 0:
            return
        quantity = position.quantity + delta
        if conversion and delta > 0:
            position.average = (position.quantity * position.average + delta * average) / quantity
        elif not conversion and quantity > 0:
            position.average = position.quantity * position.average / quantity
        if not quantity:
            position.average = ZERO
        position.quantity = quantity
        self.last_changed_at = at
        if not self.open_positions:
            self.closed_at = at


def _new_episode(fill, option_run_id=None, offset=0):
    key = (
        f"option:{option_run_id}" if option_run_id else
        f"code:{fill['strategy_id']}:{fill['source_key']}:{offset}"
    )
    return Episode(fill["strategy_id"], option_run_id, key, fill["at"])


def fold_episodes(fills, adjustments, cutoff):
    options = {}
    books = defaultdict(list)
    for fill in fills:
        run_id = fill["option_run_id"]
        if run_id:
            if run_id not in options:
                options[run_id] = _new_episode(fill, run_id)
            options[run_id].book(fill, fill["quantity"])
        else:
            books[fill["strategy_id"]].append(fill)
    episodes = list(options.values())
    for strategy, strategy_fills in books.items():
        conversions, actions = adjustments.get(strategy, ((), ()))
        changes = sorted([
            (event.effective_at, 0 if event.signed_quantity > 0 else 1,
             event.instrument_token, event.product, event.signed_quantity, True, money(event.price))
            for event in conversions
        ] + [
            (parse_kite_timestamp(event["detail"]["effective_at"]), 2,
             event["detail"]["instrument_token"], "CNC", event["detail"]["quantity_delta"], False, ZERO)
            for event in actions
        ])
        pending = iter(change for change in changes if change[0] <= cutoff)
        change = next(pending, None)
        active = None
        for fill in strategy_fills:
            while change and change[0] <= fill["at"]:
                _apply_change(active, change)
                change = next(pending, None)
            if active and active.closed_at is None and local_day(active.last_changed_at) < local_day(fill["at"]):
                stale = [(key, pos) for key, pos in active.open_positions.items() if key[1] == "MIS"]
                for _, pos in stale:
                    pos.quantity = 0
                if stale:
                    active.missing_intraday_close = True
                    if not active.open_positions:
                        active.closed_at = active.last_changed_at
            if active is None or active.closed_at:
                active = _new_episode(fill)
                episodes.append(active)
            coordinate = (fill["instrument_token"], fill["product"])
            previous = active.positions.get(coordinate, Position()).quantity
            direction = 1 if fill["side"] == "BUY" else -1
            quantity = fill["quantity"]
            if previous * direction < 0 and quantity > abs(previous):
                closing = abs(previous)
                active.book(fill, closing)
                if active.closed_at:
                    active = _new_episode(fill, offset=closing)
                    episodes.append(active)
                active.book(fill, quantity - closing, offset=closing)
            else:
                active.book(fill, quantity)
        while change:
            _apply_change(active, change)
            change = next(pending, None)
    return episodes


def _apply_change(episode, change):
    if episode and episode.closed_at is None:
        at, _, token, product, delta, conversion, average = change
        episode.adjust(at, token, product, delta, conversion=conversion, average=average)


def _exit_reason(rule):
    label = str(rule or "").lower()
    if "trail" in label:
        return "trailing"
    if "cap" in label or "max_loss" in label:
        return "cap"
    if "target" in label or "take_profit" in label:
        return "target"
    if label == "expiry":
        return "expiry"
    if "time" in label or "expiry" in label or "squareoff" in label:
        return "time"
    if "range" in label or "breach" in label or "boundary" in label:
        return "range"
    if "stop" in label:
        return "stop"
    if "owner" in label or "manual" in label:
        return "owner"
    if "repair" in label:
        return "repair"
    return label or "unknown"


def exit_evidence(trigger, run, last_fill):
    state = (trigger or {}).get("state") or {}
    metadata = (run or {}).get("metadata") or {}
    details = state.get("details") or {}
    rule = details.get("option_rule") or {}
    key = rule.get("key") or state.get("triggered_rule")
    # Staged exits also store a flat-position confirmation string here.
    evidence = metadata.get("protection_exit_evidence")
    evidence_reason = evidence.get("reason") if isinstance(evidence, dict) else None
    reason = _exit_reason(key or metadata.get("exit_reason") or evidence_reason)
    metric = rule.get("metric")
    level = rule.get("threshold")
    if rule and reason == "trailing":
        from backend.options.protection.evaluator import trailing_state_key

        trails = (trigger or {}).get("trailing_stops") or metadata.get("trailing_stops") or {}
        level = (trails.get(trailing_state_key(rule)) or {}).get("stop_level")
    value = (details.get("option_metrics") or {}).get(metric)
    unit = (
        "percent" if metric and metric.endswith("_pct") else
        {"index_ltp": "points", "strategy_mtm": "INR", "nse_minutes": "minutes"}.get(metric)
    )
    if not rule:
        level, value, unit = _code_exit_evidence(key, details, (trigger or {}).get("configuration"))
    stage = next((
        order for order in reversed((run or {}).get("orders") or [])
        if last_fill["order_id"] in {str(row.get("order_id")) for row in _stage_legs(order)}
    ), {})
    if reason == "unknown":
        reason = _exit_reason(stage.get("reason") or stage.get("triggered_rule"))
    return {
        "reason": reason, "rule": key, "level": level, "value": value,
        "unit": unit,
        "triggered_at": (trigger or {}).get("triggered_at"),
    }


def _stage_legs(order):
    for leg in order.get("legs") or ():
        yield from leg.get("physical_orders") or [leg]


def _code_exit_evidence(key, details, configuration):
    if not key or not configuration:
        return None, details.get("pnl_pct", details.get("basket_pnl_pct")), None
    from backend.api.services.protection import ProtectedPosition

    if key.startswith("position_"):
        positions = [ProtectedPosition.model_validate(item) for item in configuration.get("positions") or []]
        protected = next((position for position in positions if position.primary_key == details.get("position_key")), None)
        policy = protected.model_dump() if protected else {}
    else:
        policy = configuration.get("basket") or {}
    value = details.get("pnl_pct", details.get("basket_pnl_pct"))
    if key.endswith("_target"):
        return policy.get("target_pct"), value, "percent"
    if key.endswith("_stoploss") and "trailing" not in key:
        level = policy.get("stoploss_pct")
        return -abs(level) if level is not None else None, value, "percent"
    if "trailing" in key:
        drop = policy.get("trailing_stoploss_pct", policy.get("trailing_drawdown_pct"))
        peak = details.get("best_pnl_pct", details.get("best_basket_pnl_pct"))
        return peak - drop if peak is not None and drop is not None else None, value, "percent"
    if key == "worker_stale":
        return (configuration.get("operations") or {}).get("worker_stale_sec"), details.get("heartbeat_age_sec"), "seconds"
    return None, value, None


def _entry(fill, run, plans):
    plan = plans.get(str(run["plan_id"])) if run else fill.get("plan")
    plan = plan or {}
    payload = plan.get("payload") or {}
    approval_id = plan.get("approval_id")
    decision_at = plan.get("decision_at")
    return {
        "reason": plan.get("decision_kind") or payload.get("reason"),
        "parameters": plan.get("params_snapshot") or payload.get("parameters") or payload.get("params") or payload,
        "approval": {
            "id": str(approval_id) if approval_id else None, "actor": plan.get("decision_actor"),
            "kind": plan.get("approval_actor_kind"), "at": decision_at,
        } if approval_id or decision_at else None,
    }


def template_for(run, plans):
    if not run:
        return None, None
    plan = plans.get(str(run["plan_id"])) or {}
    resolved = plan.get("resolved_plan") or {}
    underlying = resolved.get("underlying") or (run["protection"] or {}).get("underlying")
    legs = resolved.get("legs") or []
    if not underlying or not legs:
        return None, underlying
    family = resolved.get("builder_family") or (plan.get("payload") or {}).get("family")
    if not family:
        family = classify_structure_family(legs)
    if family == "vertical_spread":
        buy = next((leg for leg in legs if leg.get("side") == "BUY"), {})
        sell = next((leg for leg in legs if leg.get("side") == "SELL"), {})
        if buy.get("strike") is not None and sell.get("strike") is not None:
            option_type = str(buy.get("option_type") or "").upper()
            direction = "bull" if buy["strike"] < sell["strike"] else "bear"
            if option_type in ("CE", "CALL", "PE", "PUT"):
                family = f"{direction}_{'call' if option_type in ('CE', 'CALL') else 'put'}_spread"
    return f"{str(underlying).upper()}:{family}" if family not in {"other", "custom"} else None, underlying


def _status(episode, run, positions, capacity, cutoff, *, historical=False):
    if episode.closed_at:
        if episode.missing_intraday_close:
            return "cancelled", "stale_intraday", episode.closed_at
        return "closed", "fills_flat", episode.closed_at
    last_fill = episode.last_changed_at
    open_positions = episode.open_positions
    proofs = [positions.get(key) for key in open_positions]
    comparable = all(row and row["at"] and last_fill <= row["at"] <= cutoff for row in proofs)
    if all(
        row and row["quantity"] * pos.quantity > 0 and
        abs(row["quantity"]) >= capacity[(key, pos.quantity > 0)]
        for row, (key, pos) in zip(proofs, open_positions.items())
    ) and comparable:
        return "open", "reconciled_position", None
    if comparable and all(row["quantity"] == 0 for row in proofs):
        return "cancelled", "broker_flat_missing_exit_fill", max(row["at"] for row in proofs)
    if all(product == "MIS" for _, product in open_positions) and local_day(last_fill) < local_day(cutoff):
        return "cancelled", "stale_intraday", last_fill
    if historical:
        return "unreconciled", "historical_position_unverified", None
    if run and run["status"] in {"exited", "settled", "cancelled", "rejected"} and run["updated_at"] <= cutoff:
        return "cancelled", "terminal_run_missing_exit_fill", max(last_fill, run["updated_at"])
    if all(fill["legacy_status"] == "cancelled" for fill in episode.fills):
        return "cancelled", "legacy_episode_cancelled", last_fill
    return "unreconciled", "broker_position_mismatch" if comparable else "missing_position_evidence", None


def _observations(rows, opened_at, last_at):
    rows = [row for row in rows if opened_at <= row["observed_at"] <= last_at]
    marks = [row for row in rows if row["mtm"] is not None]
    index = [row for row in rows if row["index_ltp"] is not None]
    return marks, index


def _pnl(episode, positions, marks, status, cutoff):
    realized = sum(episode.realized.values(), ZERO)
    charges = sum((fill["charges"] for fill in episode.fills), ZERO)
    unrealized = ZERO
    as_of = episode.last_changed_at
    if episode.open_positions:
        unrealized = None
        if status in ("open", "unreconciled"):
            latest = marks[-1] if marks else None
            if latest and latest["observed_at"] >= as_of:
                unrealized = money(latest["mtm"]) - realized
                as_of = latest["observed_at"]
            else:
                coordinates = episode.open_positions
                sources = [positions.get(key) for key in coordinates]
                if all(row and row["mark"] is not None and row["at"] and as_of <= row["at"] <= cutoff for row in sources):
                    unrealized = sum(
                        ((money(row["mark"]) - pos.average) * pos.quantity
                         for row, pos in zip(sources, coordinates.values())), ZERO
                    )
                    as_of = min(row["at"] for row in sources)
    elif episode.missing_intraday_close:
        unrealized = None
    day_realized = episode.realized[local_day(cutoff)]
    day_charges = sum((fill["charges"] for fill in episode.fills if local_day(fill["at"]) == local_day(cutoff)), ZERO)
    totals = _amounts(realized, unrealized, charges)
    freshness = (
        "unavailable" if unrealized is None else "final" if not episode.open_positions else
        "stale" if cutoff - as_of > MARK_MAX_AGE else "marked"
    )
    return {**totals, "as_of": as_of, "freshness": freshness, "day": _amounts(day_realized, unrealized, day_charges)}


def _amounts(realized, unrealized, charges):
    gross = realized + unrealized if unrealized is not None else None
    return {
        "gross": gross, "charges": charges, "net": gross - charges if gross is not None else None,
        "realized": realized, "unrealized": unrealized,
    }


def _excursions(marks, closing):
    series = [money(row["mtm"]) for row in marks]
    if closing is not None:
        series.append(closing)
    if not series:
        return None, None
    high, drawdown = ZERO, ZERO
    for value in series:
        high = max(high, value)
        drawdown = max(drawdown, high - value)
    return max(series), drawdown


def _legs(episode):
    legs = {}
    for fill in episode.fills:
        coord = (fill["instrument_token"], fill["product"])
        if coord not in legs:
            legs[coord] = {
                "symbol": fill["symbol"], "exchange": fill["exchange"], "product": fill["product"],
                "open_quantity": episode.positions[coord].quantity, "fills": [],
            }
        legs[coord]["fills"].append({
            **{name: fill[name] for name in (
                "trade_id", "order_id", "side", "quantity", "price", "reference_price", "charges", "at",
            )},
            "reassignment_id": str(fill["correction"]["id"]) if fill["correction"] else None,
        })
    for (token, product), position in episode.open_positions.items():
        if (token, product) not in legs:
            earlier = next((leg for (other, _), leg in legs.items() if other == token), {})
            legs[(token, product)] = {
                "symbol": earlier.get("symbol"), "exchange": earlier.get("exchange"),
                "product": product, "open_quantity": position.quantity, "fills": [],
            }
    return list(legs.values())


def trade_view(
    episode, *, account, strategy, environment, run, plans, positions, capacity,
    observations, triggers, cutoff, historical=False,
):
    first, last = episode.fills[0], episode.fills[-1]
    status, reason, closed_at = _status(episode, run, positions, capacity, cutoff, historical=historical)
    end = closed_at or cutoff
    marks, index = _observations(observations, episode.opened_at, end)
    pnl = _pnl(episode, positions, marks, status, cutoff)
    max_gain, max_drawdown = _excursions(marks, pnl["gross"] if status == "closed" and marks else None)
    index_entry = index[0]["index_ltp"] if index and index[0]["observed_at"] - episode.opened_at <= MARK_MAX_AGE else None
    index_exit = index[-1]["index_ltp"] if index and closed_at and closed_at - index[-1]["observed_at"] <= MARK_MAX_AGE else None
    template, underlying = template_for(run, plans)
    trigger = next((row for row in reversed(triggers) if episode.opened_at <= row["triggered_at"] <= end), None)
    exit_details = exit_evidence(trigger, run, last) if closed_at or trigger else None
    strategy_type = "options" if run else "code"
    slippage = [
        (fill["reference_price"] - fill["price"]) * fill["quantity"] * (1 if fill["side"] == "BUY" else -1)
        for fill in episode.fills if fill["reference_price"] is not None
    ]
    return {
        "id": str(uuid5(NAMESPACE_URL, f"kite-algo:journal:{environment}:{account}:{episode.key}")),
        "_key": episode.key, "_episode_ids": list(dict.fromkeys(
            str(fill["episode_id"]) for fill in episode.fills if fill["episode_id"]
        )),
        "_worker_ids": list(dict.fromkeys(fill["worker_run"] for fill in episode.fills if fill["worker_run"])),
        "strategy_id": strategy["id"], "strategy_name": strategy["name"], "strategy_type": strategy_type,
        "idea_id": strategy.get("idea_id"), "idea_name": strategy.get("idea_name"), "setup_label": strategy["name"],
        "template_key": template, "option_run_id": episode.option_run_id, "position_episode_id": None,
        "environment": environment,
        "environment_id": str(first["environment_id"]) if first["environment_id"] else None,
        "status": status, "reconciliation_reason": reason, "opened_at": episode.opened_at, "closed_at": closed_at,
        "entry": _entry(first, run, plans), "exit": exit_details, "pnl": pnl,
        "holding_seconds": max(0, int((end - episode.opened_at).total_seconds())),
        "max_gain": max_gain, "max_drawdown": max_drawdown,
        "index": {
            "symbol": underlying, "entry": index_entry, "exit": index_exit,
            "move": index_exit - index_entry if index_exit is not None and index_entry is not None else None,
        },
        "slippage": sum(slippage, ZERO) if slippage else None,
        "legs": _legs(episode),
        "tags": [tag for tag in (strategy_type, environment, underlying, (exit_details or {}).get("reason")) if tag],
        "notes": [], "incidents": [],
    }

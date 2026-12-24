"""Edit the builder exits on an entered option run under its durable owner."""

from datetime import datetime, time
from hashlib import sha256
import json
from math import isfinite
from uuid import uuid4

from fastapi import HTTPException

from backend.options.execution.durable_store import DurableOptionRunStore
from backend.options.protection.evaluator import current_trailing_entry
from backend.options.protection.metrics import derive_protection_metrics
from backend.options.protection.ownership import OptionProtectionOwnerRefusal, OptionProtectionOwnerStore
from backend.options.protection.runtime import OPTION_EXIT_PRECEDENCE, option_run_generation, trailing_eligible
from backend.options.protection.staged_exit import StagedStructureExit, unresolved_stage_claim
from backend.options.strategy.ready_made import ExitsRequest, StrategyExits, _check_exit_levels, _whole_strategy_rules
from backend.strategies.market_session import IST, verified_session_window
from backend.strategies.risk_policy import classify_structure_family


def _error(status, code, message):
    return HTTPException(status, detail={"code": code, "message": message})


def _block(protection):
    protection = protection or {}
    return protection.get("protection_policy") or protection


def _field(rule):
    metric, role = rule.get("metric"), rule.get("role")
    if metric == "index_ltp":
        return "index_lower" if rule.get("operator") == "lte" else "index_upper"
    if metric == "premium_change_pct":
        return {"hard_stop": "premium_stop_pct", "profit_target": "premium_target_pct",
                "trailing_stop": "trailing_pct"}.get(role)
    if metric == "max_profit_captured_pct" and role == "profit_target":
        return "premium_target_pct"
    if metric == "nse_minutes":
        return "time_exit"
    if metric == "strategy_mtm" and rule.get("key") == "max_loss_inr":
        return "max_loss_inr"
    return None


def _clock(minutes):
    return f"{int(minutes) // 60:02d}:{int(minutes) % 60:02d}"


def number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if isfinite(result) else None


def rule_view(rule, metrics, trails=None, generation=1):
    """Describe a persisted trigger using the metric that the evaluator compares."""
    metric = rule.get("metric")
    threshold = number(rule.get("threshold"))
    op = rule.get("operator")
    if threshold is None or op not in {"lte", "gte"}:
        return None
    rule_id = rule.get("key") or metric
    field = _field(rule)
    unit = {"index_ltp": "index", "nse_minutes": "time", "strategy_mtm": "inr", "residual_mtm": "inr",
            "combined_premium": "points", "premium_change_pct": "pct",
            "combined_premium_change_pct": "pct", "max_profit_captured_pct": "pct",
            "pnl_inr": "inr", "pnl_pct": "pct", "ltp": "points"}.get(metric, metric)
    live = number(metrics.get(metric))
    activation = giveback = best = armed = None
    trailing = rule.get("role") == "trailing_stop"
    if trailing:
        activation, giveback = number(rule.get("activate_at")), number(rule.get("trail_by"))
        entry = current_trailing_entry(rule, trails or {}, generation)
        armed, best = bool(entry.get("activated")), number(entry.get("best"))
        if armed and best is not None and giveback is not None:
            threshold = round(best - giveback, 6)
    distance = None if live is None else round(
        live - threshold if op == "lte" and (not trailing or armed) else threshold - live, 2,
    )
    suffix = {"index": "pts", "points": "pts", "inr": "INR", "pct": "pp", "time": "min"}.get(unit, str(unit))
    if distance is None:
        description = "Current value unavailable"
    elif trailing and not armed:
        description = f"Arms in {max(distance, 0):g} {suffix}"
    elif distance <= 0:
        description = "At the exit level" if distance == 0 else f"{abs(distance):g} {suffix} past the exit"
    else:
        description = f"{distance:g} {suffix} away"
    return {
        "rule": "trailing_stop" if field == "trailing_pct" else rule_id,
        "label": {"index_lower": "Range lower", "index_upper": "Range upper"}.get(field)
        or rule.get("label") or str(rule_id).replace("_", " ").capitalize(),
        "level": _clock(threshold) if unit == "time" else threshold,
        "live_value": _clock(live) if unit == "time" and live is not None else live,
        "distance": distance, "distance_text": description, "unit": unit, "operator": op,
        "activation": activation, "giveback": giveback, "best": best, "armed": armed,
    }


def option_rule_views(run, now):
    metrics = derive_protection_metrics(run)
    local = now.astimezone(IST)
    metrics["nse_minutes"] = local.hour * 60 + local.minute
    return [
        view for rule in _block(run.protection).get("rules", [])
        if (view := rule_view(rule, metrics, run.metadata.get("trailing_stops"), option_run_generation(run)))
    ]


def _exits(block):
    values = {}
    for rule in block.get("rules", []):
        field = _field(rule)
        if field is None:
            continue
        value = rule["threshold"]
        if field == "trailing_pct":
            value = {"activate_pct": rule["activate_at"], "giveback_pct": rule["trail_by"]}
        elif field == "time_exit":
            value = _clock(value)
        elif field in {"max_loss_inr", "premium_stop_pct"}:
            value = abs(value)
        values[field] = value
    return StrategyExits.model_validate(values)


def _replacement(run, exits, now):
    block = _block(run.protection)
    current = _exits(block)
    if exits == current:
        return block
    if exits.index_lower is not None or exits.index_upper is not None:
        observation = (run.metadata.get("protection_metric_observations") or {}).get("index_ltp") or {}
        try:
            age = (now - datetime.fromisoformat(observation["observed_at"])).total_seconds()
        except (KeyError, TypeError, ValueError):
            age = float("inf")
        spot = number(derive_protection_metrics(run).get("index_ltp"))
        if not observation.get("available") or spot is None or spot <= 0 or not -2 <= age <= 15:
            raise _error(503, "OPTION_EXIT_SPOT_UNAVAILABLE", "A fresh index price is needed to check the exit range.")
        _check_exit_levels(ExitsRequest(**exits.model_dump()), spot)
    if exits.time_exit is not None and exits.time_exit != current.time_exit:
        local = now.astimezone(IST)
        cutoff = time.fromisoformat(exits.time_exit)
        try:
            session = verified_session_window("NSE", local.date())
        except RuntimeError:
            session = None
        if not session or not session[0] <= cutoff < session[1] or cutoff <= local.time():
            raise _error(422, "READY_MADE_EXIT_INVALID", "Choose a time later today within the NSE trading session.")

    # The builder measures a filled debit vertical's target against max profit.
    # Use the frozen structure and the priced entry direction to make the same choice.
    shape = block.get("structure_id") or (run.protection or {}).get("structure_id")
    credit = 0.0
    legs = {str(leg.get("leg_id")): leg for leg in run.legs if leg.get("leg_id")}
    signed_by_leg = {}
    for trade in run.trades:
        leg = legs.get(str(trade.get("leg_id") or ""))
        side = trade.get("transaction_type")
        price = None
        for key in ("price", "average_price", "fill_price"):
            price = number(trade.get(key))
            if price is not None:
                break
        if leg is not None and side == leg.get("transaction_type") and price is not None:
            signed = int(trade["quantity"]) * (1 if side == "BUY" else -1)
            credit -= price * signed
            leg_id = str(trade["leg_id"])
            signed_by_leg[leg_id] = signed_by_leg.get(leg_id, 0) + signed
    # Run legs carry transaction_type, while the family classifier reads side.
    priced = {
        leg_id: {
            **legs[leg_id], **(legs[leg_id].get("metadata") or {}),
            "side": str(legs[leg_id].get("transaction_type") or "").upper(),
            "signed_quantity": signed_quantity,
        }
        for leg_id, signed_quantity in signed_by_leg.items()
        if signed_quantity
    }
    debit_spread = shape in {"bull_call_spread", "bear_put_spread"} or (
        credit < 0 and len(priced) == 2 and classify_structure_family(list(priced.values())) == "vertical_spread"
    )

    old = {_field(rule): rule for rule in block.get("rules", []) if _field(rule) is not None}
    rules = [rule for rule in block.get("rules", []) if _field(rule) is None]
    for field, op, label in (("index_lower", "lte", "Range lower"), ("index_upper", "gte", "Range upper")):
        level = getattr(exits, field)
        if level is not None:
            rules.append({**old.get(field, {}), "key": old.get(field, {}).get("key", f"{field}_boundary"),
                          "metric": "index_ltp", "threshold": level, "role": "hard_stop",
                          "operator": op, "label": label, "action": "exit"})
    for rule in _whole_strategy_rules(ExitsRequest(**exits.model_dump()), debit_spread=debit_spread):
        field = _field(rule)
        if field == "trailing_pct":
            # State is keyed by rule identity. A new key also prevents an in-flight
            # observation, or re-adding a removed rule, from restoring the old peak.
            rule["key"] = old[field]["key"] if exits.trailing_pct == current.trailing_pct else f"trailing_stop_{uuid4().hex}"
        rules.append(rule)
    return {**block, "rules": rules, "exits": exits.model_dump(), "precedence": list(OPTION_EXIT_PRECEDENCE)}


def _digest(run, owner):
    last_edit = run.metadata.get("exit_policy_edit") or {}
    payload = [run.strategy_run_id, run.status, run.protection, option_run_generation(run), run.legs, run.trades, run.orders,
               owner.get("owner_epoch"), last_edit.get("id")]
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def option_exits(session_factory, db, *, strategy_id, run_id, now, actor, edit=None):
    store = DurableOptionRunStore(session_factory=session_factory)
    owners = OptionProtectionOwnerStore(session_factory=session_factory)
    try:
        run = store.get_run_in_session(db, run_id, for_update=edit is not None)
    except KeyError as exc:
        raise _error(404, "OPTION_RUN_NOT_FOUND", "The option run was not found.") from exc
    if edit is not None:
        # An action changes without advancing the epoch, so serialize this read
        # with the owner store's existing action and policy CAS operations.
        owners._advisory_lock(db, run_id)
    owner = owners.read(run_id, db=db) or {}
    if (not trailing_eligible(run) or not any(StagedStructureExit.own_open_by_leg(run).values())
            or unresolved_stage_claim(run.orders) or owner.get("state") != "active"
            or owner.get("strategy_id") != strategy_id or owner.get("action_state") not in {None, "none"}):
        raise _error(409, "OPTION_RUN_NOT_OPEN", "Only an open option run with no exit in progress can be edited.")
    digest = _digest(run, owner)
    if edit is not None:
        if edit.evidence_digest != digest:
            raise _error(409, "OPTION_EXITS_STALE", "The exit rules changed. Reload them before saving.")
        old = _block(run.protection)
        updated = _replacement(run, edit.exits, now)
        if updated != old:
            run.protection = {**(run.protection or {}), "protection_policy": updated} if (
                "protection_policy" in (run.protection or {})
            ) else updated
            policy = {**(owner.get("policy") or {}), "protection_policy": updated}
            if any(isinstance(rule, dict) and "metric" in rule for rule in policy.get("rules") or []):
                policy["rules"] = [rule for rule in policy["rules"] if "metric" not in rule]
            # Saved in the run in the same commit as the owner CAS and its policy event.
            audit = {"id": uuid4().hex, "actor": actor, "at": now.isoformat(), "old": old, "new": updated}
            run.metadata = {
                **run.metadata, "exit_policy_edit": audit,
                "exit_policy_edit_history": [*run.metadata.get("exit_policy_edit_history", []), audit],
            }
            try:
                saved = store.save_run_if_status(
                    run, allowed_from=("entered",), db=db, owner_policy=policy,
                    owner_run_id=owner.get("owner_run_id"), owner_observed_epoch=owner["owner_epoch"],
                )
            except OptionProtectionOwnerRefusal as exc:
                raise _error(409, "OPTION_EXITS_STALE", "The protection owner changed. Reload before saving.") from exc
            if not saved:
                raise _error(409, "OPTION_RUN_NOT_OPEN", "The option run is no longer open.")
            owner = owners.read(run_id, db=db)
            digest = _digest(run, owner)
    return {
        "strategy_id": strategy_id, "run_id": run_id, "evidence_digest": digest,
        "exits": _exits(_block(run.protection)), "rules": option_rule_views(run, now),
    }

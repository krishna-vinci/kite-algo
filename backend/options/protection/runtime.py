from __future__ import annotations

from backend.broker_api.instruments.instruments_repository import options_exchange_for_symbol

from copy import deepcopy
from math import isfinite
from typing import Any

from backend.options.execution.models import OptionRunState

from .evaluator import advance_trailing_state, current_trailing_entry, evaluate_option_rules, trailing_state_key
from .exit_builder import build_grouped_exit_orders
from .metrics import derive_protection_metrics
from .models import SUPPORTED_PROTECTION_METRIC_KEYS

OPTION_EXIT_PRECEDENCE = ("emergency_guard", "hard_stop", "trailing_stop", "profit_target")


def option_exit_precedence(roles: list[str]) -> list[str]:
    return [role for role in OPTION_EXIT_PRECEDENCE if role in roles] + [
        role for role in roles if role not in OPTION_EXIT_PRECEDENCE
    ]


def normalize_protection_config(protection: Any) -> dict[str, Any]:
    if protection is None:
        return {"rules": [], "precedence": []}
    if not isinstance(protection, dict):
        raise ValueError("Protection config must be an object")
    if "rules" not in protection and isinstance(protection.get("protection_policy"), dict):
        protection = protection["protection_policy"]

    raw_rules = protection.get("rules")
    if raw_rules is None:
        raw_rules = []
    if not isinstance(raw_rules, list):
        raise ValueError("Protection rules must be a list")

    normalized_rules: list[dict[str, Any]] = []
    keys: set[str] = set()
    for index, raw in enumerate(raw_rules):
        if not isinstance(raw, dict):
            raise ValueError(f"Protection rule at index {index} must be an object")
        metric = str(raw.get("metric") or "").strip()
        operator = str(raw.get("operator") or "").strip().lower()
        if metric not in SUPPORTED_PROTECTION_METRIC_KEYS:
            raise ValueError(f"Unsupported protection metric: {metric or '<missing>'}")
        if operator not in {"gte", "lte"}:
            raise ValueError(f"Unsupported protection operator: {operator or '<missing>'}")
        if "threshold" not in raw:
            raise ValueError(f"Protection rule at index {index} is missing threshold")
        threshold_value = raw.get("threshold")
        if threshold_value is None:
            raise ValueError(f"Protection rule at index {index} is missing threshold")
        try:
            threshold = float(threshold_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Protection rule at index {index} has invalid threshold") from exc
        if not isfinite(threshold):
            raise ValueError(f"Protection rule at index {index} has invalid threshold")
        if metric == "nse_minutes" and (operator != "gte" or not threshold.is_integer() or not 0 <= threshold < 1440):
            raise ValueError(f"Time exit at index {index} needs an IST minute of day")
        action = raw.get("action") or "exit"
        if action != "exit":
            raise ValueError(f"Unsupported option protection action: {action}")

        key = str(raw.get("key") or f"rule_{index + 1}")
        if key in keys:
            raise ValueError(f"Duplicate protection rule key: {key}")
        keys.add(key)
        normalized = {
            "key": key,
            "metric": metric,
            "operator": operator,
            "threshold": threshold,
            "role": raw.get("role") or "exit",
            "action": action,
        }
        if normalized["role"] == "trailing_stop":
            normalized.update(_normalize_trailing(raw, metric, index))
        normalized_rules.append(normalized)

    raw_precedence = protection.get("precedence")
    if raw_precedence is None:
        precedence: list[str] = [str(rule.get("role") or "exit") for rule in normalized_rules]
        if "trailing_stop" in precedence:
            precedence = option_exit_precedence(precedence)
    else:
        if not isinstance(raw_precedence, list):
            raise ValueError("Protection precedence must be a list")
        precedence = [str(item) for item in raw_precedence]

    return {"rules": normalized_rules, "precedence": precedence}


def option_run_generation(run: OptionRunState) -> int:
    return int((run.metadata or {}).get("structure_generation") or 1)


def trailing_eligible(run: OptionRunState) -> bool:
    return run.status == "entered" and not run.pending_legs and not run.failed_legs


def _normalize_trailing(raw: dict[str, Any], metric: str, index: int) -> dict[str, Any]:
    if metric not in {"strategy_mtm", "premium_change_pct"}:
        raise ValueError(f"Trailing stop at index {index} must use strategy_mtm or premium_change_pct")
    values: dict[str, float] = {}
    for name in ("activate_at", "trail_by"):
        try:
            value = float(raw.get(name))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Trailing stop at index {index} needs {name}") from exc
        if not isfinite(value):
            raise ValueError(f"Trailing stop at index {index} has invalid {name}")
        values[name] = value
    if values["trail_by"] <= 0:
        raise ValueError(f"Trailing stop at index {index} needs trail_by above zero")
    # ``threshold`` stays the activation level so the rule keeps its generic shape.
    return {**values, "operator": "lte", "threshold": values["activate_at"]}


def evaluate_option_protection_state(
    *,
    run: OptionRunState,
    protection: dict[str, Any] | None = None,
    metric_snapshot: dict[str, Any] | None = None,
    trailing_state: dict[str, Any] | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    config = normalize_protection_config(protection if protection is not None else run.protection)
    metrics = derive_protection_metrics(run, metric_snapshot=metric_snapshot)

    rules = list(config.get("rules") or [])
    # Only a live observation may move or fire a trailing stop. Without a
    # snapshot the metrics can be old metadata, so trailing rules are skipped.
    previous_trailing = trailing_state
    if previous_trailing is None:
        stored = (run.metadata or {}).get("trailing_stops") if isinstance(run.metadata, dict) else None
        previous_trailing = stored if isinstance(stored, dict) else {}
    live_observation = metric_snapshot is not None and trailing_eligible(run)
    if not live_observation:
        metrics.pop("nse_minutes", None)
    trailing_rules = [rule for rule in rules if rule["role"] == "trailing_stop"]
    generation = option_run_generation(run) if trailing_rules and live_observation else None
    # A snapshot can breach a previously committed stop. It cannot establish
    # a new peak, arm a trail or reconstruct prices missed during a stream gap.
    coverage = (metric_snapshot or {}).get("quote_coverage")
    can_advance = generation is not None and (coverage is None or coverage.get("status") == "stream")
    next_trailing = (
        advance_trailing_state(metrics=metrics, rules=trailing_rules, state=previous_trailing, now=now, generation=generation)
        if can_advance
        else dict(previous_trailing)
    )
    active_trailing = {}
    if generation is not None:
        for rule in trailing_rules:
            entry = current_trailing_entry(rule, next_trailing, generation)
            if entry:
                active_trailing[trailing_state_key(rule)] = dict(entry)
    trailing_fields = {
        "trailing_state": next_trailing,
        "trailing_updates": active_trailing,
        "trailing_changed": next_trailing != previous_trailing,
        "trailing_observed": can_advance and any(
            metrics.get(rule["metric"]) is not None for rule in trailing_rules
        ),
    }
    unavailable_metrics = _unavailable_rule_metrics(
        run, rules
    ) if metric_snapshot is None else []
    if not rules:
        return {
            "triggered": False,
            "matched_rule": None,
            "metrics": metrics,
            "unavailable_metrics": unavailable_metrics,
            "recommended_exit_orders": [],
            **trailing_fields,
        }

    matched = evaluate_option_rules(
        metrics=metrics,
        rules=rules,
        precedence=config.get("precedence") or [],
        trailing_state=active_trailing if live_observation else None,
    )
    if matched is None:
        return {
            "triggered": False,
            "matched_rule": None,
            "metrics": metrics,
            "unavailable_metrics": unavailable_metrics,
            "recommended_exit_orders": [],
            **trailing_fields,
        }

    open_quantity = metrics.get("open_quantity")
    has_open_quantity = False
    try:
        has_open_quantity = float(open_quantity or 0) > 0
    except (TypeError, ValueError):
        has_open_quantity = False

    recommended_exit_orders: list[dict[str, Any]] = []
    if has_open_quantity:
        recommended_exit_orders = _build_run_exit_orders(run)

    return {
        "triggered": True,
        "matched_rule": deepcopy(matched) if isinstance(matched, dict) else matched,
        "metrics": metrics,
        "unavailable_metrics": unavailable_metrics,
        "recommended_exit_orders": recommended_exit_orders,
        **trailing_fields,
    }


def _unavailable_rule_metrics(
    run: OptionRunState, rules: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    metadata = run.metadata if isinstance(run.metadata, dict) else {}
    observations = metadata.get("protection_metric_observations")
    if not isinstance(observations, dict):
        return []
    unavailable: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rule in rules:
        metric = str(rule.get("metric") or "")
        if not metric or metric in seen:
            continue
        observation = observations.get(metric)
        if not isinstance(observation, dict) or observation.get("available") is not False:
            continue
        seen.add(metric)
        unavailable.append(
            {
                "metric": metric,
                "observed_at": observation.get("observed_at"),
                "checked_at": observation.get("checked_at"),
                "unavailable_since": observation.get("unavailable_since")
                or observation.get("checked_at"),
                "reason": str(observation.get("reason") or "metric unavailable"),
            }
        )
    return unavailable


def _build_run_exit_orders(run: OptionRunState) -> list[dict[str, Any]]:
    positions: list[dict[str, Any]] = []

    if run.trades:
        leg_meta = {str(leg.get("leg_id") or ""): leg for leg in run.legs if leg.get("leg_id")}
        net_by_leg: dict[str, int] = {}
        for trade in run.trades:
            leg_id = str(trade.get("leg_id") or "")
            if not leg_id:
                continue
            quantity = int(trade.get("quantity") or 0)
            side = str(trade.get("transaction_type") or "").upper()
            if side == "BUY":
                net_by_leg[leg_id] = net_by_leg.get(leg_id, 0) + quantity
            elif side == "SELL":
                net_by_leg[leg_id] = net_by_leg.get(leg_id, 0) - quantity

        for leg_id, net_quantity in net_by_leg.items():
            if net_quantity == 0:
                continue
            leg = leg_meta.get(leg_id, {})
            trade = next((item for item in run.trades if str(item.get("leg_id") or "") == leg_id), {})
            positions.append(
                {
                    "exchange": leg.get("exchange")
                    or trade.get("exchange")
                    or options_exchange_for_symbol(
                        leg.get("tradingsymbol") or trade.get("tradingsymbol")
                    ),
                    "tradingsymbol": leg.get("tradingsymbol") or trade.get("tradingsymbol"),
                    "net_quantity": net_quantity,
                    "product": run.product,
                    "apply_market_protection": True,
                    "exit_order_type": leg.get("exit_order_type"),
                    "exit_price": leg.get("exit_price"),
                    "limit_price": leg.get("limit_price"),
                    "exit_variety": leg.get("exit_variety"),
                    "market_protection": leg.get("market_protection"),
                }
            )
    else:
        completed = {str(leg_id) for leg_id in run.completed_legs}
        candidate_legs = [
            leg for leg in run.legs if not completed or str(leg.get("leg_id") or "") in completed
        ]
        for leg in candidate_legs:
            quantity = int(leg.get("quantity") or 0)
            if quantity <= 0:
                continue
            side = str(leg.get("transaction_type") or "").upper()
            if side == "BUY":
                net_quantity = quantity
            elif side == "SELL":
                net_quantity = -quantity
            else:
                continue
            positions.append(
                {
                    "exchange": leg.get("exchange") or "NFO",
                    "tradingsymbol": leg.get("tradingsymbol"),
                    "net_quantity": net_quantity,
                    "product": run.product,
                    "apply_market_protection": True,
                    "exit_order_type": leg.get("exit_order_type"),
                    "exit_price": leg.get("exit_price"),
                    "limit_price": leg.get("limit_price"),
                    "exit_variety": leg.get("exit_variety"),
                    "market_protection": leg.get("market_protection"),
                }
            )

    orders, _skipped = build_grouped_exit_orders(
        positions,
        product_override=run.product,
        exit_order_type="MARKET",
    )
    return orders

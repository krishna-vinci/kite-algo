from __future__ import annotations

from copy import deepcopy
from json import dumps
from math import isfinite
from typing import Any, Dict, Iterable, Mapping, Optional

TRAILING_ROLE = "trailing_stop"


def evaluate_option_rules(
    *,
    metrics: Dict[str, Any],
    rules: Iterable[Any],
    precedence: Iterable[Any],
    trailing_state: Optional[Mapping[str, Any]] = None,
) -> Optional[Any]:
    """First matching rule in role order.

    A trailing stop needs ``trailing_state`` (see ``advance_trailing_state``);
    without it the rule is skipped, so a caller with no live observation can
    never fire one.
    """
    role_order = [str(role) for role in (precedence or [])]
    normalized_rules = list(rules or [])

    for role in role_order:
        for rule in normalized_rules:
            rule_role = _get_rule_value(rule, "role")
            if str(rule_role) != role:
                continue

            metric_key = _get_rule_value(rule, "metric")
            metric_lookup_key = metric_key.value if hasattr(metric_key, "value") else metric_key
            value = metrics.get(metric_lookup_key)
            if value is None:
                continue

            if role == TRAILING_ROLE:
                if trailing_state is not None and _trailing_hit(rule, value, trailing_state):
                    return rule
                continue

            operator = str(_get_rule_value(rule, "operator") or "")
            threshold = _get_rule_value(rule, "threshold")

            if operator == "lte" and float(value) <= float(threshold):
                return rule
            if operator == "gte" and float(value) >= float(threshold):
                return rule

    return None


def advance_trailing_state(
    *,
    metrics: Mapping[str, Any],
    rules: Iterable[Any],
    state: Optional[Mapping[str, Any]],
    now: Optional[str] = None,
    generation: int = 1,
) -> Dict[str, Any]:
    """Ratchet each trailing rule's best value from one fresh metric observation.

    A rule arms once its metric reaches ``activate_at``; from then on ``best``
    only moves up. A missing or non-finite metric changes nothing.
    """
    new_state: Dict[str, Any] = deepcopy(dict(state or {}))
    for rule in rules or []:
        if str(_get_rule_value(rule, "role")) != TRAILING_ROLE:
            continue
        metric = _get_rule_value(rule, "metric")
        metric = metric.value if hasattr(metric, "value") else metric
        value = _number(metrics.get(metric))
        activate_at = _number(_get_rule_value(rule, "activate_at"))
        trail_by = _number(_get_rule_value(rule, "trail_by"))
        if value is None or activate_at is None or trail_by is None:
            continue
        entry = dict(current_trailing_entry(rule, new_state, generation))
        best = _number(entry.get("best"))
        if best is None:
            if value < activate_at:
                continue
            best = value
            if now:
                entry["activated_at"] = now
        else:
            best = max(best, value)
        if best != entry.get("best") and now:
            entry["updated_at"] = now
        entry.update({
            "generation": generation, "activated": True,
            "best": best, "trail_by": trail_by, "stop_level": round(best - trail_by, 6),
        })
        new_state[trailing_state_key(rule)] = entry
    return new_state


def trailing_state_key(rule: Any) -> str:
    return dumps([
        _get_rule_value(rule, "key") or TRAILING_ROLE, _get_rule_value(rule, "metric"),
        _number(_get_rule_value(rule, "activate_at")), _number(_get_rule_value(rule, "trail_by")),
    ], separators=(",", ":"))


def current_trailing_entry(rule: Any, state: Mapping[str, Any], generation: int) -> Mapping[str, Any]:
    entry = state.get(trailing_state_key(rule))
    if isinstance(entry, Mapping) and entry.get("generation") == generation:
        return entry
    return {}


def _trailing_hit(rule: Any, value: Any, state: Mapping[str, Any]) -> bool:
    entry = state.get(trailing_state_key(rule))
    best = _number(entry.get("best")) if isinstance(entry, Mapping) and entry.get("activated") else None
    trail_by = _number(_get_rule_value(rule, "trail_by"))
    current = _number(value)
    if best is None or trail_by is None or current is None:
        return False
    return current <= round(best - trail_by, 6)


def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _get_rule_value(rule: Any, key: str) -> Any:
    if isinstance(rule, dict):
        return rule.get(key)
    return getattr(rule, key, None)

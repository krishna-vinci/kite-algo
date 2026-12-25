"""Plain sentences for a rule and for why it fired.

Wording comes only from the stored definition or from the evidence recorded
when the rule fired. A value that was not recorded is left out, never guessed.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from backend.alerts.types import Condition, Operand, Stage

__all__ = ["describe_condition", "describe_stage", "explain_evidence"]

_IST = timezone(timedelta(hours=5, minutes=30))

_FIELD_LABELS = {
    "ltp": "price",
    "prev_day_high": "previous day's high",
    "prev_day_low": "previous day's low",
    "change_pct": "day change %",
}

# op -> (rule wording, wording once it has happened)
_OPS = {
    "crosses_above": ("crosses above", "crossed above"),
    "crosses_below": ("crosses below", "crossed below"),
    "gt": ("is above", "was above"),
    "gte": ("is at or above", "was at or above"),
    "lt": ("is below", "was below"),
    "lte": ("is at or below", "was at or below"),
    "within": ("moves between", "moved between"),
    "rises_pct": ("rises", "rose"),
    "falls_pct": ("falls", "fell"),
    "breaks_prev_high": ("breaks above", "broke above"),
    "breaks_prev_low": ("breaks below", "broke below"),
}

_ARITHMETIC = {"add": "+", "subtract": "−", "multiply": "×", "divide": "÷"}

_TIMEFRAMES = {
    "minute": "1-minute",
    "day": "daily",
    "1d": "daily",
    "week": "weekly",
}


def _number(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "?"
    digits = 4 if 0 < abs(value) < 1 else 2
    whole, _, fraction = f"{abs(value):.{digits}f}".partition(".")
    if len(whole) > 3:  # Indian grouping: 12,34,567
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while head:
            groups.insert(0, head[-2:])
            head = head[:-2]
        whole = ",".join([*groups, tail])
    fraction = fraction.rstrip("0").ljust(2, "0") if fraction else ""
    sign = "-" if value < 0 else ""
    return f"{sign}{whole}.{fraction}" if fraction.strip("0") else f"{sign}{whole}"


def _timeframe(code: Any) -> str:
    text = str(code or "").strip()
    if text in _TIMEFRAMES:
        return _TIMEFRAMES[text]
    for suffix in ("minute", "m"):
        if text.endswith(suffix) and text[: -len(suffix)].isdigit():
            return f"{text[: -len(suffix)]}-minute"
    return text


def _ist(raw: Any) -> Optional[str]:
    try:
        moment = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(_IST).strftime("%d %b %H:%M IST")


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _operand(operand: Optional[Operand]) -> str:
    if operand is None:
        return "?"
    if operand.kind == "value":
        return _number(operand.value)
    if operand.kind == "field":
        name = str(operand.name or "")
        return _FIELD_LABELS.get(name, name.rpartition(".")[2].replace("_", " "))
    params = dict(operand.params or {})
    if operand.kind == "pair":
        legs = " and ".join(
            str(params[key]) for key in ("instrument", "reference") if params.get(key)
        )
        return f"{str(operand.name or 'pair').replace('_', ' ')} of {legs}".strip()
    if operand.name:
        name = operand.name.removeprefix("stage:")
        settings = "/".join(
            str(params[key]) for key in sorted(params)
            if isinstance(params[key], (int, float)) and not isinstance(params[key], bool)
        )
        text = " ".join(part for part in (name.replace("_", " ").upper(), settings) if part)
        if operand.source and operand.source != "close":
            text += f" of {operand.source}"
        if operand.offset:
            text += f", {operand.offset} bar{'s' if operand.offset != 1 else ''} back"
        return text
    from backend.workflows.compiler import _coerce_expression_arg

    for op, symbol in _ARITHMETIC.items():
        args = params.get(op)
        if isinstance(args, list) and len(args) == 2:
            return f" {symbol} ".join(_operand(_coerce_expression_arg(arg)) for arg in args)
    return "calculated value"


def _target(condition: Condition) -> str:
    right = condition.right
    if condition.op == "within":
        low = right.value if right.value is not None else right.params.get("lo")
        return f"{_number(low)} and {_number(right.params.get('hi'))}"
    if condition.op in ("rises_pct", "falls_pct"):
        return f"{_operand(right)}%"
    return _operand(right)


def describe_condition(condition: Condition) -> str:
    """``price crosses above 1,248``."""
    verb = _OPS.get(condition.op, (condition.op.replace("_", " "),))[0]
    return f"{_operand(condition.left)} {verb} {_target(condition)}"


def _join(conditions: Iterable[Condition], word: str) -> str:
    return f" {word} ".join(describe_condition(condition) for condition in conditions)


def _groups(groups: Iterable[Any]) -> str:
    parts = []
    for group in groups:
        text = _join(group.conditions, "or" if group.kind == "any" else "and")
        parts.append(f"not ({text})" if group.kind == "not" else text)
    return " and ".join(parts)


def describe_stage(stage: Stage) -> str:
    """One stage as a sentence, with its candle size when it uses candles."""
    if stage.sequence is not None:
        text = f"{_groups(stage.sequence.first)}, then {_groups(stage.sequence.then)}"
    elif stage.breadth is not None:
        text = (
            f"at least {stage.breadth.distinct_instruments} stocks where "
            f"{_groups(stage.breadth.condition)}"
        )
    else:
        parts = [_join(stage.conditions, "and")] if stage.conditions else []
        if stage.any_conditions:
            joined = _join(stage.any_conditions, "or")
            parts.append(f"({joined})" if parts and len(stage.any_conditions) > 1 else joined)
        if stage.not_conditions:
            parts.append(f"not ({_join(stage.not_conditions, 'and')})")
        text = " and ".join(parts)
    if not text:
        return ""
    if stage.consecutive_bars and stage.consecutive_bars > 1:
        text += f" for {stage.consecutive_bars} candles in a row"
    if stage.clock == "candle_close" and stage.timeframe:
        text += f", on {_timeframe(stage.timeframe)} candles"
    return _capital(text)


# ---------------------------------------------------------------------------
# evidence
# ---------------------------------------------------------------------------


def _parse_operand(text: str) -> tuple[Optional[Operand], str]:
    """Read one ``predicates._operand_key`` fragment; returns the remainder."""
    kind, _, rest = text.partition(":")
    if kind == "indicator":
        name, _, rest = rest.partition(":")
        try:
            params, end = json.JSONDecoder().raw_decode(rest)
        except ValueError:
            return None, ""
        operand = Operand(
            kind="indicator",
            name=None if name == "None" else name,
            params=params if isinstance(params, dict) else {},
        )
        return operand, rest[end:].removeprefix(":")
    value, _, rest = rest.partition(":")
    if kind == "field":
        # Fundamental and external names never contain a colon.
        return Operand(kind="field", name=value), rest
    if kind == "value":
        try:
            return Operand(kind="value", value=float(value)), rest
        except ValueError:
            return Operand(kind="value"), rest
    return None, ""


def _parse_key(key: str) -> Optional[Condition]:
    if key.startswith("layer:"):
        key = key.split(":", 2)[-1]
    op, _, rest = key.partition(":")
    if op not in _OPS or not rest:
        return None
    left, rest = _parse_operand(rest)
    right, _ = _parse_operand(rest)
    if left is None or right is None:
        return None
    return Condition(left=left, op=op, right=right)


_META = ("level", "prev_ltp", "prev_level", "lo", "hi", "baseline", "baseline_ts",
         "pct", "threshold", "hysteresis_release")


def _fact(condition: Condition, seen: dict) -> Optional[dict]:
    """The recorded values of one condition, and whether they met it."""
    current = next(
        (value for key, value in seen.items()
         if key not in _META and isinstance(value, (int, float))),
        None,
    )
    if current is None:
        return None
    op, level, previous = condition.op, seen.get("level"), seen.get("prev_ltp")
    left, happened = _capital(_operand(condition.left)), _OPS[op][1]
    # A fixed level is in the sentence already; a moving one needs its value.
    fixed = condition.right.kind == "value"
    if op.startswith("crosses"):
        before = level if fixed else seen.get("prev_level")
        up = op == "crosses_above"
        met = previous is not None and level is not None and before is not None and (
            (previous <= before and current >= level) if up
            else (previous >= before and current <= level)
        )
        if fixed:
            detail = f"it was {_number(previous)}, then {_number(current)}"
        else:
            detail = (
                f"it was {_number(previous)} against {_number(before)}, "
                f"then {_number(current)} against {_number(level)}"
            )
        if previous is None or before is None:
            detail = f"it was {_number(current)}"
        return {"met": met, "text": f"{left} {happened} {_target(condition)}: {detail}"}
    if op == "within":
        low, high = seen.get("lo"), seen.get("hi")
        met = low is not None and high is not None and low <= current <= high
        return {
            "met": met,
            "text": f"{left} {happened} {_number(low)} and {_number(high)}: it was {_number(current)}",
        }
    if op.endswith("_pct"):
        pct, threshold = seen.get("pct"), seen.get("threshold")
        if pct is None:
            return None
        met = threshold is not None and (pct >= threshold if op == "rises_pct" else pct <= -threshold)
        since = _ist(seen.get("baseline_ts"))
        start = f"{_number(seen.get('baseline'))}{f' at {since}' if since else ''}"
        return {
            "met": met,
            "text": (
                f"{left} {happened if met else 'moved'} {_number(abs(pct) if met else pct)}%: "
                f"from {start} to {_number(current)}, your limit was {_number(threshold)}%"
            ),
        }
    if level is None:
        return None
    release = seen.get("hysteresis_release")
    bound = level if release is None else release
    met = {
        "gt": current > bound, "gte": current >= bound,
        "lt": current < bound, "lte": current <= bound,
        "breaks_prev_high": current > bound, "breaks_prev_low": current < bound,
    }[op]
    target = _target(condition) if fixed else f"{_target(condition)} ({_number(level)})"
    return {"met": met, "text": f"{left} {happened} {target}: it was {_number(current)}"}


def explain_evidence(evidence: Any) -> dict:
    """``{"reasons": [...], "others": [...], "basis": str | None}``.

    ``reasons`` are the conditions the recorded values met. ``others`` were
    checked at the same moment and were not met, for example the other side of
    an "any of" rule. Both are empty for evidence this module cannot read.
    """
    if not isinstance(evidence, dict):
        return {"reasons": [], "others": [], "basis": None}
    reasons, others = [], []
    for key, seen in evidence.items():
        condition = _parse_key(str(key)) if isinstance(seen, dict) else None
        fact = _fact(condition, seen) if condition is not None else None
        if fact is None:
            continue
        if fact["met"]:
            reasons.append(fact["text"])
        else:
            others.append(
                f"{_capital(describe_condition(condition))} was not met"
                f" ({fact['text'].rpartition(': ')[2]})"
            )
    count = evidence.get("consecutive_count")
    if reasons and isinstance(count, int) and count > 1:
        reasons.append(f"This held for {count} candles in a row")
    basis = None
    if reasons or others:
        basis = (
            f"Checked on a completed {_timeframe(evidence.get('timeframe'))} candle"
            if evidence.get("epoch_id") == "candle" and evidence.get("timeframe")
            else "Checked on the live price"
        )
    return {"reasons": reasons, "others": others, "basis": basis}

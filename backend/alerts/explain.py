"""Plain sentences for a rule and for why it fired.

Wording comes only from the stored definition or from the evidence recorded
when the rule fired. A value that was not recorded is left out, never guessed.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Iterator, Optional

from backend.alerts.types import Condition, Operand, Stage
from backend.workflows import registry

__all__ = ["describe_condition", "describe_stage", "describe_value", "explain_evidence"]

_IST = timezone(timedelta(hours=5, minutes=30))

#: Movement away from a high or low since the alert was switched on.
_EXTREMES = {
    "fall_from_high": ("falls", "fell", "high"), "fall_from_high_pct": ("falls", "fell", "high"),
    "rise_from_low": ("rises", "rose", "low"), "rise_from_low_pct": ("rises", "rose", "low"),
}

_FIELD_LABELS = {
    "ltp": "price",
    "prev_day_high": "previous day's high",
    "prev_day_low": "previous day's low",
    "change_pct": "today's change",
    "weekly_change_pct": "last week's change",
    "fundamentals.pe_ratio": "PE ratio",
    "fundamentals.market_cap": "market cap (₹ crore)",
    "fundamentals.latest_roce_pct": "ROCE",
    "fundamentals.latest_roe_pct": "ROE",
    "fundamentals.dividend_yield_pct": "dividend yield",
    "fundamentals.quarterly_revenue_yoy_pct": "quarterly sales growth",
    "fundamentals.quarterly_profit_yoy_pct": "quarterly profit growth",
    "fundamentals.promoter_holding_pct": "promoter holding",
    "fundamentals.promoter_holding_change_1y_pct": "1-year change in promoter holding",
    "fundamentals.fii_holding_change_1y_pct": "1-year change in FII holding",
    "fundamentals.fii_holding_pct": "FII holding",
    "fundamentals.dii_holding_pct": "DII holding",
    "fundamentals.dii_holding_change_1y_pct": "1-year change in DII holding",
    "fundamentals.debt_to_equity": "debt to equity",
    "event.days_to_results": "days to the results",
    "event.days_to_dividend": "days to the dividend date",
    "event.days_to_split_or_bonus": "days to the split or bonus",
    "option.premium": "premium",
    "option.premium_change_pct": "premium change today",
    "option.oi": "open interest",
    "option.oi_change_pct": "open interest change today",
    "option.iv": "implied volatility",
    "option.iv_change": "implied volatility change today",
    "option.from_spot_pct": "strike's distance from spot",
    "option.spread_pct": "gap between bid and ask",
    "option.pcr": "put-call ratio near the money",
    "option.atm_iv": "at-the-money volatility",
    "option.straddle_pct": "at-the-money straddle as % of spot",
    "option.iv_rank": "IV rank",
}

# What one bar is called: a "20-day high" on daily bars is "20-candle" on others.
_CANDLE: ContextVar[str] = ContextVar("candle", default="day")

# Units a calculated value is shown with, before and after the number.
_UNITS = {"percent": ("", "%"), "times": ("", "×"), "rupees": ("₹", "")}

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


def _day(raw: Any) -> Optional[str]:
    try:
        return date.fromisoformat(str(raw)).strftime("%d %b %Y")
    except ValueError:
        return None


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _operand(operand: Optional[Operand], watch: Optional[dict] = None) -> str:
    if operand is None:
        return "?"
    if operand.kind == "value":
        return _number(operand.value)
    if operand.kind == "field":
        name = str(operand.name or "")
        if watch and name == "ltp":
            return watch["quantity"]
        return _FIELD_LABELS.get(name, name.rpartition(".")[2].replace("_", " "))
    params = dict(operand.params or {})
    if operand.kind == "pair":
        legs = " and ".join(
            str(params[key]) for key in ("instrument", "reference") if params.get(key)
        )
        return f"{str(operand.name or 'pair').replace('_', ' ')} of {legs}".strip()
    if operand.name:
        name = operand.name.removeprefix("stage:")
        if name in _WORDED or (name in registry.FEATURE_FUNCTIONS and params.get("candles")):
            text = registry.feature_text(name, params, candle=_CANDLE.get())
            return text + (f", {operand.offset} {_CANDLE.get()}{'s' if operand.offset != 1 else ''} earlier" if operand.offset else "")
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


# Older indicators keep the short form their saved alerts already use.
_WORDED = {name for name, spec in registry.FEATURE_FUNCTIONS.items()
           if name not in ("sma", "ema", "wma", "rsi", "atr", "volume_sma", "volume_ratio", "vwap_session")}


@contextmanager
def candle_words(size: Optional[str]) -> Iterator[None]:
    """Word every rule inside for one candle size: days, or candles within a day."""
    token = _CANDLE.set("day" if size in (None, "day") else "candle")
    try:
        yield
    finally:
        _CANDLE.reset(token)


def describe_value(operand: Operand) -> str:
    """The name of one side of a rule: ``20-day average turnover``."""
    return _capital(_operand(operand))


def describe_reading(condition: Condition, value: Any) -> Optional[str]:
    """The left side's value with its unit, or None for a yes-or-no shape."""
    if _state(condition) is not None:
        return None
    left = condition.left
    if left.kind == "field" and left.name in registry.EVENT_FIELDS and value >= registry.NO_EVENT:
        return "none announced"
    amounts = _amounts(condition, None)
    if left.kind == "indicator":
        amounts = _UNITS.get((registry.FEATURE_FUNCTIONS.get(left.name) or {}).get("unit"), ("", ""))
    return _show(round(value, 2) if abs(value) >= 0.01 else value, amounts)


def _state(condition: Condition) -> Optional[str]:
    """Wording of a yes-or-no shape: "bullish engulfing candle"."""
    left, right = condition.left, condition.right
    if left.kind != "indicator" or right.kind != "value" or left.name not in registry.FEATURE_FUNCTIONS:
        return None
    wanted = {"gte": 1, "lte": -1}.get(condition.op)
    template = registry.feature_states(left.name, left.params).get(wanted) if right.value == wanted else None
    if template is None:
        return None
    text = registry.feature_text(left.name, left.params, template, candle=_CANDLE.get())
    size = registry.CANDLE_SIZES.get(str(left.params.get("candles") or ""))
    return f"{text}, on {size['adjective']} candles" if size else text


def _amounts(condition: Condition, watch: Optional[dict]) -> tuple[str, str]:
    """What goes before and after every number of this condition."""
    name = condition.left.name if condition.left.kind == "field" else ""
    if name == "change_pct" or str(name).endswith("_pct"):
        return "", "%"
    if name in registry.EVENT_FIELDS:
        return "", " days"
    if name in registry.OPTION_FIELDS:
        return {"percent": ("", "%"), "price": ("₹", ""), "points": ("", " points")}.get(
            registry.OPTION_FIELDS[name]["unit"], ("", ""))
    if condition.left.kind == "indicator" and condition.right.kind == "value":
        return _UNITS.get((registry.FEATURE_FUNCTIONS.get(condition.left.name) or {}).get("unit"), ("", ""))
    unit = (watch or {}).get("unit")
    if name not in ("ltp", *_EXTREMES) or unit is None:
        return "", ""
    return {"rupees": ("₹", ""), "percent": ("", "%")}.get(unit, ("", " points"))


def _show(value: Any, amounts: tuple[str, str]) -> str:
    text = f"{amounts[0]}{_number(value)}{amounts[1]}"
    return f"-{text.replace('-', '')}" if text.startswith("₹-") else text


def _target(condition: Condition, watch: Optional[dict] = None) -> str:
    right = condition.right
    amounts = _amounts(condition, watch)
    if right.kind == "value" and condition.op not in ("within", "rises_pct", "falls_pct"):
        return _show(right.value, amounts)
    unit = amounts[1]
    if condition.op == "within":
        low = right.value if right.value is not None else right.params.get("lo")
        return f"{_number(low)}{unit} and {_number(right.params.get('hi'))}{unit}"
    if condition.op in ("rises_pct", "falls_pct"):
        return f"{_operand(right)}%"
    return f"{_operand(right)}{unit}"


def _moves(condition: Condition) -> Optional[tuple[str, str, str]]:
    """Wording of "falls 3% from its high", for the one form that means that."""
    name = condition.left.name if condition.left.kind == "field" else None
    return _EXTREMES.get(name) if condition.op == "crosses_above" and condition.right.kind == "value" else None


def _near(condition: Condition, watch: Optional[dict]) -> Optional[str]:
    """What a "tell me when it is close" rule is measured from: "the stop"."""
    before, found, exit_name = str((watch or {}).get("quantity") or "").partition("distance to ")
    left = condition.left
    near = found and not before and left.kind == "field" and left.name == "ltp" and condition.op == "crosses_below"
    return exit_name if near and condition.right.kind == "value" else None


def describe_condition(condition: Condition, watch: Optional[dict] = None) -> str:
    """``price crosses above 1,248``."""
    word = _CANDLE.get()
    if condition.within_bars:
        return f"{_describe(condition, watch)} within the last {condition.within_bars} {word}s"
    if condition.for_bars:
        return f"{_describe(condition, watch)} for {condition.for_bars} {word}s in a row"
    return _describe(condition, watch)


def _describe(condition: Condition, watch: Optional[dict]) -> str:
    state = _state(condition)
    if state:
        return state
    moves = _moves(condition)
    if moves:
        what = watch["quantity"] if watch else "price"
        return f"{what} {moves[0]} {_target(condition, watch)} from its {moves[2]}"
    near = _near(condition, watch)
    if near:
        return f"within {_target(condition, watch)} of {near}"
    verb = _OPS.get(condition.op, (condition.op.replace("_", " "),))[0]
    return f"{_operand(condition.left, watch)} {verb} {_target(condition, watch)}"


def _join(conditions: Iterable[Condition], word: str, watch: Optional[dict] = None) -> str:
    return f" {word} ".join(describe_condition(condition, watch) for condition in conditions)


def _groups(groups: Iterable[Any]) -> str:
    parts = []
    for group in groups:
        text = _join(group.conditions, "or" if group.kind == "any" else "and")
        parts.append(f"not ({text})" if group.kind == "not" else text)
    return " and ".join(parts)


def describe_stage(stage: Stage, watch: Optional[dict] = None) -> str:
    """One stage as a sentence, with its candle size when it uses candles.

    ``watch`` is ``{"quantity", "unit"}`` when the alert follows a calculated
    number instead of a price."""
    with candle_words(stage.timeframe):
        return _describe_stage(stage, watch)


def _describe_stage(stage: Stage, watch: Optional[dict]) -> str:
    if stage.sequence is not None:
        text = f"{_groups(stage.sequence.first)}, then {_groups(stage.sequence.then)}"
    elif stage.breadth is not None:
        text = (
            f"at least {stage.breadth.distinct_instruments} stocks where "
            f"{_groups(stage.breadth.condition)}"
        )
    else:
        parts = [_join(stage.conditions, "and", watch)] if stage.conditions else []
        if stage.any_conditions:
            some = stage.any_at_least or 1
            joined = _join(stage.any_conditions, "or" if some == 1 else "·", watch)
            if some > 1:
                joined = f"at least {some} of {len(stage.any_conditions)}: {joined}"
            parts.append(f"({joined})" if parts and len(stage.any_conditions) > 1 else joined)
        if stage.not_conditions:
            parts.append(f"not ({_join(stage.not_conditions, 'or', watch)})")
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


def _fact(condition: Condition, seen: dict, evidence: dict) -> Optional[dict]:
    """The recorded values of one condition, and whether they met it."""
    current = next(
        (value for key, value in seen.items()
         if key not in _META and isinstance(value, (int, float))),
        None,
    )
    if current is None:
        return None
    op, level, previous = condition.op, seen.get("level"), seen.get("prev_ltp")
    watch = evidence.get("watch") if isinstance(evidence.get("watch"), dict) else None
    amounts = _amounts(condition, watch)
    left, happened = _capital(_operand(condition.left, watch)), _OPS[op][1]
    target = _target(condition, watch)
    # A fixed level is in the sentence already; a moving one needs its value.
    fixed = condition.right.kind == "value"
    if op.startswith("crosses"):
        before = level if fixed else seen.get("prev_level")
        up = op == "crosses_above"
        met = previous is not None and level is not None and before is not None and (
            (previous <= before and current >= level) if up
            else (previous >= before and current <= level)
        )
        moves = _moves(condition)
        if moves:
            start = (evidence.get("extremes") or {}).get(moves[2])
            what = _capital(watch["quantity"] if watch else "price")
            where = f" of {_show(start, _level_amounts(watch))}" if start is not None else ""
            return {"met": met, "text": (
                f"{what} {moves[1]} {_show(current, amounts)} from its {moves[2]}{where}: your limit was {target}"
            )}
        near = _near(condition, watch)
        if near:
            return {"met": met, "text": (
                f"Within {target} of {near}: it was {_show(previous, amounts)} away, then {_show(current, amounts)}"
            )}
        if fixed:
            detail = f"it was {_show(previous, amounts)}, then {_show(current, amounts)}"
        else:
            detail = (
                f"it was {_number(previous)} against {_number(before)}, "
                f"then {_number(current)} against {_number(level)}"
            )
        if previous is None or before is None:
            detail = f"it was {_show(current, amounts)}"
        return {"met": met, "text": f"{left} {happened} {target}: {detail}"}
    if op == "within":
        low, high = seen.get("lo"), seen.get("hi")
        met = low is not None and high is not None and low <= current <= high
        return {
            "met": met,
            "text": f"{left} {happened} {target}: it was {_show(current, amounts)}",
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
    if not fixed:
        target = f"{target} ({_number(level)})"
    return {"met": met, "text": f"{left} {happened} {target}: it was {_show(current, amounts)}"}


def _level_amounts(watch: Optional[dict]) -> tuple[str, str]:
    return ("₹", "") if watch and watch.get("unit") == "rupees" else ("", "")


def explain_evidence(evidence: Any) -> dict:
    """``{"reasons": [...], "others": [...], "basis": str | None}``.

    ``reasons`` are the conditions the recorded values met. ``others`` were
    checked at the same moment and were not met, for example the other side of
    an "any of" rule. Both are empty for evidence this module cannot read.
    """
    if not isinstance(evidence, dict):
        return {"reasons": [], "others": [], "basis": None}
    if evidence.get("message_kind") == "contract_expired":
        day = _day(evidence.get("expiry"))
        when = f" on {day}" if day else ""
        return {
            "reasons": [f"The contract expired{when}, so this alert has ended"],
            "others": [],
            "basis": None,
        }
    if evidence.get("message_kind") == "position_closed":
        return {
            "reasons": ["The position was closed, so this alert has ended"], "others": [], "basis": None,
        }
    reasons, others = [], []
    watch = evidence.get("watch") if isinstance(evidence.get("watch"), dict) else None
    for key, seen in evidence.items():
        condition = _parse_key(str(key)) if isinstance(seen, dict) else None
        fact = _fact(condition, seen, evidence) if condition is not None else None
        if fact is None:
            continue
        if fact["met"]:
            reasons.append(fact["text"])
        else:
            others.append(
                f"{_capital(describe_condition(condition, watch))} was not met"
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
        strike = str((watch or {}).get("series") or "").partition(":")[2]
        if strike:
            basis += f", at the {_number(float(strike))} strike"
        opened_from = evidence.get("opened_from_close")
        if reasons and isinstance(opened_from, (int, float)):
            basis = f"First price seen that day, against the previous close of {_number(opened_from)}"
    return {"reasons": reasons, "others": others, "basis": basis}

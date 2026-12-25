"""Pure condition evaluation for alert rules: state in -> state out.

Semantics (spec v2 §4 F3, §5; plan "Shared contract"):

- Level ops (``gt gte lt lte``): ``matched`` from current operand values,
  never ``fired``.
- ``crosses_above`` / ``crosses_below``: ``fired`` iff a previous value exists
  in the same epoch and ``prev < level and cur >= level`` (mirrored below).
  First observation of an epoch initializes without firing. After evaluation,
  the condition's ``prev`` holds the current value. A right operand that is not
  a literal moves between observations, so its previous value is kept as
  ``prev_level`` and each side is compared with its own time:
  ``prev <= prev_level and cur > level``.
- ``within``: level between ``lo`` and ``hi`` inclusive; ``fired`` on the
  outside->inside transition. Range bounds come from the right operand:
  ``value`` is ``lo`` and ``params["hi"]`` is ``hi``.
- ``rises_pct`` / ``falls_pct``: compared against the condition's stored
  ``baseline``, captured on the first observation of an epoch (with
  ``baseline_ts``) and never re-derived while present. ``fired`` on the
  below->at-or-above threshold transition. Completed candles (``final``)
  compare with the previous completed bar instead.
- ``breaks_prev_high`` / ``breaks_prev_low``: the level comes from the right
  operand — either a ``value`` literal or a context-resolved previous-day
  field (``{kind: "field", name: "prev_day_high"|"prev_day_low"}``, resolved
  numerically from the ``context`` mapping). Fires when the current value
  crosses strictly across it; the ``prev_day_*_broken`` guard prevents
  refiring while beyond the level, and resets only when the value returns to
  the other side.
- Unknown operand value (missing field / absent literal / unsupported
  ``indicator`` kind / missing ``context`` entry) => ``matched=None``
  (unknown propagates), ``fired=False``. An incomplete final candle breaks
  the chain for a cross or candle percentage. Other state is preserved.
- An observation whose ``epoch_id`` differs from the one recorded in state
  re-initializes epoch-scoped keys and never fires on that observation. The
  runtime normally passes a fresh state per epoch; this is a second line of
  defense.

State shape (pinned):

- Top level carries ``epoch_id`` plus a ``conds`` mapping keyed by the
  canonical condition key ``f"{op}:{left_key}:{right_key}"`` where
  ``left_key``/``right_key`` are ``field:<name>``, ``value:<num>`` or
  ``indicator:<name>:<params-json>``. Each condition reads and writes ONLY
  its own ``state["conds"][cond_key]`` sub-dict, so a multi-condition stage
  can never clobber another condition's ``prev``/``baseline``/guard state.
- Each sub-dict also carries the ``epoch_id`` it was last evaluated with:
  epoch-scoped keys are cleared per condition when that condition sees a
  new epoch, independent of evaluation order within a stage.
- ``evidence`` is partitioned the same way: ``evidence[cond_key]`` holds the
  values observed for that condition alone.

State values are JSON-serializable (floats, bools, ISO-8601 strings) so they
can be persisted in evaluation checkpoints.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Optional, Sequence

from backend.alerts.types import Condition, Operand, Stage
from backend.workflows import registry

__all__ = [
    "Observation", "PredicateResult", "evaluate_condition", "evaluate_stage",
    "state_at_previous_close", "with_extremes",
]

# Feature-stage ids referenced by operand kind "indicator" with name set to
# a stage id ("stage:" prefix disambiguates from inline indicator functions).
_STAGE_REF_PREFIX = "stage:"

_OBSERVATION_FIELDS = ("ltp", "open", "high", "low", "close", "volume")

# Previous-day levels resolved from the caller-supplied context mapping.
_CONTEXT_FIELDS = ("prev_day_high", "prev_day_low")

_EXTREME_FIELDS = ("fall_from_high", "fall_from_high_pct", "rise_from_low", "rise_from_low_pct")

# Epoch-scoped state keys: cleared when an observation opens a new epoch.
# These live inside each condition's own sub-dict.
_EPOCH_KEYS = (
    "prev",
    "prev_level",
    "prev_ts",
    "baseline",
    "baseline_ts",
    "within",
    "pct_matched",
    "prev_day_high_seen",
    "prev_day_high_broken",
    "prev_day_low_seen",
    "prev_day_low_broken",
    "hyst_matched",
    # Phase 4 F10 advanced-condition state lives under its own key and is
    # cleared with the rest of the epoch.
    "advanced_stage",
)

_LEVEL_OPS = ("gt", "gte", "lt", "lte")
_CROSS_OPS = ("crosses_above", "crosses_below")
_PCT_OPS = ("rises_pct", "falls_pct")
_BREAK_OPS = ("breaks_prev_high", "breaks_prev_low")


@dataclass(frozen=True)
class Observation:
    ts: datetime            # event time, UTC
    epoch_id: str
    ltp: Optional[float] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    close: Optional[float] = None
    volume: Optional[float] = None
    final: bool = False     # True only for completed candles
    # LTP freshness (Phase 6 6A.0): the RECEIVE-time facts a tick carries. They
    # are separate from ``ts`` on purpose — ``ts`` is the exchange's event time,
    # and a frozen snapshot re-published by the market runtime has a stale
    # ``ts`` with a fresh ``received_at``, so only the comparison between the
    # two can tell "live" from "frozen". Absent for candles and for synthetic
    # observations, in which case no receipt-based freshness claim is made.
    received_at: Optional[datetime] = None
    last_trade_time: Optional[datetime] = None
    # The previous session's close as the exchange sends it with each tick.
    prev_close: Optional[float] = None
    # What a calculated value currently describes, such as one strike.
    series: Optional[str] = None
    # Highest and lowest value since the alert was switched on.
    peak: Optional[float] = None
    trough: Optional[float] = None


@dataclass(frozen=True)
class PredicateResult:
    matched: Optional[bool]      # None = unknown (missing operand data)
    fired: bool                  # a transition/crossing fired on this observation
    evidence: dict               # {cond_key: {"ltp": 3002.5, "level": 3000, ...}}
    state: dict                  # new persistent state ({conds: {cond_key: {...}}})


def feature_operand_id(operand: Operand) -> Optional[str]:
    """Canonical feature key for an inline indicator operand.

    Matches the identity used by the feature engine: ``function:params_json:
    source`` plus an optional ``@offset`` suffix. Stage references (name
    starting with ``stage:``) resolve by that stage id directly.
    """
    if operand is None or operand.kind != "indicator":
        return None
    if operand.name and operand.name.startswith(_STAGE_REF_PREFIX):
        return operand.name
    if not operand.name:
        return None  # expression operands are evaluated structurally
    source = operand.source or "close"
    base = registry.feature_feature_id(operand.name, operand.params or {}, source)
    return f"{base}@{operand.offset}" if operand.offset else base


def _resolve_arithmetic(operand: Operand, resolve) -> Optional[float]:
    """Evaluate a bounded arithmetic operand with unknown propagation."""
    op_name = next(
        (k for k in (operand.params or {}) if k in registry.ARITHMETIC_OPS), None
    )
    if op_name is None:
        return None
    args = operand.params[op_name]
    if not isinstance(args, list) or len(args) != registry.ARITHMETIC_OPS[op_name]["arity"]:
        return None
    from backend.workflows.compiler import _coerce_expression_arg

    values = []
    for arg in args:
        child = _coerce_expression_arg(arg)
        value = resolve(child)
        if value is None:
            return None  # unknown propagates through arithmetic
        values.append(value)
    a, b = values
    if op_name == "add":
        return a + b
    if op_name == "subtract":
        return a - b
    if op_name == "multiply":
        return a * b
    # divide: zero/invalid denominator is unknown, never an error (E-26)
    if abs(b) < 1e-12:
        return None
    return a / b


def _operand_key(operand: Operand) -> str:
    """Canonical key fragment for one operand."""
    if operand is None:
        return "value:None"
    if operand.kind == "field":
        return f"field:{operand.name}"
    if operand.kind == "value":
        return f"value:{operand.value}"
    params_json = json.dumps(operand.params or {}, sort_keys=True, separators=(",", ":"))
    return f"indicator:{operand.name}:{params_json}"


def cond_key(cond: Condition) -> str:
    """Canonical identity of a condition: ``op:left_key:right_key``."""
    return f"{cond.op}:{_operand_key(cond.left)}:{_operand_key(cond.right)}"


def pair_operand_id(operand: Operand) -> str:
    """Canonical identity of a cross-instrument pair operand (Phase 4 F10).

    Identity covers the computation, both legs, the lookback and the skew
    tolerance, so two textually different operands resolving to the same
    computation share one context entry, and any change to period/legs is a
    different pair (the value is compared over a different window).
    """
    params = dict(operand.params or {})
    parts = [str(operand.name or "")]
    for key in ("instrument", "reference", "field", "lookback", "max_skew_bars"):
        if params.get(key) is not None:
            parts.append(f"{key}={params[key]}")
    return "pair:" + ":".join(parts)


def _resolve_pair_operand(
    operand: Operand,
    obs: Observation,
    context: Optional[dict],
) -> Optional[float]:
    """Resolve a cross-instrument pair value from the caller-supplied context.

    The runtime reads each leg's completed bars and puts the computed value in
    ``context["pairs"][pair_operand_id(operand)]`` together with a reason when
    it is unavailable (misaligned, stale, missing, insufficient history,
    zero denominator). Unknown propagates: a pair that cannot be computed
    never matches and never fires.
    """
    if not context:
        return None
    pairs = context.get("pairs")
    if not isinstance(pairs, dict):
        return None
    entry = pairs.get(pair_operand_id(operand))
    if entry is None:
        return None
    value = entry.get("value") if isinstance(entry, dict) else entry
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)




def _resolve_operand(
    operand: Operand,
    obs: Observation,
    context: Optional[dict] = None,
    features: Optional[dict] = None,
) -> Optional[float]:
    """Resolve an operand to a float, or None when unknown."""
    if operand is None:
        return None
    if operand.kind == "value":
        return operand.value
    if operand.kind == "pair":
        return _resolve_pair_operand(operand, obs, context)
    if operand.kind == "field":
        if operand.name in _OBSERVATION_FIELDS:
            value = getattr(obs, operand.name)
            if value is not None:
                return value
            # Layered snapshot fallback: a filter stage on an upstream
            # timeframe resolves its bar fields from the feature engine's
            # latest COMPLETED bar of that timeframe (never a forming candle).
            if features:
                snapshot_value = features.get(f"field:{operand.name}")
                if isinstance(snapshot_value, (int, float)) and not isinstance(snapshot_value, bool):
                    return float(snapshot_value)
            return None
        if operand.name == "change_pct" and getattr(obs, "prev_close", None):
            return None if obs.ltp is None else (obs.ltp - obs.prev_close) / obs.prev_close * 100.0
        if operand.name in _EXTREME_FIELDS:
            return _from_extreme(operand.name, obs)
        if operand.name in _CONTEXT_FIELDS and context:
            value = context.get(operand.name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
        if isinstance(operand.name, str) and operand.name.startswith(("fundamentals.", "option.", "event.")):
            # Latest fundamentals or option snapshot, resolved from context; absent
            # data is unknown, never false.
            if context:
                value = context.get(operand.name)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return float(value)
            return None
        if isinstance(operand.name, str) and operand.name.startswith("external."):
            # Phase 4 F10: value from a registered external producer. Absent,
            # expired, late, future or revoked inputs resolve to unknown, never
            # to a signal — the loader records the reason for evidence/health.
            if context:
                value = context.get(operand.name)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return float(value)
            return None
        if features:
            # Computed-field fallback (screener stored-data fields such as
            # change_pct/turnover are delivered through the features map).
            value = features.get(f"field:{operand.name}")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
        return None  # unknown field / missing context entry
    # indicator operand: stage reference or inline feature / expression
    if operand.name and operand.name.startswith(_STAGE_REF_PREFIX):
        if features and operand.name in features:
            value = features[operand.name]
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
        return None
    if operand.name:
        feature_id = feature_operand_id(operand)
        if feature_id and features and feature_id in features:
            value = features[feature_id]
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
        return None  # feature value not available for this event
    return _resolve_arithmetic(
        operand,
        lambda child: _resolve_operand(child, obs, context, features),
    )


def _from_extreme(name: str, obs: Observation) -> Optional[float]:
    """Distance of the live value from its high or low, as points or a percent."""
    start = obs.peak if name.startswith("fall") else obs.trough
    if start is None or obs.ltp is None:
        return None
    moved = start - obs.ltp if name.startswith("fall") else obs.ltp - start
    if not name.endswith("_pct"):
        return moved
    return moved / start * 100.0 if start > 0 else None


def with_extremes(stage: Stage, obs: Observation, state: dict, since: str) -> tuple:
    """``(observation, state)`` carrying the high and low the rule asks about.

    They start again when the alert is switched on again and when the watched
    value becomes something else.
    """
    conditions = (*stage.conditions, *stage.any_conditions, *stage.not_conditions)
    if obs.ltp is None or not any(
        side.kind == "field" and side.name in _EXTREME_FIELDS
        for cond in conditions for side in (cond.left, cond.right)
    ):
        return obs, state
    seen = state.get("extremes") or {}
    if (seen.get("since"), seen.get("series")) != (since, obs.series):
        seen = {}
    peak = max(obs.ltp, seen.get("peak", obs.ltp))
    trough = min(obs.ltp, seen.get("trough", obs.ltp))
    kept = {"since": since, "series": obs.series, "peak": peak, "trough": trough}
    return replace(obs, peak=peak, trough=trough), {**state, "extremes": kept}


def _left_key(operand: Operand) -> str:
    if operand.kind == "field" and operand.name:
        return operand.name
    return "value"


def _unknown(state: dict) -> PredicateResult:
    return PredicateResult(matched=None, fired=False, evidence={}, state=dict(state))


def _iso_ts(ts: datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc).isoformat()


def _begin_observation(state: dict, key: str, obs: Observation) -> dict:
    """Copy the condition's sub-state, clearing epoch-scoped keys on epoch change.

    The epoch marker lives INSIDE the condition's own sub-dict, so the epoch
    change is detected per condition even when a stage chains one condition's
    output state into the next (which re-stamps the top-level epoch id).
    """
    conds = state.get("conds")
    raw = conds.get(key) if isinstance(conds, dict) else None
    sub = dict(raw) if isinstance(raw, dict) else {}
    prev_epoch = sub.get("epoch_id")
    if prev_epoch is not None and prev_epoch != obs.epoch_id:
        for epoch_key in _EPOCH_KEYS:
            sub.pop(epoch_key, None)
    return sub


def _commit_substate(state: dict, key: str, sub: dict, obs: Observation) -> dict:
    """Return a new top-level state with this condition's sub-dict written."""
    sub["epoch_id"] = obs.epoch_id
    out = dict(state)
    conds = dict(out.get("conds") or {})
    conds[key] = sub
    out["conds"] = conds
    out["epoch_id"] = obs.epoch_id
    return out


def _compare(op: str, cur: float, level: float) -> bool:
    if op == "gt":
        return cur > level
    if op == "gte":
        return cur >= level
    if op == "lt":
        return cur < level
    return cur <= level  # lte


def _evaluate_level_op(cond, obs, sub, context, features):
    level = _resolve_operand(cond.right, obs, context, features)
    if level is None:
        return None
    cur = _resolve_operand(cond.left, obs, context, features)
    if cur is None:
        # Left operand unavailable is unknown (state unchanged by the caller).
        return None
    matched = _compare(cond.op, cur, level)
    evidence = {_left_key(cond.left): cur, "level": level}
    hysteresis = getattr(cond, "hysteresis", None)
    if hysteresis is not None:
        matched = _apply_hysteresis(cond, sub, cur, level, matched)
        evidence["hysteresis_release"] = hysteresis.release
    return matched, False, evidence, sub


def _apply_hysteresis(cond, sub, cur: float, level: float, matched: bool) -> bool:
    """Explicit condition hysteresis (Phase 4 F10).

    Once matched, the condition stays matched until the value passes back
    beyond the release level, which buffers boundary oscillation. ``matched``
    is the raw comparison for this observation; the release bound was
    validated against the constant threshold at compile time, and an
    inconsistent bound that somehow reaches evaluation is treated as unknown
    rather than producing a sticky wrong answer.
    """
    release = cond.hysteresis.release
    if cond.op in ("gt", "gte"):
        if not release < level:
            return matched
        was_matched = bool(sub.get("hyst_matched"))
        now_matched = matched or (was_matched and cur > release)
    else:
        if not release > level:
            return matched
        was_matched = bool(sub.get("hyst_matched"))
        now_matched = matched or (was_matched and cur < release)
    sub["hyst_matched"] = now_matched
    return now_matched


def _crossed(
    is_above: bool, prev: float, prev_level: float, cur: float, level: float, *, touch: bool
) -> bool:
    """Whether the value moved across the level between two observations.

    ``touch`` is the literal-level rule (E-11): reaching the level counts.
    """
    if not is_above:
        prev, prev_level, cur, level = -prev, -prev_level, -cur, -level
    if touch:
        return prev < prev_level and cur >= level
    return prev <= prev_level and cur > level


def _pct_change(prev: float, cur: float) -> Optional[float]:
    """Signed percentage move between two bars; unknown from a zero base."""
    if prev == 0:
        return None
    return (cur - prev) / abs(prev) * 100.0


def _evaluate_cross_op(cond, obs, sub, context, features):
    level = _resolve_operand(cond.right, obs, context, features)
    if level is None:
        return None
    cur = _resolve_operand(cond.left, obs, context, features)
    is_above = cond.op == "crosses_above"
    fixed = cond.right.kind == "value"
    prev = sub.get("prev")
    prev_level = level if fixed else sub.get("prev_level")
    evidence = {_left_key(cond.left): cur, "level": level, "prev_ltp": prev}
    sub["prev"] = cur
    if fixed:
        matched = cur >= level if is_above else cur <= level
    else:
        matched = cur > level if is_above else cur < level
        sub["prev_level"] = level
        evidence["prev_level"] = prev_level
    if prev is None or prev_level is None:
        # First observation of the epoch (or state saved before prev_level
        # existed): initialize without firing.
        return matched, False, evidence, sub
    fired = _crossed(is_above, prev, prev_level, cur, level, touch=fixed)
    return matched, fired, evidence, sub


def _evaluate_within(cond, obs, sub, context, features):
    right = cond.right
    lo = right.value if right.value is not None else right.params.get("lo")
    hi = right.params.get("hi")
    if lo is None or hi is None:
        return None
    cur = _resolve_operand(cond.left, obs, context, features)
    matched = lo <= cur <= hi
    was_inside = sub.get("within")
    fired = was_inside is False and matched
    sub["within"] = matched
    evidence = {_left_key(cond.left): cur, "lo": lo, "hi": hi}
    return matched, fired, evidence, sub


def _evaluate_pct_op(cond, obs, sub, context, features):
    threshold = _resolve_operand(cond.right, obs, context, features)
    if threshold is None:
        return None
    cur = _resolve_operand(cond.left, obs, context, features)
    if obs.final:
        # Candle rule: measured against the previous completed bar.
        baseline, baseline_ts = sub.get("prev"), sub.get("prev_ts")
        sub["prev"], sub["prev_ts"] = cur, _iso_ts(obs.ts)
        pct = None if baseline is None else _pct_change(baseline, cur)
    else:
        baseline = sub.get("baseline")
        if baseline is None:
            if cur == 0:
                return None  # cannot anchor a percentage at zero
            sub["baseline"] = cur
            sub["baseline_ts"] = _iso_ts(obs.ts)
            baseline = cur
        baseline_ts = sub.get("baseline_ts")
        pct = (cur - baseline) / baseline * 100.0
    is_rise = cond.op == "rises_pct"
    matched = pct is not None and (pct >= threshold if is_rise else pct <= -threshold)
    fired = sub.get("pct_matched") is False and matched
    sub["pct_matched"] = matched
    evidence = {
        _left_key(cond.left): cur,
        "baseline": baseline,
        "baseline_ts": baseline_ts,
        "pct": pct,
        "threshold": threshold,
    }
    return matched, fired, evidence, sub


def _evaluate_break_op(cond, obs, sub, context, features):
    level = _resolve_operand(cond.right, obs, context, features)
    if level is None:
        return None
    cur = _resolve_operand(cond.left, obs, context, features)
    is_high = cond.op == "breaks_prev_high"
    seen_key = "prev_day_high_seen" if is_high else "prev_day_low_seen"
    broken_key = "prev_day_high_broken" if is_high else "prev_day_low_broken"
    seen = sub.get(seen_key, False)
    broken = sub.get(broken_key, False)
    matched = cur > level if is_high else cur < level
    fired = bool(seen) and matched and not broken
    if matched:
        sub[broken_key] = True
    elif (cur < level) if is_high else (cur > level):
        sub[broken_key] = False  # back to the other side: re-arm the break
    sub[seen_key] = True
    evidence = {_left_key(cond.left): cur, "level": level}
    return matched, fired, evidence, sub


_OP_EVALUATORS = {
    "level": _evaluate_level_op,
    "cross": _evaluate_cross_op,
    "within": _evaluate_within,
    "pct": _evaluate_pct_op,
    "break": _evaluate_break_op,
}


def _op_family(op: str) -> Optional[str]:
    if op in _LEVEL_OPS:
        return "level"
    if op in _CROSS_OPS:
        return "cross"
    if op == "within":
        return "within"
    if op in _PCT_OPS:
        return "pct"
    if op in _BREAK_OPS:
        return "break"
    return None


def evaluate_condition(
    cond: Condition,
    obs: Observation,
    state: dict,
    context: Optional[dict] = None,
    features: Optional[dict] = None,
) -> PredicateResult:
    """Evaluate one condition against an observation with explicit state.

    The condition reads and writes ONLY ``state["conds"][cond_key]``; the
    rest of the state is passed through untouched.
    """
    key = cond_key(cond)
    family = _op_family(cond.op)
    evaluator = _OP_EVALUATORS.get(family) if family else None
    if evaluator is None:
        return _unknown(state)  # unknown operator -> unknown (compiler rejects earlier)
    sub = _begin_observation(state, key, obs)
    outcome = None
    if _resolve_operand(cond.left, obs, context, features) is not None:
        outcome = evaluator(cond, obs, sub, context, features)
    if outcome is None:
        if obs.final and family in ("cross", "pct") and "prev" in sub:
            # Do not bridge a missing close or indicator with an older value.
            for field in ("prev", "prev_level", "prev_ts", "pct_matched"):
                sub.pop(field, None)
            return _unknown(_commit_substate(state, key, sub, obs))
        return _unknown(state)
    matched, fired, cond_evidence, new_sub = outcome
    return PredicateResult(
        matched,
        fired,
        {key: cond_evidence},
        _commit_substate(state, key, new_sub, obs),
    )


def _known_at_previous_close(cond: Condition) -> bool:
    """Whether both sides of a condition have a value at the previous close."""
    left, right = cond.left, cond.right
    if left.kind != "field" or left.name not in ("ltp", "change_pct"):
        return False
    if _op_family(cond.op) not in ("level", "cross", "within", "break"):
        return False
    return right.kind == "value" or (
        right.kind == "field" and right.name in _CONTEXT_FIELDS and left.name == "ltp"
    )


def state_at_previous_close(
    stage: Stage, obs: Observation, state: dict, context: Optional[dict] = None
) -> Optional[dict]:
    """The rule's state as of the previous close, for the first tick of a day.

    The market is shut overnight, so the previous close and the first price of
    the day are neighbours: a price that opens past a level has crossed it.
    Both values come from the exchange with the tick. None means this rule or
    this tick cannot say where things stood, and the day starts without a
    comparison as before.
    """
    if stage.clock != "ltp" or not obs.prev_close or stage.sequence is not None:
        return None
    if stage.breadth is not None or (stage.consecutive_bars or 1) > 1:
        return None
    conditions = (*stage.conditions, *stage.any_conditions, *stage.not_conditions)
    if not conditions or not all(map(_known_at_previous_close, conditions)):
        return None
    start = {key: value for key, value in state.items() if key != "conds"}
    return evaluate_stage(stage, replace(obs, ltp=obs.prev_close), start, context).state


def _combine_all(matched_list):
    """Three-valued AND: False dominates, then unknown, else True."""
    if any(m is False for m in matched_list):
        return False
    if any(m is None for m in matched_list):
        return None
    return all(m is True for m in matched_list)


def _combine_any(matched_list):
    """Three-valued OR: True dominates, then unknown, else False."""
    if any(m is True for m in matched_list):
        return True
    if any(m is None for m in matched_list):
        return None
    return False


def _combine_not(matched_list):
    """Three-valued "none of these": one match refutes it, then unknown."""
    matched = _combine_any(matched_list)
    return None if matched is None else not matched


def _combine_at_least(matched_list, count):
    """Three-valued "at least ``count`` of these"."""
    if sum(m is True for m in matched_list) >= count:
        return True
    return None if sum(m is not False for m in matched_list) >= count else False


def _evaluate_groups(
    groups,
    obs: Observation,
    working: dict,
    context: Optional[dict],
    features: Optional[dict],
) -> tuple:
    """Evaluate a list of 3VL condition groups against one observation.

    ``groups`` is a sequence of ``(kind, conditions)`` pairs where kind is
    ``all``/``any``/``not``. Returns ``(matched, any_fired, evidence, state)``
    with the same unknown propagation as the stage-level groups: unknown AND
    true = unknown, unknown OR true = true, NOT unknown = unknown.
    """
    evidence: dict = {}
    matched_list = []
    any_fired = False
    for kind, conditions in groups:
        results = []
        for cond in conditions:
            result = evaluate_condition(cond, obs, working, context, features)
            results.append(result)
            working = result.state
            evidence.update(result.evidence)  # keys are cond keys: no clobbering
        flags = [r.matched for r in results]
        if any(r.fired for r in results if r.matched is not None):
            any_fired = True
        if kind == "all":
            matched_list.append(_combine_all(flags))
        elif kind == "any":
            matched_list.append(_combine_any(flags))
        else:
            matched_list.append(_combine_not(flags))
    return _combine_all(matched_list), any_fired, evidence, working




# ---------------------------------------------------------------------------
# stored-data scans
# ---------------------------------------------------------------------------

# Ops that describe an event between two bars rather than a held level.
_EVENT_FAMILIES = ("cross", "pct", "break")


@dataclass(frozen=True)
class ScanPoint:
    """One completed bar with only the values that were known at that bar."""

    obs: Observation
    context: dict
    features: dict


def scan_depth(stage: Stage) -> int:
    """How many trailing bars a scan needs to decide this stage."""
    conditions = (*stage.conditions, *stage.any_conditions, *stage.not_conditions)
    reach = max((_span(cond) + int(_op_family(cond.op) in _EVENT_FAMILIES) for cond in conditions), default=1)
    return (stage.consecutive_bars or 1) - 1 + reach


def _span(cond: Condition) -> int:
    return cond.within_bars or cond.for_bars or 1


def _scan_span(cond: Condition, points: Sequence[ScanPoint], index: int) -> tuple:
    """Match one condition at ``index`` with its "within" or "in a row" span.

    Returns the result and the bar that decided it, newest first."""
    flags = []
    for at in range(index, index - _span(cond), -1):
        flag = _scan_condition(cond, points[at], points[at - 1] if at else None) if at >= 0 else None
        if cond.within_bars and flag is True:
            return True, at
        if not cond.within_bars and flag is False:
            return False, at
        flags.append(flag)
    return (_combine_any(flags) if cond.within_bars else _combine_all(flags)), index


def scan_checks(stage: Stage, points: Sequence[ScanPoint]) -> list:
    """Each condition on the newest bar: ``(group, condition, met, value, level, point)``."""
    rows = []
    for group in ("conditions", "any_conditions", "not_conditions"):
        for cond in getattr(stage, group):
            met, at = _scan_span(cond, points, len(points) - 1)
            point = points[at]
            rows.append((group, cond, met, _scan_value(cond.left, point), _scan_value(cond.right, point), point))
    return rows


def _scan_value(operand: Operand, point: Optional[ScanPoint]) -> Optional[float]:
    if point is None:
        return None
    value = _resolve_operand(operand, point.obs, point.context, point.features)
    return value if value is not None and math.isfinite(value) else None


def _scan_condition(
    cond: Condition, point: ScanPoint, previous: Optional[ScanPoint]
) -> Optional[bool]:
    """Match one condition on ``point``; event ops must happen on that bar."""
    family = _op_family(cond.op)
    if family not in _EVENT_FAMILIES:
        return evaluate_condition(cond, point.obs, {}, point.context, point.features).matched
    cur = _scan_value(cond.left, point)
    level = _scan_value(cond.right, point)
    prev = _scan_value(cond.left, previous)
    if cur is None or level is None or prev is None:
        return None
    if family == "pct":
        pct = _pct_change(prev, cur)
        if pct is None:
            return None
        return pct >= level if cond.op == "rises_pct" else pct <= -level
    fixed = cond.right.kind == "value"
    prev_level: Optional[float] = level
    # A previous-day level is one level for the whole current bar; any other
    # non-literal operand has its own value on the previous bar.
    if not fixed and not (family == "break" and cond.right.name in _CONTEXT_FIELDS):
        prev_level = _scan_value(cond.right, previous)
        if prev_level is None:
            return None
    return _crossed(
        cond.op in ("crosses_above", "breaks_prev_high"),
        prev, prev_level, cur, level,
        touch=fixed and family == "cross",
    )


def evaluate_scan_stage(stage: Stage, points: Sequence[ScanPoint]) -> Optional[bool]:
    """Whether the stage matches on the newest of ``points`` (oldest first).

    A scan has no checkpoint, so events are derived from the bars themselves.
    ``consecutive_bars`` requires every one of the last N bars to match. Bars
    that are not available are unknown, never a match.
    """
    if not points or stage.sequence is not None:
        return None  # sequences need replayed state, which a scan does not have
    flags = []
    for index in range(len(points) - 1, len(points) - 1 - (stage.consecutive_bars or 1), -1):
        if index < 0:
            flags.append(None)
            break

        def _flags(conditions):
            return [_scan_span(cond, points, index)[0] for cond in conditions]

        groups = [_combine_all(_flags(stage.conditions))]
        if stage.any_conditions:
            groups.append(_combine_at_least(_flags(stage.any_conditions), stage.any_at_least or 1))
        if stage.not_conditions:
            groups.append(_combine_not(_flags(stage.not_conditions)))
        flags.append(_combine_all(groups))
    return _combine_all(flags)


def _spec_group_pairs(groups) -> list:
    """A sequence/breadth ``ConditionGroup`` tuple as ``(kind, conditions)``."""
    return [(group.kind, group.conditions) for group in groups]


def _advanced_state(state: dict, stage_id: str, obs: Observation) -> dict:
    """Copy a stage's advanced-condition sub-state, resetting on epoch change."""
    store = state.get("stage_advanced")
    raw = store.get(stage_id) if isinstance(store, dict) else None
    sub = dict(raw) if isinstance(raw, dict) else {}
    prev_epoch = sub.get("epoch_id")
    if prev_epoch is not None and prev_epoch != obs.epoch_id:
        return {}
    return sub


def _commit_advanced_state(state: dict, stage_id: str, sub: dict, obs: Observation) -> dict:
    sub["epoch_id"] = obs.epoch_id
    out = dict(state)
    store = dict(out.get("stage_advanced") or {})
    store[stage_id] = sub
    out["stage_advanced"] = store
    return out


def _apply_consecutive_bars(
    required: int, matched: Optional[bool], sub: dict, evidence: dict
) -> tuple:
    """N consecutive completed bars where the stage's conditions hold.

    Unknown is NOT true (spec §5.3), so an unknown bar resets the streak — a
    data gap must never extend a streak. Fires once, on the bar that reaches
    ``required``; further bars keep the condition matched without re-firing,
    exactly like a level predicate that was already true.
    """
    previous = int(sub.get("streak") or 0)
    streak = previous + 1 if matched is True else 0
    sub["streak"] = streak
    fired = streak >= required and previous < required
    evidence["consecutive_bars"] = required
    evidence["consecutive_count"] = streak
    return (streak >= required), fired, sub


def _apply_sequence(
    stage: Stage,
    obs: Observation,
    sub: dict,
    context: Optional[dict],
    features: Optional[dict],
    working: dict,
) -> tuple:
    """Bounded A-then-B sequence (Phase 4 F10).

    ``A`` arms on a completed bar; ``B`` may only complete on a bar STRICTLY
    AFTER the arming bar, so one observation can never satisfy both legs.
    Bounds are independent and both are enforced when both are supplied:
    ``within_bars`` counts completed bars consumed since arming (the arming
    bar itself is 0) and ``within`` compares ELAPSED EVENT TIME, so no
    exchange calendar is consulted and feed-driven segments stay honest.
    Unknown bars consume the bar bound but do not invalidate an armed
    sequence. Firing disarms, so the next A observable can start a new one.
    """
    sequence = stage.sequence
    armed = bool(sub.get("armed"))
    bars = int(sub.get("bars_since_arm") or 0)
    armed_ts = sub.get("armed_ts_epoch")

    evidence: dict = {"sequence_within_bars": sequence.within_bars,
                      "sequence_within_s": sequence.within_s}

    # 1. Expire an armed sequence whose bound has already elapsed.
    if armed:
        if sequence.within_bars is not None and bars + 1 > sequence.within_bars:
            armed = False
        if (
            armed
            and sequence.within_s is not None
            and armed_ts is not None
            and (obs.ts.timestamp() - float(armed_ts)) > sequence.within_s
        ):
            armed = False
        if not armed:
            sub.pop("armed", None)
            sub.pop("armed_ts_epoch", None)
            sub.pop("bars_since_arm", None)
            evidence["sequence_expired"] = True

    current = dict(working)
    if armed:
        bars += 1
        sub["bars_since_arm"] = bars
        second_matched, _second_fired, second_evidence, current = _evaluate_groups(
            _spec_group_pairs(sequence.then), obs, current, context, features
        )
        evidence.update(second_evidence)
        evidence["sequence_bars_elapsed"] = bars
        if second_matched is True:
            # Completed: disarm so a later A can arm a fresh sequence.
            sub.pop("armed", None)
            sub.pop("armed_ts_epoch", None)
            sub.pop("bars_since_arm", None)
            return True, True, sub, current
        # Not yet: the pullback leg simply has not happened on this bar, so the
        # sequence keeps waiting until its bound expires. A bounded A-then-B
        # describes "B within the window", not "B on the very next bar", and
        # an unknown bar consumes the bound without invalidating the sequence.
        return False, False, sub, current

    first_matched, _first_fired, first_evidence, current = _evaluate_groups(
        _spec_group_pairs(sequence.first), obs, current, context, features
    )
    evidence.update(first_evidence)
    if first_matched is True:
        sub["armed"] = True
        sub["armed_ts_epoch"] = obs.ts.timestamp()
        sub["armed_bar_ts"] = _iso_ts(obs.ts)
        sub["bars_since_arm"] = 0
        evidence["sequence_armed"] = _iso_ts(obs.ts)
    return False, False, sub, current


def evaluate_stage(
    stage: Stage,
    obs: Observation,
    state: dict,
    context: Optional[dict] = None,
    features: Optional[dict] = None,
) -> PredicateResult:
    """Combine the stage's condition groups with three-valued logic.

    ``all`` groups AND, ``any`` groups OR, ``not`` groups negate; unknown
    propagates (unknown AND true = unknown, NOT unknown = unknown) and a rule
    with any unknown group result never fires. Every condition is partitioned
    by its canonical key, so evaluating one condition can never leak its
    updated state into another condition's ``prev``/``baseline``/guard keys.

    Phase 4 F10 stage-level machines (``consecutive_bars``, ``sequence``)
    replace the stage's own ``fired`` signal: their state lives under
    ``state["stage_advanced"][stage.id]``, is epoch-scoped, and is returned in
    the same ``PredicateResult.state`` so it rides the existing checkpoint and
    publication transaction.
    """
    working = dict(state)
    evidence: dict = {}
    group_matched = []
    any_fired = False

    def _run(group):
        nonlocal working, any_fired
        results = []
        for cond in group:
            result = evaluate_condition(cond, obs, working, context, features)
            results.append(result)
            working = result.state
            evidence.update(result.evidence)  # keys are cond keys: no clobbering
        matched_list = [r.matched for r in results]
        fired_here = any(r.fired for r in results if r.matched is not None)
        any_fired = any_fired or fired_here
        return matched_list

    group_matched.append(_combine_all(_run(stage.conditions)))
    if stage.any_conditions:
        group_matched.append(_combine_any(_run(stage.any_conditions)))
    if stage.not_conditions:
        group_matched.append(_combine_not(_run(stage.not_conditions)))

    matched = _combine_all(group_matched)

    # Advanced machines run BEFORE the unknown short-circuit: an unknown bar
    # must still advance their state (it resets an N-consecutive streak and
    # consumes a sequence's bar bound), which an early return would skip.
    if stage.consecutive_bars is not None:
        sub = _advanced_state(working, stage.id, obs)
        matched, fired, sub = _apply_consecutive_bars(
            stage.consecutive_bars, matched, sub, evidence
        )
        working = _commit_advanced_state(working, stage.id, sub, obs)
        return PredicateResult(matched, fired, evidence, working)

    if stage.sequence is not None:
        sub = _advanced_state(working, stage.id, obs)
        matched, fired, sub, working = _apply_sequence(
            stage, obs, sub, context, features, working
        )
        working = _commit_advanced_state(working, stage.id, sub, obs)
        return PredicateResult(matched, fired, evidence, working)

    if matched is None:
        return PredicateResult(matched=None, fired=False, evidence=evidence, state=working)

    fired = bool(matched) and any_fired
    return PredicateResult(matched, fired, evidence, working)

"""Phase 1 capability registry plus units/warmup metadata.

The compiler is the primary consumer: it validates documents against these
sets so that definitions needing unavailable capabilities fail validation
instead of being partially interpreted. Keep this module dependency-free.
"""

from __future__ import annotations

import json
from typing import Mapping

from backend.workflows.watch import WATCH_EXCHANGES

# Phase 1 operators. "kind" describes evaluation semantics:
#   level    — matched from current values only
#   crossing — needs two valid observations in one continuous epoch
#   range    — entry into a band around a level
#   pct      — percentage move vs a captured baseline
#   break_   — break of a prior structural level
OPERATORS: Mapping[str, dict] = {
    "gt": {"kind": "level"},
    "gte": {"kind": "level"},
    "lt": {"kind": "level"},
    "lte": {"kind": "level"},
    "crosses_above": {"kind": "crossing"},
    "crosses_below": {"kind": "crossing"},
    "within": {"kind": "range", "params": ["tolerance"]},
    "rises_pct": {"kind": "pct"},
    "falls_pct": {"kind": "pct"},
    "breaks_prev_high": {"kind": "break_"},
    "breaks_prev_low": {"kind": "break_"},
}

# Phase 1 fields. "unit" documents expected units; "warmup_bars" is the
# completed-candle history the field needs (0 = none).
FIELDS: Mapping[str, dict] = {
    "ltp": {"unit": "price", "warmup_bars": 0},
    "open": {"unit": "price", "warmup_bars": 1},
    "high": {"unit": "price", "warmup_bars": 1},
    "low": {"unit": "price", "warmup_bars": 1},
    "close": {"unit": "price", "warmup_bars": 1},
    "volume": {"unit": "quantity", "warmup_bars": 1},
    # Context-resolved at evaluation time from the runtime-supplied session
    # context (previous trading day's levels), not from the observation bar.
    "prev_day_high": {"unit": "price", "warmup_bars": 0, "context_resolved": True},
    "prev_day_low": {"unit": "price", "warmup_bars": 0, "context_resolved": True},
    # Screener-only stored-data fields (Phase 3): computed by the screener
    # pipeline from the latest completed daily candles — % change vs the
    # previous close and traded turnover (close x volume). Rejected for
    # regular alert documents, which have no stored-scan data path.
    "weekly_change_pct": {"unit": "percent", "warmup_bars": 10, "screener_only": True},
    # An alert may also watch it, but only on the live price: it is then the
    # move from the previous close that the exchange sends with each tick.
    "change_pct": {"unit": "percent", "warmup_bars": 2, "screener_only": True, "alert_clock": "ltp"},
    # How far the live value is from the highest or lowest it has been since the
    # alert was switched on.
    "fall_from_high": {"unit": "price", "warmup_bars": 0, "live_only": True},
    "fall_from_high_pct": {"unit": "percent", "warmup_bars": 0, "live_only": True},
    "rise_from_low": {"unit": "price", "warmup_bars": 0, "live_only": True},
    "rise_from_low_pct": {"unit": "percent", "warmup_bars": 0, "live_only": True},
    "turnover": {"unit": "currency_volume", "warmup_bars": 1, "screener_only": True},
}

CLOCKS: Mapping[str, dict] = {
    "ltp": {"latency": "seconds"},
    "candle_close": {"latency": "one_bar"},
}

# Authoring-time aliases: fundamentals_refresh normalizes to candle_close.
# There is no dedicated fundamentals stream; fundamentals conditions ride the
# declared candle clock and read the latest stored snapshot.
CLOCK_ALIASES: Mapping[str, str] = {
    "fundamentals_refresh": "candle_close",
}

CLOCK_METADATA: Mapping[str, dict] = {
    "ltp": {
        "latency": "seconds",
        "source": "market:ticks pub/sub (live LTP)",
    },
    "candle_close": {
        "latency": "one_bar",
        "source": "completed candles (redis completions + postgres continuity)",
        "note": (
            "fundamentals.* conditions evaluate on this clock too, reading "
            "the latest stored fundamentals snapshot (fundamentals_refresh "
            "is an alias, not a separate stream)"
        ),
    },
}

# registry field name -> public.fundamentals_features column
FUNDAMENTALS_COLUMN_MAP: Mapping[str, str] = {
    "fundamentals.quarterly_revenue_yoy_pct": "quarterly_revenue_yoy_pct",
    "fundamentals.latest_roce_pct": "latest_roce_pct",
    "fundamentals.pe_ratio": "stock_pe",
    "fundamentals.market_cap": "market_cap_cr",
    "fundamentals.quarterly_profit_yoy_pct": "quarterly_profit_yoy_pct",
    "fundamentals.latest_roe_pct": "latest_roe_pct",
    "fundamentals.dividend_yield_pct": "dividend_yield_pct",
    "fundamentals.promoter_holding_pct": "promoter_holding_pct",
    "fundamentals.promoter_holding_change_1y_pct": "promoter_holding_change_1y_pct",
    "fundamentals.fii_holding_change_1y_pct": "fii_holding_change_1y_pct",
    "fundamentals.fii_holding_pct": "fii_holding_pct",
    "fundamentals.dii_holding_pct": "dii_holding_pct",
    "fundamentals.dii_holding_change_1y_pct": "dii_holding_change_1y_pct",
}


# Worked out from the stored balance sheet instead of read from one column.
FUNDAMENTALS_CALCULATED: frozenset[str] = frozenset({"fundamentals.debt_to_equity"})

# Option contracts as the five-minute archive recorded them. The last four say
# something about the whole chain and are the same for every contract.
OPTION_FIELDS: Mapping[str, dict] = {
    "option.premium": {"unit": "price"},
    "option.premium_change_pct": {"unit": "percent"},
    "option.oi": {"unit": "quantity"},
    "option.oi_change_pct": {"unit": "percent"},
    "option.iv": {"unit": "percent"},
    "option.iv_change": {"unit": "points"},
    "option.from_spot_pct": {"unit": "percent"},
    "option.spread_pct": {"unit": "percent"},
    "option.pcr": {"unit": "ratio", "chain": True},
    "option.atm_iv": {"unit": "percent", "chain": True},
    "option.straddle_pct": {"unit": "percent", "chain": True},
    "option.iv_rank": {"unit": "percent", "chain": True},
}


# Days from the scan to a date the company has announced: 0 is that day itself.
# None announced counts as NO_EVENT days, so "within 5 days" is false for it.
EVENT_FIELDS: Mapping[str, dict] = {
    "event.days_to_results": {"unit": "days"},
    "event.days_to_dividend": {"unit": "days"},
    "event.days_to_split_or_bonus": {"unit": "days"},
}
NO_EVENT = 999.0


def operand_uses_fundamentals(operand: object, depth: int = 0, prefix: str = "fundamentals.") -> bool:
    """True when an operand (descending arithmetic trees) references a
    ``fundamentals.*`` field, or a field of another ``prefix``."""
    if operand is None or depth > 6:
        return False
    if getattr(operand, "kind", None) == "field":
        name = getattr(operand, "name", None)
        return isinstance(name, str) and name.startswith(prefix)
    if getattr(operand, "kind", None) == "indicator":
        from backend.workflows.compiler import _coerce_expression_arg

        for value in (getattr(operand, "params", None) or {}).values():
            if not isinstance(value, list):
                continue
            for arg in value:
                if operand_uses_fundamentals(_coerce_expression_arg(arg), depth + 1, prefix):
                    return True
    return False


def stage_uses_previous_day(stage: object) -> bool:
    """True when a condition reads the previous day's high or low."""
    sequence = getattr(stage, "sequence", None)
    breadth = getattr(stage, "breadth", None)
    groups = [
        getattr(stage, "conditions", ()),
        getattr(stage, "any_conditions", ()),
        getattr(stage, "not_conditions", ()),
        *(group.conditions for group in getattr(sequence, "first", ()) or ()),
        *(group.conditions for group in getattr(sequence, "then", ()) or ()),
        *(group.conditions for group in getattr(breadth, "condition", ()) or ()),
    ]
    return any(
        "prev_day_" in repr(operand)
        for group in groups
        for cond in group
        for operand in (cond.left, cond.right)
    )


def stage_uses_fundamentals(stage: object, prefix: str = "fundamentals.") -> bool:
    """True when any condition of the stage can reference fundamentals."""
    for group in (
        getattr(stage, "conditions", ()),
        getattr(stage, "any_conditions", ()),
        getattr(stage, "not_conditions", ()),
    ):
        for cond in group:
            if operand_uses_fundamentals(getattr(cond, "left", None), prefix=prefix) or (
                operand_uses_fundamentals(getattr(cond, "right", None), prefix=prefix)
            ):
                return True
    return False

TRIGGERS: Mapping[str, dict] = {
    "once": {"max_fires": 1},
    "on_transition": {"max_fires": None},
    "once_per_session": {"max_fires": 1, "window": "session"},
    "reminder": {"max_fires": None, "requires": ["reminder_interval_s"]},
}

# Supported candle timeframes (Kite interval names).
TIMEFRAMES: frozenset[str] = frozenset(
    {"minute", "3minute", "5minute", "10minute", "15minute", "30minute", "60minute", "day"}
)

# Calendar/session implementations wired by the Phase 1 runtime. New names
# must be added with a real provider; the compiler rejects unknown settings.
SESSION_EXCHANGES: Mapping[str, frozenset[str]] = {
    # NSE and BSE shares, indices, futures and options keep the same hours and
    # holidays, so one policy (and one verified calendar) covers them.
    "nse_equity": frozenset({"NSE", "BSE", "NFO", "BFO", *WATCH_EXCHANGES}),
    "mcx_commodity": frozenset({"MCX"}),
    "currency": frozenset({"CDS", "BCD"}),
}
SESSIONS: frozenset[str] = frozenset(SESSION_EXCHANGES)

# ---------------------------------------------------------------------------
# Phase 2: shared feature functions (F8). "params" names required/allowed
# parameters with bounds; "inputs" names the bar fields the function needs.
# Numerics live in backend/alerts/features.py and match SDK fixtures.
# ---------------------------------------------------------------------------
_OHLC = ("open", "high", "low", "close")
_HLC = ("high", "low", "close")
_BARS = (2, 500)


def _rule(group: str, title: str, label: str, inputs: tuple, *, history=None, settles=False, **extra) -> dict:
    """One rule a person can pick.

    ``title`` names it in a list. ``label`` names it with its settings filled in:
    ``{period}`` is "20 days" and ``{size}`` is "20-day". ``history(params)`` is
    the fewest candles that give a value. ``settles`` marks averages that start
    from a rough first value and need more history than that to be accurate.
    ``states`` words the values of a shape, and then the rule is a yes or no.
    """
    return {"params": {}, "inputs": inputs, "group": group, "title": title, "label": label,
            "history": history or (lambda p: int(p.get("period", 1))), "settles": settles, **extra}


def _after(extra: int):
    return lambda p: int(p.get("period", 1)) + extra


FEATURE_FUNCTIONS: Mapping[str, dict] = {
    # -- price
    "change_over": _rule("Price", "Change over some days", "change over {period}", ("close",),
                         params={"period": (1, 480)}, defaults={"period": 5}, unit="percent", history=_after(1)),
    "gap": _rule("Price", "Gap at the open", "opening gap", ("open", "close"), unit="percent", history=lambda p: 2),
    "below_high": _rule("Price", "Distance below the high", "distance below the {size} high", ("high", "close"),
                        params={"period": (2, 480)}, defaults={"period": 252}, unit="percent"),
    "above_low": _rule("Price", "Distance above the low", "distance above the {size} low", ("low", "close"),
                       params={"period": (2, 480)}, defaults={"period": 252}, unit="percent"),
    # -- breakout levels: the current candle is left out, so price can pass them
    "highest": _rule("Breakout", "High of earlier days", "previous {size} high", ("high",),
                     params={"period": (1, 480)}, defaults={"period": 20}, unit="price", history=_after(1)),
    "lowest": _rule("Breakout", "Low of earlier days", "previous {size} low", ("low",),
                    params={"period": (1, 480)}, defaults={"period": 20}, unit="price", history=_after(1)),
    "week_high": _rule("Breakout", "Last week's high", "last week's high", ("high",), unit="price", history=lambda p: 11, daily_only=True),
    "week_low": _rule("Breakout", "Last week's low", "last week's low", ("low",), unit="price", history=lambda p: 11, daily_only=True),
    "opening_high": _rule("Breakout", "High of the first minutes", "high of the first {minutes} minutes", ("high",),
                          params={"minutes": (5, 120)}, defaults={"minutes": 15}, unit="price", intraday_only=True),
    "opening_low": _rule("Breakout", "Low of the first minutes", "low of the first {minutes} minutes", ("low",),
                         params={"minutes": (5, 120)}, defaults={"minutes": 15}, unit="price", intraday_only=True),
    # -- trend
    "sma": _rule("Trend", "Simple average (SMA)", "SMA {n}", ("close",), params={"period": _BARS}, unit="price"),
    "ema": _rule("Trend", "Exponential average (EMA)", "EMA {n}", ("close",), params={"period": _BARS},
                 unit="price", settles=True),
    "wma": _rule("Trend", "Weighted average (WMA)", "WMA {n}", ("close",), params={"period": _BARS}, unit="price"),
    "average_slope": _rule("Trend", "Slope of the average", "change of the SMA {n} over {over}", ("close",),
                           params={"period": _BARS, "over": (1, 100)}, defaults={"period": 50, "over": 10},
                           unit="percent", history=lambda p: int(p["period"]) + int(p["over"])),
    "adx": _rule("Trend", "Trend strength (ADX)", "ADX {n}", _HLC, params={"period": (2, 100)},
                 defaults={"period": 14}, history=lambda p: 2 * int(p["period"]) - 1, settles=True),
    "plus_di": _rule("Trend", "Upward pressure (+DI)", "+DI {n}", _HLC, params={"period": (2, 100)},
                     defaults={"period": 14}, settles=True),
    "minus_di": _rule("Trend", "Downward pressure (−DI)", "−DI {n}", _HLC, params={"period": (2, 100)},
                      defaults={"period": 14}, settles=True),
    "macd": _rule(
        "Trend", "MACD", "MACD {fast}/{slow}/{signal}", ("close",),
        params={"fast": (2, 200), "slow": (3, 400), "signal": (2, 200)},
        defaults={"fast": 12, "slow": 26, "signal": 9},
        outputs=("macd", "signal", "hist"),
        output_labels={"macd": "line", "signal": "signal line", "hist": "histogram"},
        history=lambda p: int(p["slow"]) + int(p["signal"]) - 1, settles=True,
    ),
    "supertrend": _rule(
        "Trend", "Supertrend", "Supertrend {n}/{multiplier}", _HLC,
        params={"period": _BARS, "multiplier": (0.5, 20.0)},
        defaults={"period": 10, "multiplier": 3.0},
        outputs=("value", "direction"),
        output_labels={"value": "line", "direction": "direction"},
        output_states={"direction": {1: "Supertrend {n}/{multiplier} points up", -1: "Supertrend {n}/{multiplier} points down"}},
        settles=True,
    ),
    "structure": _rule(
        "Trend", "Higher highs or lower lows", "price structure over {period}", ("high", "low"),
        params={"period": (2, 200)}, defaults={"period": 20}, history=lambda p: 2 * int(p["period"]),
        states={1: "higher high and higher low than the {period} before", -1: "lower high and lower low than the {period} before"},
    ),
    # -- momentum
    "rsi": _rule("Momentum", "RSI", "RSI {n}", ("close",), params={"period": _BARS}, defaults={"period": 14}, history=_after(1), settles=True),
    "stochastic": _rule(
        "Momentum", "Stochastic", "Stochastic {n}/{smooth}", _HLC,
        params={"period": (2, 200), "smooth": (1, 50)}, defaults={"period": 14, "smooth": 3},
        outputs=("k", "d"), output_labels={"k": "%K", "d": "%D"},
        history=lambda p: int(p["period"]) + int(p["smooth"]) - 1,
    ),
    "rsi_divergence": _rule(
        "Momentum", "RSI divergence", "RSI {n} divergence over {over}", _HLC,
        params={"period": (2, 100), "over": (6, 100)}, defaults={"period": 14, "over": 20},
        history=lambda p: int(p["period"]) + int(p["over"]), settles=True,
        states={1: "price made a lower low but RSI {n} did not, within {over}",
                -1: "price made a higher high but RSI {n} did not, within {over}"},
    ),
    # -- volatility
    "atr": _rule("Volatility", "Average range (ATR)", "ATR {n}", _HLC, params={"period": _BARS}, defaults={"period": 14}, unit="price", settles=True),
    "atr_percent": _rule("Volatility", "Average range, % of price", "ATR {n} as % of price", _HLC,
                         params={"period": _BARS}, defaults={"period": 14}, unit="percent", settles=True),
    "bollinger": _rule(
        "Volatility", "Bollinger band", "Bollinger {n}/{num_std}", ("close",),
        params={"period": _BARS, "num_std": (0.1, 10.0)},
        defaults={"period": 20, "num_std": 2.0},
        outputs=("mid", "upper", "lower"),
        output_labels={"mid": "middle band", "upper": "upper band", "lower": "lower band"},
        unit="price",
    ),
    "bollinger_width": _rule("Volatility", "Bollinger band width", "Bollinger {n}/{num_std} width", ("close",),
                             params={"period": _BARS, "num_std": (0.1, 10.0)}, defaults={"period": 20, "num_std": 2.0},
                             unit="percent"),
    "squeeze": _rule("Volatility", "Squeeze", "squeeze {n}", _HLC, params={"period": _BARS}, defaults={"period": 20},
                     states={1: "Bollinger {n} is inside Keltner {n} (squeeze)"}, settles=True),
    "narrow_range": _rule("Volatility", "Narrowest range (NR7)", "narrow range {n}", ("high", "low"),
                          params={"period": (2, 100)}, defaults={"period": 7},
                          states={1: "narrowest range of the last {period}"}),
    "inside_bar": _rule("Volatility", "Inside bar", "inside bar", ("high", "low"), history=lambda p: 2,
                        states={1: "range is inside the previous candle"}),
    # -- volume
    "volume_surge": _rule("Volume", "Volume against its average", "volume against its previous {size} average", ("volume",),
                          params={"period": _BARS}, defaults={"period": 20}, unit="times", history=_after(1)),
    "volume_sma": _rule("Volume", "Average volume", "{size} average volume", ("volume",), params={"period": _BARS}, unit="shares"),
    "volume_ratio": _rule("Volume", "Volume ratio", "volume ratio {n}", ("volume",),
                          params={"period": _BARS, "offset": (0, 100)}, defaults={"offset": 0}, unit="times",
                          history=lambda p: int(p["period"]) + int(p.get("offset", 0)), listed=False),
    "average_turnover": _rule("Volume", "Average money traded", "{size} average turnover", ("close", "volume"),
                              params={"period": _BARS}, defaults={"period": 20}, unit="rupees"),
    "vwap_session": _rule("Volume", "VWAP of the day", "VWAP", ("high", "low", "close", "volume"), unit="price", listed=False),
    "vwap_over": _rule("Volume", "Average price by volume (VWAP)", "{size} VWAP", (*_HLC, "volume"),
                       params={"period": _BARS}, defaults={"period": 20}, unit="price"),
    # The exchange publishes a day's delivery that night, so a scan at the close
    # can only know the day before. Every bar follows that, also in past results.
    "delivery": _rule("Volume", "Delivery % of the day before", "delivery % of the day before", ("volume",),
                      unit="percent", history=lambda p: 2, scan_only=True),
    "delivery_average": _rule("Volume", "Average delivery %", "average delivery % of the {period} before", ("volume",),
                              params={"period": (2, 60)}, defaults={"period": 20}, unit="percent", history=_after(1), scan_only=True),
    "obv_change": _rule("Volume", "Buying against selling volume (OBV)", "OBV change over {period}", ("close", "volume"),
                        params={"period": _BARS}, defaults={"period": 20}, unit="percent", history=_after(1)),
    # -- candle shapes
    "engulfing": _rule("Candles", "Engulfing candle", "engulfing candle", ("open", "close"), history=lambda p: 2,
                       states={1: "bullish engulfing candle", -1: "bearish engulfing candle"}),
    "hammer": _rule("Candles", "Hammer or shooting star", "hammer", _OHLC,
                    states={1: "hammer candle", -1: "shooting star candle"}),
    "doji": _rule("Candles", "Doji", "doji", _OHLC, states={1: "doji candle"}),
    "close_position": _rule("Candles", "Close within the day's range", "close within the candle's range", _HLC, unit="percent"),
    # -- strength: compared with other stocks, so only a scan has them
    "vs_nifty": _rule("Strength", "Return minus NIFTY 50", "return minus NIFTY 50 over {period}", ("close",),
                      params={"period": (1, 480)}, defaults={"period": 63}, unit="percent", history=_after(1), scan_only=True),
    "vs_sector": _rule("Strength", "Return minus its sector", "return minus its sector's average over {period}", ("close",),
                       params={"period": (1, 480)}, defaults={"period": 63}, unit="percent", history=_after(1), scan_only=True),
    "strength_rank": _rule("Strength", "Strength rank in this list", "strength rank over {period}", ("close",),
                           params={"period": (1, 480)}, defaults={"period": 126}, history=_after(1), scan_only=True),
}

# Candles a scan can read during the day, after its daily rules.
SCAN_TIMEFRAMES: Mapping[str, str] = {"60minute": "1 hour", "15minute": "15 min", "5minute": "5 min"}

# A scan can read finished weekly or monthly candles, joined from daily ones.
CANDLE_SIZES: Mapping[str, dict] = {
    "week": {"bars": 5, "word": "week", "adjective": "weekly"},
    "month": {"bars": 23, "word": "month", "adjective": "monthly"},
}
# Daily sessions a scan may look back. The verified exchange calendar starts in
# January 2025, and a scan never reads across days it cannot verify.
MAX_SCAN_BARS = 480
# Completed candles the alert worker keeps for each instrument and candle size.
MAX_KEPT_BARS = 400


def feature_params(name: str, params: Mapping[str, object] | None) -> dict:
    """Settings with the defaults filled in, without ``output`` and ``candles``."""
    spec = FEATURE_FUNCTIONS[name]
    given = {k: v for k, v in (params or {}).items() if k in spec["params"]}
    return {**spec.get("defaults", {}), **given}


def feature_history(name: str, params: Mapping[str, object] | None, offset: int = 0) -> tuple[int, int]:
    """Daily candles for a first value, and for an accurate one."""
    spec = FEATURE_FUNCTIONS[name]
    least = max(1, int(spec["history"](feature_params(name, params)))) + int(offset or 0)
    wanted = 4 * least if spec["settles"] else least
    size = CANDLE_SIZES.get(str((params or {}).get("candles") or ""))
    if size:  # one more, because the first may be incomplete
        least, wanted = (size["bars"] * (count + 1) for count in (least, wanted))
    return least, wanted


def feature_states(name: str, params: Mapping[str, object] | None) -> dict:
    """What 1 and -1 mean, when this value is a yes-or-no shape."""
    spec = FEATURE_FUNCTIONS.get(name) or {}
    output = str((params or {}).get("output") or "")
    return dict(spec.get("states") or (spec.get("output_states") or {}).get(output) or {})


def feature_text(
    name: str, params: Mapping[str, object] | None, template: str | None = None, *, candle: str = "day",
) -> str:
    """``previous 20-day high``, ``weekly RSI 14``: a rule named with its settings.

    ``candle`` is what one bar is called when no longer candle was asked for."""
    spec = FEATURE_FUNCTIONS[name]
    values = feature_params(name, params)
    size = CANDLE_SIZES.get(str((params or {}).get("candles") or ""))
    word = size["word"] if size else candle

    def count(key: str) -> str:
        number = values.get(key)
        return f"{number:g} {word}{'' if number == 1 else 's'}" if isinstance(number, (int, float)) else ""

    period = values.get("period")
    plain = {key: f"{value:g}" if isinstance(value, (int, float)) else str(value) for key, value in values.items()}
    text = (template or spec["label"]).format_map({
        **plain, "n": plain.get("period", ""), "period": count("period"), "over": count("over"),
        "size": f"{period:g}-{word}" if isinstance(period, (int, float)) else "",
    })
    output = str((params or {}).get("output") or "")
    if template is None and output:
        text += f" {(spec.get('output_labels') or {}).get(output, output)}"
    # "20-week high" says its candle already; "RSI 14" does not.
    used = template or spec["label"]
    return f"{size['adjective']} {text}" if size and not any(k in used for k in ("{size}", "{period}")) else text


# Bounded arithmetic operators for layered operands (spec F8): bounded depth
# and width; division by zero/unknown denominators is unknown, never an error.
ARITHMETIC_OPS: Mapping[str, dict] = {
    "add": {"arity": 2},
    "subtract": {"arity": 2},
    "multiply": {"arity": 2},
    "divide": {"arity": 2},
}
MAX_ARITHMETIC_DEPTH = 3
MAX_CONDITIONS_PER_GROUP = 32
MAX_FEATURE_STAGES = 8
MAX_INPUT_CHAIN_DEPTH = 8

# ---------------------------------------------------------------------------
# Phase 4 F10: advanced conditions. Stage types, bounded advanced-condition
# limits, cross-instrument pair computations and their freshness rules. The
# compiler validates against these maps and /capabilities is derived from the
# same source, so validation and discovery can never disagree.
# ---------------------------------------------------------------------------
STAGE_TYPES: Mapping[str, dict] = {
    "signal": {"requires_conditions": True},
    "filter": {"requires_conditions": True},
    "feature": {"requires_conditions": False},
    "breadth": {"requires_conditions": False, "requires_breadth": True},
}

# Seconds per timeframe — used for pair freshness bounds and (documented)
# bar/time equivalence. Values are the Kite interval names' nominal length.
TIMEFRAME_SECONDS: Mapping[str, int] = {
    "minute": 60,
    "3minute": 180,
    "5minute": 300,
    "10minute": 600,
    "15minute": 900,
    "30minute": 1800,
    "60minute": 3600,
    "day": 86400,
}

# Cross-instrument operand kinds (F10 relative strength / pair ratios).
# ``fields`` lists the bar fields each computation reads; both legs must read
# the SAME store on the same timeframe, so basis compatibility is structural.
PAIR_COMPUTATIONS: Mapping[str, dict] = {
    "pair_ratio": {
        "fields": ("close",),
        "requires": ("instrument", "reference"),
        "optional": ("field",),
        "formula": "close_A(bar) / close_B(bar) on the same completed bar",
        "unknown_reasons": (
            "pair_misaligned", "pair_stale", "pair_missing",
            "pair_zero_denominator",
        ),
    },
    "relative_strength": {
        "fields": ("close",),
        "requires": ("instrument", "reference", "lookback"),
        "optional": ("max_skew_bars",),
        "formula": (
            "((close_A(bar)/close_A(anchor)) - (close_B(bar)/close_B(anchor))) * 100 "
            "where anchor = bar - lookback bars on the stage timeframe; both legs "
            "must have a completed bar at BOTH endpoints"
        ),
        "unknown_reasons": (
            "pair_misaligned", "pair_lookback_misaligned", "pair_stale",
            "pair_missing", "pair_insufficient_history", "pair_zero_denominator",
        ),
    },
}

PAIR_LOOKBACK_BOUNDS = (1, 500)
PAIR_MAX_SKEW_BARS = 2  # 0 = exact head alignment (default)

# Advanced-condition bounds.
MAX_CONSECUTIVE_BARS = 50
MIN_CONSECUTIVE_BARS = 1
MAX_CONDITION_BARS = 60  # "within the last N" and "for N in a row" of one scan rule
MAX_SEQUENCE_WITHIN_BARS = 500
MIN_SEQUENCE_WITHIN_BARS = 1
MAX_SEQUENCE_WITHIN_S = 30 * 24 * 3600
MAX_BREADTH_INSTRUMENTS = 1000
MIN_BREADTH_INSTRUMENTS = 2
MAX_BREADTH_WINDOW_S = 24 * 3600
MIN_BREADTH_WINDOW_S = 60

# Breadth modes. ``simultaneous`` is reserved in the schema but NOT
# implemented: "K symbols on the same bar" has its own alignment and
# partial-bar semantics and is deferred rather than half-specified.
BREADTH_MODES: Mapping[str, dict] = {
    "triggers_within": {"implemented": True},
    "simultaneous": {"implemented": False},
}

# Per-session cap bounds and the only supported reset boundary. Any value
# implying exchange market hours is rejected rather than silently applying
# NSE hours to feed-driven segments (MCX/currency have no session calendar).
MAX_PER_SESSION = 1000
MIN_PER_SESSION = 1
SESSION_CAP_RESETS: frozenset[str] = frozenset({"session"})

# Operators that may carry explicit hysteresis (level predicates on a
# CONSTANT threshold only — dynamic release operands are not implemented).
HYSTERESIS_OPS: frozenset[str] = frozenset({"gt", "gte", "lt", "lte"})

# Fundamentals observation fields (latest snapshot with acquisition metadata).
# Values are carried as context; replay never treats them as historical truth.
FUNDAMENTALS_FIELDS: frozenset[str] = frozenset(FUNDAMENTALS_COLUMN_MAP) | FUNDAMENTALS_CALCULATED

CAPABILITIES: Mapping[str, object] = {
    "operators": OPERATORS,
    "fields": FIELDS,
    "clocks": CLOCKS,
    "triggers": TRIGGERS,
    "timeframes": TIMEFRAMES,
    "sessions": SESSIONS,
    "features": FEATURE_FUNCTIONS,
    "arithmetic": ARITHMETIC_OPS,
    # Phase 4 F10
    "stage_types": STAGE_TYPES,
    "pairs": PAIR_COMPUTATIONS,
    "breadth_modes": BREADTH_MODES,
    "limits": {
        "max_consecutive_bars": MAX_CONSECUTIVE_BARS,
        "max_sequence_within_bars": MAX_SEQUENCE_WITHIN_BARS,
        "max_breadth_instruments": MAX_BREADTH_INSTRUMENTS,
        "max_breadth_window_s": MAX_BREADTH_WINDOW_S,
        "max_per_session": MAX_PER_SESSION,
        "max_arithmetic_depth": MAX_ARITHMETIC_DEPTH,
    },
}


def is_option_scan(document: object) -> bool:
    """True when a scan lists option contracts from the archive, not stocks."""
    screener = getattr(document, "screener", None)
    if screener is None:
        return False
    rank = getattr(screener, "rank", None)
    return bool(rank and operand_uses_fundamentals(rank.by, prefix="option.")) or any(
        stage_uses_fundamentals(stage, "option.") for stage in document.stages  # type: ignore[attr-defined]
    )


def uses_events(document: object) -> bool:
    """True when a scan compares or ranks by an announced company date."""
    rank = getattr(getattr(document, "screener", None), "rank", None)
    return bool(rank and operand_uses_fundamentals(rank.by, prefix="event.")) or any(
        stage_uses_fundamentals(stage, "event.") for stage in document.stages  # type: ignore[attr-defined]
    )


def is_known_stage_type(name: object) -> bool:
    return isinstance(name, str) and name in STAGE_TYPES


def is_known_breadth_mode(name: object) -> bool:
    return isinstance(name, str) and name in BREADTH_MODES


def is_implemented_breadth_mode(name: object) -> bool:
    return bool(BREADTH_MODES.get(str(name), {}).get("implemented"))




def timeframe_seconds(name: object) -> int:
    """Nominal length of a supported timeframe in seconds (0 when unknown)."""
    return int(TIMEFRAME_SECONDS.get(str(name), 0))


def is_known_feature_function(name: object) -> bool:
    return isinstance(name, str) and name in FEATURE_FUNCTIONS




def feature_feature_id(function: str, params: Mapping[str, object], source_field: str) -> str:
    """Canonical feature identity (function + sorted params + source field).

    The calc version lives in backend.alerts.features.CALC_VERSION and the
    timeframe/instrument are engine-side scope, so they are not repeated in
    the per-document id.
    """
    canonical = json.dumps(dict(params), sort_keys=True, separators=(",", ":"), default=str)
    return f"{function}:{canonical}:{source_field}"


def is_known_operator(name: object) -> bool:
    return isinstance(name, str) and name in OPERATORS


def is_known_field(name: object) -> bool:
    return isinstance(name, str) and name in FIELDS


def is_context_field(name: object) -> bool:
    return is_known_field(name) and bool(FIELDS[name].get("context_resolved"))


def is_known_clock(name: object) -> bool:
    return isinstance(name, str) and name in CLOCKS


def is_known_trigger(name: object) -> bool:
    return isinstance(name, str) and name in TRIGGERS


def is_supported_timeframe(name: object) -> bool:
    return isinstance(name, str) and name in TIMEFRAMES


def is_supported_session(name: object) -> bool:
    return isinstance(name, str) and name in SESSIONS


def session_accepts_exchange(session: object, exchange: object) -> bool:
    """Return whether a workflow session is valid for an instrument venue."""
    if not isinstance(session, str) or not isinstance(exchange, str):
        return False
    return exchange.upper() in SESSION_EXCHANGES.get(session, frozenset())


# External producer references (Phase 4 F10): ``external.<producer>.<field>``.
# The producer is registered at runtime through the signals API, so the
# compiler validates the SHAPE (a resolvable producer/field pair) rather than
# the existence of a row it cannot see; an absent, expired, late or revoked
# producer resolves to unknown at evaluation, never to a signal.
EXTERNAL_REFERENCE_PATTERN = r"^external\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_]+$"
EXTERNAL_NAMESPACE = "external"


def is_external_field(name: object) -> bool:
    """True for a well-formed ``external.<producer>.<field>`` reference."""
    import re

    return isinstance(name, str) and re.match(EXTERNAL_REFERENCE_PATTERN, name) is not None


def is_namespaced_field(name: object) -> bool:
    """True for dotted names that belong to a capability domain
    (e.g. ``fundamentals.latest_roce_pct``, ``external.myproducer.score``).
    Unknown domains are reported as ``unknown_capability`` rather than
    ``unknown_field``."""
    return isinstance(name, str) and "." in name

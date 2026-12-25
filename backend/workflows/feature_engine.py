"""Shared feature engine: compute identical dependencies once per event (F8).

The engine keeps ONE bounded bar window per (instrument, timeframe) and one
declared-feature table per window. Every completed candle updates the window
(corrections replace the bar at the same timestamp) and each declared feature
is computed EXACTLY ONCE per event; dependent rules fan out from the cached
result. Rule-specific trigger state stays in the evaluation checkpoints —
the engine is stateless with respect to alerts.

Feature identity (must match backend.alerts.predicates.feature_operand_id):

    "<function>:<canonical params json>:<source field>[@<offset>]"

Values are None (= unknown) when history is insufficient or a denominator is
invalid — missing data never manufactures a signal (E-15/E-26).
"""

from __future__ import annotations

import logging
import math
import threading
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from backend.alerts import features as feature_functions, rule_features
from backend.alerts.predicates import Observation
from backend.workflows import registry

logger = logging.getLogger(__name__)

__all__ = [
    "FeatureSpec",
    "FeatureEngine",
    "feature_series",
    "required_history",
    "series_value",
    "DEFAULT_MAX_WINDOW",
    "DEFAULT_MAX_WINDOWS",
    "DEFAULT_MAX_SPECS_PER_WINDOW",
]

DEFAULT_MAX_WINDOW = registry.MAX_KEPT_BARS  # bounded warmup/computation window per feature
DEFAULT_MAX_WINDOWS = 4096  # bounded instrument/timeframe entries per worker
DEFAULT_MAX_SPECS_PER_WINDOW = 512

# Multi-output functions and their default output key.
_MULTI_OUTPUT = {
    "macd": ("macd", "signal", "hist"),
    "bollinger": ("mid", "upper", "lower"),
    "supertrend": ("value", "direction"),
    "stochastic": ("k", "d"),
}


@dataclass(frozen=True)
class FeatureSpec:
    """One declared feature dependency."""

    function: str
    params: dict
    source: str = "close"
    offset: int = 0
    output: Optional[str] = None  # for multi-output functions

    def __hash__(self) -> int:  # params dict is canonicalized via the id
        return hash(self.feature_id)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FeatureSpec) and self.feature_id == other.feature_id

    @property
    def feature_id(self) -> str:
        base = feature_functions_feature_id(self.function, self.params, self.source)
        return f"{base}@{self.offset}" if self.offset else base


def feature_functions_feature_id(function: str, params: dict, source: str) -> str:
    import json

    canonical = json.dumps(params or {}, sort_keys=True, separators=(",", ":"), default=str)
    return f"{function}:{canonical}:{source}"




class _Window:
    """Deduplicated bounded bar window (corrections replace by timestamp)."""

    def __init__(self, max_window: int) -> None:
        self._by_ts: "OrderedDict[Any, dict]" = OrderedDict()
        self._order: deque = deque()
        self._max = max_window

    def upsert(self, bar: dict) -> None:
        ts = bar["ts"]
        if ts in self._by_ts:
            self._by_ts[ts] = bar  # correction of a known bar
            return
        self._by_ts[ts] = bar
        self._order.append(ts)
        while len(self._order) > self._max:
            oldest = self._order.popleft()
            self._by_ts.pop(oldest, None)

    def bars(self) -> list[dict]:
        return [self._by_ts[ts] for ts in self._order]


class FeatureEngine:
    """Compute declared features once per market event, fan out to rules."""

    def __init__(
        self,
        *,
        max_window: int = DEFAULT_MAX_WINDOW,
        max_windows: int = DEFAULT_MAX_WINDOWS,
        max_specs_per_window: int = DEFAULT_MAX_SPECS_PER_WINDOW,
    ) -> None:
        self._max_window = max(50, int(max_window))
        self._max_windows = max(1, int(max_windows))
        self._max_specs_per_window = max(1, int(max_specs_per_window))
        self._lock = threading.Lock()
        self._windows: Dict[Tuple[str, str], _Window] = {}
        self._specs: Dict[Tuple[str, str], "OrderedDict[str, FeatureSpec]"] = {}
        self._latest: Dict[Tuple[str, str], Dict[str, Optional[float]]] = {}
        self._window_lru: "OrderedDict[Tuple[str, str], None]" = OrderedDict()

    def _touch(self, window_key: Tuple[str, str]) -> None:
        self._window_lru[window_key] = None
        self._window_lru.move_to_end(window_key)
        while len(self._window_lru) > self._max_windows:
            oldest, _ = self._window_lru.popitem(last=False)
            self._windows.pop(oldest, None)
            self._specs.pop(oldest, None)
            self._latest.pop(oldest, None)

    # -- declaration -------------------------------------------------------

    def declare(self, instrument_key: str, timeframe: str, spec: FeatureSpec) -> None:
        """Register a feature dependency (idempotent per feature id)."""
        window_key = (instrument_key, timeframe)
        with self._lock:
            self._touch(window_key)
            self._specs.setdefault(window_key, OrderedDict())
            self._specs[window_key][spec.feature_id] = spec
            self._specs[window_key].move_to_end(spec.feature_id)
            while len(self._specs[window_key]) > self._max_specs_per_window:
                self._specs[window_key].popitem(last=False)

    def declared_timeframes(self, instrument_key: str) -> Tuple[str, ...]:
        with self._lock:
            return tuple(
                timeframe
                for (key, timeframe) in self._specs
                if key == instrument_key
            )

    def release(self, instrument_key: str, timeframe: Optional[str] = None) -> None:
        """Drop windows/specs/cached values for an instrument (or one of its
        timeframes). Called when a binding is retired/replaced so a removed
        instrument cannot leak memory or serve stale values."""
        with self._lock:
            doomed = [
                window_key
                for window_key in list(self._windows)
                if window_key[0] == instrument_key
                and (timeframe is None or window_key[1] == timeframe)
            ]
            for window_key in doomed:
                self._windows.pop(window_key, None)
                self._specs.pop(window_key, None)
                self._latest.pop(window_key, None)
                self._window_lru.pop(window_key, None)


    # -- warmup --------------------------------------------------------------

    def warm(self, instrument_key: str, timeframe: str, candle_history) -> int:
        """Preload the bounded window from durable completed candles.

        Silent by contract: warming never emits; it only gives the indicator
        windows enough completed history for the first live event.
        """
        window_key = (instrument_key, timeframe)
        with self._lock:
            self._touch(window_key)
            window = self._windows.setdefault(window_key, _Window(self._max_window))
        if len(window.bars()) >= self._max_window:
            return 0
        try:
            bars = candle_history.recent_bars(instrument_key, timeframe, self._max_window)
        except Exception:
            logger.warning(
                "feature warmup history read failed for %s/%s",
                instrument_key, timeframe, exc_info=True,
            )
            return 0
        for bar in bars:
            window.upsert(
                {
                    "ts": bar.ts,
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "volume": bar.volume,
                }
            )
        count = len(bars)
        if count:
            logger.info(
                "feature window warmed: %s/%s loaded %d completed bars",
                instrument_key, timeframe, count,
            )
        # refresh cached snapshot from the warmed window
        self._recompute(instrument_key, timeframe)
        return count

    # -- live events ---------------------------------------------------------

    def on_bar(self, instrument_key: str, timeframe: str, obs: Observation) -> Dict[str, Optional[float]]:
        """Update the window with one completed bar and recompute once."""
        window_key = (instrument_key, timeframe)
        with self._lock:
            self._touch(window_key)
            window = self._windows.setdefault(window_key, _Window(self._max_window))
        window.upsert(
            {
                "ts": obs.ts,
                "open": obs.open,
                "high": obs.high,
                "low": obs.low,
                "close": obs.close,
                "volume": obs.volume,
            }
        )
        return self._recompute(instrument_key, timeframe)

    def snapshot(self, instrument_key: str, timeframe: str) -> Dict[str, Optional[float]]:
        """The most recent computed values (may be empty before warmup)."""
        with self._lock:
            return dict(self._latest.get((instrument_key, timeframe), {}))

    def field_snapshot(self, instrument_key: str, timeframe: str) -> Dict[str, Optional[float]]:
        """Latest COMPLETED bar fields as ``field:<name>`` keys.

        Used by layered filter stages on a different timeframe than the
        dispatch event: ``close > ema(200)`` on 1d resolves the daily close
        from the latest completed daily bar, never a forming candle (E-16).
        """
        with self._lock:
            window = self._windows.get((instrument_key, timeframe))
            if not window:
                return {}
            bars = window.bars()
        if not bars:
            return {}
        latest = bars[-1]
        out: Dict[str, Optional[float]] = {}
        for name in ("open", "high", "low", "close", "volume"):
            value = latest.get(name)
            out[f"field:{name}"] = value if isinstance(value, (int, float)) and math.isfinite(value) else None
        return out

    # -- internals -------------------------------------------------------------

    def _recompute(self, instrument_key: str, timeframe: str) -> Dict[str, Optional[float]]:
        with self._lock:
            specs = self._specs.get((instrument_key, timeframe))
            window = self._windows.get((instrument_key, timeframe))
            if not specs or not window:
                return {}
            bars = window.bars()
            results: Dict[str, Optional[float]] = {}
            for feature_id, spec in specs.items():
                results[feature_id] = self._compute(spec, bars)
            self._latest[(instrument_key, timeframe)] = dict(results)
            return results

    @staticmethod
    def _compute(spec: FeatureSpec, bars: list[dict]) -> Optional[float]:
        """Compute one feature's scalar value at the requested offset."""
        return series_value(feature_series(spec, bars), len(bars) - 1 - max(0, int(spec.offset)))


def series_value(series: Optional[list], index: int) -> Optional[float]:
    """One value of a series, or None when it is unknown."""
    if series is None or index < 0 or index >= len(series):
        return None
    value = series[index]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def feature_series(spec: FeatureSpec, bars: list[dict]) -> Optional[list]:
    """The feature at every bar, each from that bar and earlier ones only.

    A scan reads any past bar from one pass. ``candles: week|month`` computes on
    finished longer candles and holds each value until the next one finishes.
    """
    size = spec.params.get("candles")
    if size:
        joined, final_at = rule_features.longer_candles(bars, str(size))
        values = _series(spec, joined)
        if values is None:
            return None
        out: list = [None] * len(bars)
        for position, start in enumerate(final_at):
            end = final_at[position + 1] if position + 1 < len(final_at) else len(bars)
            out[start:end] = [values[position]] * (end - start)
        return out
    return _series(spec, bars)


def _series(spec: FeatureSpec, bars: list[dict]) -> Optional[list]:
    name = spec.function
    if name not in registry.FEATURE_FUNCTIONS or name in rule_features.CROSS_SECTION:
        return None
    params = registry.feature_params(name, spec.params)
    output = spec.output or spec.params.get("output") or (_MULTI_OUTPUT[name][0] if name in _MULTI_OUTPUT else None)
    try:
        if name in rule_features.NAMES:
            whole = {key: value if key == "num_std" else int(value) for key, value in params.items()}
            series = rule_features.compute(name, bars, whole)
        elif name in ("sma", "ema", "wma", "rsi", "macd", "bollinger"):
            closes = [bar.get("close") for bar in bars]
            series = getattr(feature_functions, name)(closes, **params)
        elif name in ("volume_sma", "volume_ratio"):
            volumes = [bar.get("volume") or 0.0 for bar in bars]
            if name == "volume_ratio" and "offset" not in spec.params:
                params["offset"] = spec.offset
            series = getattr(feature_functions, name)(volumes, **params)
        elif name in ("supertrend", "atr"):
            series = getattr(feature_functions, name)(bars, **params)
        else:  # vwap_session: starts again every trading day
            days = [rule_features.session_day(bar) for bar in bars]
            series = feature_functions.vwap_session(bars, days)
    except (TypeError, ValueError):
        return None
    if isinstance(series, dict):
        series = series.get(output)
    return series if isinstance(series, list) else None


def required_history(specs) -> tuple[int, int]:
    """Daily candles a set of features needs: for a first value, for a settled one."""
    pairs = [registry.feature_history(spec.function, spec.params, spec.offset)
             for spec in specs if spec.function in registry.FEATURE_FUNCTIONS]
    return max((least for least, _ in pairs), default=1), max((wanted for _, wanted in pairs), default=1)

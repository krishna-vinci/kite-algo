"""Numbers and candle shapes used by screener rules and candle alerts.

Same contract as ``backend.alerts.features``: pure Python, one value per bar,
``None`` when the value is unknown (too little history, missing price, zero
denominator). Every function looks back only, so the value at a bar is the
value that was known when that bar closed. A missing price inside the window
makes the value unknown; it is never skipped or filled.

Shapes return 1 when present, -1 for the opposite shape and 0 when absent.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, List, Optional, Sequence

from backend.alerts import features as base

Series = List[Optional[float]]

_IST = timezone(timedelta(hours=5, minutes=30))


def _column(bars: Sequence[dict], name: str) -> Series:
    return [base._bar_float(bar, name) for bar in bars]


def _rolling(values: Series, period: int, pick: Callable, *, before: bool = False) -> Series:
    """``pick`` over each full window; ``before`` leaves the current bar out."""
    period = base._validate_period(period)
    shift = 1 if before else 0
    out: Series = [None] * len(values)
    for i in range(period - 1 + shift, len(values)):
        window = values[i - period + 1 - shift : i + 1 - shift]
        if None not in window:
            out[i] = pick(window)
    return out


def _each(count: int, value: Callable[[int], Optional[float]]) -> Series:
    return [value(i) for i in range(count)]


def _percent(part: Optional[float], whole: Optional[float]) -> Optional[float]:
    return None if part is None or whole is None or whole <= 0 else 100.0 * part / whole


# -- price ------------------------------------------------------------------


def change_over(bars, period: int = 5) -> Series:
    """Percent change of the close against the close ``period`` bars earlier."""
    period = base._validate_period(period)
    close = _column(bars, "close")

    def value(i):
        if i < period or close[i] is None or not close[i - period] or close[i - period] <= 0:
            return None
        return 100.0 * (close[i] / close[i - period] - 1.0)

    return _each(len(bars), value)


def gap(bars) -> Series:
    """Percent distance of the open from the previous close."""
    opens, close = _column(bars, "open"), _column(bars, "close")
    return _each(len(bars), lambda i: None if not i or opens[i] is None or close[i - 1] is None
                 else _percent(opens[i] - close[i - 1], close[i - 1]))


def highest(bars, period: int = 20) -> Series:
    """Highest high of the ``period`` bars before this one."""
    return _rolling(_column(bars, "high"), period, max, before=True)


def lowest(bars, period: int = 20) -> Series:
    """Lowest low of the ``period`` bars before this one."""
    return _rolling(_column(bars, "low"), period, min, before=True)


def below_high(bars, period: int = 252) -> Series:
    """How far the close is under the highest high of ``period`` bars, this one included."""
    top, close = _rolling(_column(bars, "high"), period, max), _column(bars, "close")
    return _each(len(bars), lambda i: None if top[i] is None or close[i] is None
                 else _percent(top[i] - close[i], top[i]))


def above_low(bars, period: int = 252) -> Series:
    """How far the close is over the lowest low of ``period`` bars, this one included."""
    bottom, close = _rolling(_column(bars, "low"), period, min), _column(bars, "close")
    return _each(len(bars), lambda i: None if bottom[i] is None or close[i] is None
                 else _percent(close[i] - bottom[i], bottom[i]))


def session_day(bar: dict) -> Optional[date]:
    ts = bar.get("ts")
    if not isinstance(ts, datetime):
        return None
    return (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).astimezone(_IST).date()


def _previous_week(bars, name: str, pick: Callable) -> Series:
    values, out = _column(bars, name), [None] * len(bars)
    week, current, last = None, [], None
    for i, bar in enumerate(bars):
        day = session_day(bar)
        if day is None:
            week, current, last = None, [], None
            continue
        monday = day - timedelta(days=day.weekday())
        if monday != week:
            # The first week seen may have started before the first bar.
            adjacent = week is not None and monday - week == timedelta(days=7)
            last = pick(current) if adjacent and current and None not in current else None
            current = [] if week is not None else [None]
            week = monday
        current.append(values[i])
        out[i] = last
    return out


def week_high(bars) -> Series:
    """High of the calendar week before this bar's week."""
    return _previous_week(bars, "high", max)


def week_low(bars) -> Series:
    """Low of the calendar week before this bar's week."""
    return _previous_week(bars, "low", min)


# -- trend ------------------------------------------------------------------


def average_slope(bars, period: int = 50, over: int = 10) -> Series:
    """Percent change of the simple average across the last ``over`` bars."""
    over = base._validate_period(over, "over")
    average = base.sma(_column(bars, "close"), period)
    return _each(len(bars), lambda i: None if i < over or average[i] is None or average[i - over] is None
                 else _percent(average[i] - average[i - over], average[i - over]))


def _directional(bars, period: int) -> tuple[Series, Series, Series]:
    period = base._validate_period(period)
    high, low, close = (_column(bars, name) for name in ("high", "low", "close"))
    n = len(bars)
    span: Series = [None] * n
    up: Series = [None] * n
    down: Series = [None] * n
    started = False
    for i in range(n):
        if None in (high[i], low[i], close[i]):
            started = False
            continue
        if not started:
            started = True
            span[i], up[i], down[i] = high[i] - low[i], 0.0, 0.0
            continue
        rise, fall = high[i] - high[i - 1], low[i - 1] - low[i]
        span[i] = max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
        up[i] = rise if rise > fall and rise > 0 else 0.0
        down[i] = fall if fall > rise and fall > 0 else 0.0
    smooth = [base._atr_kernel(values, period) for values in (span, up, down)]
    plus = _each(n, lambda i: _percent(smooth[1][i], smooth[0][i]))
    minus = _each(n, lambda i: _percent(smooth[2][i], smooth[0][i]))
    spread = _each(n, lambda i: None if plus[i] is None or minus[i] is None
                   else _percent(abs(plus[i] - minus[i]), plus[i] + minus[i]))
    return base._atr_kernel(spread, period), plus, minus


def adx(bars, period: int = 14) -> Series:
    """Trend strength, whichever way it points (Wilder)."""
    return _directional(bars, period)[0]


def plus_di(bars, period: int = 14) -> Series:
    return _directional(bars, period)[1]


def minus_di(bars, period: int = 14) -> Series:
    return _directional(bars, period)[2]


def structure(bars, period: int = 20) -> Series:
    """1 when the last ``period`` bars made a higher high and a higher low than
    the ``period`` bars before them, -1 when both are lower."""
    period = base._validate_period(period)
    top = _rolling(_column(bars, "high"), period, max)
    bottom = _rolling(_column(bars, "low"), period, min)

    def value(i):
        if i < period or None in (top[i], bottom[i], top[i - period], bottom[i - period]):
            return None
        if top[i] > top[i - period] and bottom[i] > bottom[i - period]:
            return 1.0
        return -1.0 if top[i] < top[i - period] and bottom[i] < bottom[i - period] else 0.0

    return _each(len(bars), value)


# -- momentum ---------------------------------------------------------------


def stochastic(bars, period: int = 14, smooth: int = 3) -> dict:
    """``k`` is where the close sits in the high-low range; ``d`` its average."""
    high, low, close = (_column(bars, name) for name in ("high", "low", "close"))
    top, bottom = _rolling(high, period, max), _rolling(low, period, min)

    def value(i):
        if None in (top[i], bottom[i], close[i]):
            return None
        width = top[i] - bottom[i]
        return 100.0 * (close[i] - bottom[i]) / width if width else 0.0

    k = _each(len(bars), value)
    return {"k": k, "d": base.sma(k, smooth)}


def rsi_divergence(bars, period: int = 14, over: int = 20) -> Series:
    """Price and RSI disagree across the last ``over`` bars, split into halves.

    1 when the recent half made a lower low while RSI at that low was higher;
    -1 when it made a higher high while RSI at that high was lower.
    """
    over = base._validate_period(over, "over")
    half = max(2, over // 2)
    high, low = _column(bars, "high"), _column(bars, "low")
    strength = base.rsi(_column(bars, "close"), period)

    def extreme(values, start, end, pick):
        at = pick(range(start, end), key=lambda j: values[j])
        return values[at], strength[at]

    def value(i):
        start, middle = i + 1 - 2 * half, i + 1 - half
        if start < 0 or any(None in (high[j], low[j], strength[j]) for j in range(start, i + 1)):
            return None
        old, old_rsi = extreme(low, start, middle, min)
        new, new_rsi = extreme(low, middle, i + 1, min)
        if new < old and new_rsi > old_rsi:
            return 1.0
        old, old_rsi = extreme(high, start, middle, max)
        new, new_rsi = extreme(high, middle, i + 1, max)
        return -1.0 if new > old and new_rsi < old_rsi else 0.0

    return _each(len(bars), value)


# -- volatility -------------------------------------------------------------


def atr_percent(bars, period: int = 14) -> Series:
    """Average true range as a percent of the close."""
    spread, close = base.atr(list(bars), period), _column(bars, "close")
    return _each(len(bars), lambda i: _percent(spread[i], close[i]))


def bollinger_width(bars, period: int = 20, num_std: float = 2.0) -> Series:
    """Distance between the two Bollinger bands as a percent of the average."""
    bands = base.bollinger(_column(bars, "close"), period, num_std)
    return _each(len(bars), lambda i: None if bands["upper"][i] is None
                 else _percent(bands["upper"][i] - bands["lower"][i], bands["mid"][i]))


def squeeze(bars, period: int = 20) -> Series:
    """1 when Bollinger bands (2 deviations) sit inside Keltner bands (1.5 ATR)."""
    close = _column(bars, "close")
    bands = base.bollinger(close, period, 2.0)
    middle, spread = base.ema(close, period), base.atr(list(bars), period)

    def value(i):
        if None in (bands["upper"][i], middle[i], spread[i]):
            return None
        reach = 1.5 * spread[i]
        return float(bands["upper"][i] < middle[i] + reach and bands["lower"][i] > middle[i] - reach)

    return _each(len(bars), value)


def _ranges(bars) -> Series:
    return [None if h is None or l is None else h - l
            for h, l in zip(_column(bars, "high"), _column(bars, "low"))]


def narrow_range(bars, period: int = 7) -> Series:
    """1 when this bar's range is the smallest of the last ``period`` bars."""
    spans = _ranges(bars)
    before = _rolling(spans, max(1, base._validate_period(period) - 1), min, before=True)
    return _each(len(bars), lambda i: None if spans[i] is None or before[i] is None
                 else float(spans[i] < before[i]))


def inside_bar(bars) -> Series:
    """1 when this bar stayed within the previous bar's high and low."""
    high, low = _column(bars, "high"), _column(bars, "low")
    return _each(len(bars), lambda i: None if not i or None in (high[i], low[i], high[i - 1], low[i - 1])
                 else float(high[i] < high[i - 1] and low[i] > low[i - 1]))


# -- volume -----------------------------------------------------------------


def volume_surge(bars, period: int = 20) -> Series:
    """This bar's volume as a multiple of the average of the ``period`` bars before it."""
    volume = _column(bars, "volume")
    average = _rolling(volume, period, base._mean, before=True)
    return _each(len(bars), lambda i: None if volume[i] is None or not average[i] else volume[i] / average[i])


def average_turnover(bars, period: int = 20) -> Series:
    """Average of close x volume, in rupees."""
    traded = [None if c is None or v is None else c * v
              for c, v in zip(_column(bars, "close"), _column(bars, "volume"))]
    return _rolling(traded, period, base._mean)


def vwap_over(bars, period: int = 20) -> Series:
    """Average price paid over ``period`` bars, weighted by volume."""
    rows = [None if None in row else ((row[0] + row[1] + row[2]) / 3.0 * row[3], row[3])
            for row in zip(*(_column(bars, name) for name in ("high", "low", "close", "volume")))]

    def average(window):
        shares = sum(volume for _, volume in window)
        return sum(value for value, _ in window) / shares if shares else None

    return _rolling(rows, period, average)


def obv_change(bars, period: int = 20) -> Series:
    """Change in on-balance volume as a percent of all volume traded.

    100 means every bar of the period closed higher, -100 every bar lower. The
    running total itself depends on where counting starts, so it is not offered.
    """
    close, volume = _column(bars, "close"), _column(bars, "volume")
    signed: Series = [None] * len(bars)
    for i in range(1, len(bars)):
        if None not in (close[i], close[i - 1], volume[i]):
            signed[i] = volume[i] * ((close[i] > close[i - 1]) - (close[i] < close[i - 1]))
    moved, total = _rolling(signed, period, sum), _rolling(volume, period, sum)
    return _each(len(bars), lambda i: _percent(moved[i], total[i]))


# -- candle shapes ----------------------------------------------------------


def _shape(bars, test: Callable, *, needs_previous: bool = False) -> Series:
    columns = [_column(bars, name) for name in ("open", "high", "low", "close")]
    rows = [None if None in row else row for row in zip(*columns)]

    def value(i):
        if rows[i] is None or (needs_previous and (not i or rows[i - 1] is None)):
            return None
        return float(test(rows[i], rows[i - 1]) if needs_previous else test(rows[i]))

    return _each(len(bars), value)


def engulfing(bars) -> Series:
    """The body covers the whole body of the previous candle of the other colour."""

    def test(now, before):
        opened, closed, was_open, was_close = now[0], now[3], before[0], before[3]
        if was_close < was_open and closed > opened and opened <= was_close and closed >= was_open:
            return 1
        if was_close > was_open and closed < opened and opened >= was_close and closed <= was_open:
            return -1
        return 0

    return _shape(bars, test, needs_previous=True)


def hammer(bars) -> Series:
    """1 for a long lower tail (hammer), -1 for a long upper tail (shooting star).

    The tail is at least twice the body, the other tail is at most the body, and
    the body is real (at least 5% of the range).
    """

    def test(row):
        opened, high, low, closed = row
        body, span = abs(closed - opened), high - low
        upper, lower = high - max(opened, closed), min(opened, closed) - low
        if span <= 0 or body < 0.05 * span:
            return 0
        if lower >= 2 * body and upper <= body:
            return 1
        return -1 if upper >= 2 * body and lower <= body else 0

    return _shape(bars, test)


def doji(bars) -> Series:
    """1 when open and close are within a tenth of the range of each other."""
    return _shape(bars, lambda row: row[1] > row[2] and abs(row[3] - row[0]) <= 0.1 * (row[1] - row[2]))


def close_position(bars) -> Series:
    """Where the close sits in the bar: 0 at the low, 100 at the high."""
    high, low, close = (_column(bars, name) for name in ("high", "low", "close"))
    # A bar stuck at one price closed at its high and its low: neither is strong.
    return _each(len(bars), lambda i: None if None in (high[i], low[i], close[i])
                 else 50.0 if high[i] <= low[i] else _percent(close[i] - low[i], high[i] - low[i]))


# -- the first minutes of the day --------------------------------------------

_DAY_OPENS = 9 * 60 + 15


def _opening(bars, name: str, pick: Callable, minutes: int) -> Series:
    """Known from the candle that ends the first ``minutes`` of a trading day.

    Every candle of those minutes must be there. A day that opens at another
    hour has no value."""
    minutes = int(minutes)
    at = [bar["ts"].astimezone(_IST) if isinstance(bar.get("ts"), datetime) else None for bar in bars]
    gaps = [(b - a).total_seconds() / 60 for a, b in zip(at, at[1:]) if a and b and b > a]
    out: Series = [None] * len(bars)
    size = min(gaps, default=0)
    if not 0 < size <= minutes or minutes % size:
        return out
    day, seen, level = None, [], None
    for i, (bar, when) in enumerate(zip(bars, at)):
        if when is None:
            continue
        if when.date() != day:
            day, seen, level = when.date(), [], None
        since = when.hour * 60 + when.minute - _DAY_OPENS
        if 0 <= since < minutes:
            seen.append(base._bar_float(bar, name))
            if since + size >= minutes and len(seen) == minutes // size and None not in seen:
                level = pick(seen)
        out[i] = level
    return out


def opening_high(bars, minutes: int = 15) -> Series:
    return _opening(bars, "high", max, minutes)


def opening_low(bars, minutes: int = 15) -> Series:
    return _opening(bars, "low", min, minutes)


# -- weekly and monthly candles ---------------------------------------------


def longer_candles(bars: Sequence[dict], size: str) -> tuple[list[dict], list[int]]:
    """Daily bars joined into finished weeks or months.

    Returns the candles and, for each, the index of the daily bar on which it
    became final. A week is final at Friday's close and a month on its last
    calendar day, otherwise at the first bar of the next one. The first candle is
    dropped, because it may have started before the first bar.
    """
    joined: list[dict] = []
    final_at: list[int] = []
    key, group = None, []

    def close_group(index: int) -> None:
        nonlocal group
        if not group:
            return
        columns = {name: [base._bar_float(bar, name) for bar in group]
                   for name in ("open", "high", "low", "close", "volume")}
        whole = all(None not in values for values in columns.values())
        joined.append({
            "ts": group[-1].get("ts"),
            "open": columns["open"][0] if whole else None,
            "high": max(columns["high"]) if whole else None,
            "low": min(columns["low"]) if whole else None,
            "close": columns["close"][-1] if whole else None,
            "volume": sum(columns["volume"]) if whole else None,
        })
        final_at.append(index)
        group = []

    for i, bar in enumerate(bars):
        day = session_day(bar)
        if day is None:
            continue
        this = day.isocalendar()[:2] if size == "week" else (day.year, day.month)
        if this != key:
            close_group(i)
            key = this
        group.append(bar)
        last_day = day.weekday() == 4 if size == "week" else (day + timedelta(days=1)).month != day.month
        if last_day:
            close_group(i)
    return joined[1:], final_at[1:]


# Compared with other stocks or read from the exchange's own daily file, so only
# a scan can fill these in.
DELIVERY = frozenset({"delivery", "delivery_average"})
CROSS_SECTION = frozenset({"vs_nifty", "vs_sector", "strength_rank"}) | DELIVERY


def compute(name: str, bars: Sequence[dict], params: dict[str, Any]) -> Any:
    """Series (or dict of series) for one function of this module."""
    return _FUNCTIONS[name](bars, **params)


_FUNCTIONS: dict[str, Callable] = {
    fn.__name__: fn
    for fn in (
        change_over, gap, highest, lowest, below_high, above_low, week_high, week_low,
        average_slope, adx, plus_di, minus_di, structure, stochastic, rsi_divergence,
        atr_percent, bollinger_width, squeeze, narrow_range, inside_bar,
        volume_surge, average_turnover, vwap_over, obv_change,
        engulfing, hammer, doji, close_position, opening_high, opening_low,
    )
}
NAMES = frozenset(_FUNCTIONS)

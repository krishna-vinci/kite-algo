"""Local research: Nifty500 momentum, pullbacks, both, and the index, on daily bars.

Observe the close of session D, size at that close, fill at the next open. The
hosted strategy instead starts near the open and sizes from live quotes, so this
does not reproduce hosted fills, admission or results.
"""
import math

from kite_algo_worker.research.results import compare
from kite_algo_worker.research.runner import backtest
from nifty500_dual_engine import allocate, combined, select, stock_signal

VARIANTS = ("momentum", "pullbacks", "combined")
WARMUP = 253


class _Incomplete(Exception):
    pass


def _prepare(rows, calendar):
    """Drop unusable bars, then derive signals using only closes through each day."""
    bars = {}
    for row in rows:
        day, symbol = row["session"], row["symbol"]
        prices = float(row["open"]), float(row["close"])
        if symbol == "NIFTY 500" or day not in calendar or not all(math.isfinite(p) and p > 0 for p in prices):
            continue
        volume = float(row.get("volume") or 0)
        bar = dict(session=day, symbol=symbol, open=prices[0], close=prices[1],
                   volume=volume if math.isfinite(volume) else 0.0)
        if bars.setdefault(day, {}).setdefault(symbol, bar) != bar:
            raise ValueError(f"Conflicting duplicate bar: {day} {symbol}")
    if set(bars) != set(calendar):
        raise ValueError("Every benchmark session needs stock bars")
    history, signals, short = {}, {}, {}
    for day in calendar:
        # A missing bar restarts that symbol's warm-up. Gaps are never bridged.
        history = {key: history.get(key, []) + [(bar["close"], bar["volume"])]
                   for key, bar in bars[day].items()}
        history = {key: series[-WARMUP:] for key, series in history.items()}
        signals[day] = {key: stock_signal(*map(list, zip(*series))) for key, series in history.items()}
        short[day] = {key for key, series in history.items() if len(series) < 5}
    return [bar for day in calendar for bar in bars[day].values()], signals, short


def stage(held, book, prices, cash, cash_buffer):
    """Return (orders, queued book). Sell first when buys need the sale proceeds."""
    orders = {**{key: 0 for key in held}, **book}
    cost = sum((units - held.get(key, 0)) * prices[key]
               for key, units in book.items() if units > held.get(key, 0))
    if any(orders[key] < units for key, units in held.items()) and cost * (1 + cash_buffer) > cash:
        return {key: min(units, orders[key]) for key, units in held.items()}, book
    return orders, None


def research_nifty500(rows, benchmark, *, capital=100000, fees=None, slippage_bps=0,
                      cash_buffer=0.02, reuse_sale_proceeds=False, start=None):
    """Compare the sleeves and the index over identical sessions.

    ``rows``: dicts with session, unprefixed symbol, open, close, volume.
    ``benchmark``: {session: index level}; it also defines the session calendar.
    A variant with any incomplete fill is stopped and reports no performance.
    """
    calendar = sorted(benchmark)
    if len(calendar) <= WARMUP:
        raise ValueError(f"Need more than {WARMUP} benchmark sessions")
    if not 0 <= cash_buffer < 1:
        raise ValueError("cash_buffer must be in [0, 1)")
    start = max(start or calendar[0], calendar[WARMUP - 1])
    rows, signals, short = _prepare(rows, calendar)
    levels = [float(benchmark[day]) for day in calendar]
    position = {day: i for i, day in enumerate(calendar)}

    def targets(inputs):
        data, state = inputs["snapshot"]["input"], inputs["state"]
        day, held, cash = data["session"], data["holdings"], data["cash"]
        if held != state.get("expected", {}):
            raise _Incomplete(dict(session=day, expected=state["expected"], actual=held))
        i = position[day]
        if i + 1 == len(calendar):
            return None
        stocks = signals[day]
        queued = state.pop("queued", None)
        needed = held.keys() | (queued or {}).keys()
        if not needed <= stocks.keys() or needed & short[day]:
            if queued is not None:
                state["queued"] = queued
            state.setdefault("held_over", []).append(day)
            return None
        prices = {key: row["close"] for key, row in stocks.items()}
        if queued is not None:
            state["expected"] = queued
            return {**{key: 0 for key in held}, **queued}
        variant, previous = data["params"]["variant"], state.get("strategy", {})
        # The next session's date is calendar knowledge; its prices are not read.
        choice = select(previous, calendar[:i + 2], levels[:i + 1], stocks)
        if variant == "momentum":
            choice["entries"] = {}
        elif variant == "pullbacks":
            choice["resize"] = False
        budget = cash + sum(units * prices[key] for key, units in held.items())
        if choice["resize"] or None in choice["entries"].values():
            budget *= 1 - cash_buffer  # room for an opening gap and costs
        target = allocate(previous, choice, prices, min(capital, budget))
        state["strategy"] = target
        book = combined(target)
        if book == held:
            return None
        orders, later = stage(held, book, prices, cash, cash_buffer) if not reuse_sale_proceeds else (
            {**{key: 0 for key in held}, **book}, None)
        if later is not None:
            state["queued"] = later
        state["expected"] = {key: units for key, units in orders.items() if units}
        return orders

    results, stopped = {}, {}
    for variant in VARIANTS:
        try:
            results[variant] = backtest(
                rows, targets, capital=capital, params={"variant": variant, "cash_buffer": cash_buffer},
                fees=fees, slippage_bps=slippage_bps, start=start, lookback=1,
                reuse_sale_proceeds=reuse_sale_proceeds, metadata={"benchmark": benchmark},
            )
        except _Incomplete as exc:
            stopped[variant] = exc.args[0]
    first = position[next(day for day in calendar if day >= start)]
    return dict(
        results=results, stopped=stopped, comparison=compare(results) if results else None,
        benchmark=dict(start=calendar[first], end=calendar[-1], basis="close-to-close price index, gross",
                       total_return=levels[-1] / levels[first] - 1),
        limitations=[
            "Close decision and next-open fill differ from hosted near-open, live-quote timing.",
            "The supplied roster is applied to history: survivorship bias unless rows are point-in-time.",
            "Corporate actions must already be adjusted consistently in the rows.",
            "A buy that needs sale proceeds waits one more session, with no new decision meanwhile.",
            "Pullback entry and stop prices are decision closes, not fills.",
            "A held or queued symbol without usable history holds the whole portfolio that day.",
            "Pullbacks alone keep the combined strategy's reserve sizing; momentum capital stays in cash.",
        ],
    )

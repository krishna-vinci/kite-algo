"""Daily long-only cash-equity simulation. No network, broker or recorded fills.

A decision sees closes through its own session and fills on a later bar.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import platform
from copy import deepcopy
from datetime import date

from .results import summarize

ENGINE = "daily-1"
_FEE_KEYS = ("buy_bps", "sell_bps", "buy_fixed", "sell_fixed")


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _copy(value):
    return json.loads(json.dumps(value, allow_nan=False))


def _number(value, name, *, positive=False):
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            or value < 0 or (positive and value == 0)):
        raise ValueError(f"{name} must be a finite {'positive' if positive else 'non-negative'} number")
    return float(value)


def _day(value):
    if not isinstance(value, str) or len(value) != 10 or date.fromisoformat(value).isoformat() != value:
        raise ValueError(f"Expected an ISO YYYY-MM-DD date, got {value!r}")
    return value


def _quantities(values, name):
    if not isinstance(values, dict):
        raise ValueError(f"{name} must be a dict of symbol to quantity")
    for symbol, quantity in values.items():
        if not isinstance(symbol, str) or not symbol or type(quantity) is not int or quantity < 0:
            raise ValueError(f"{name} needs non-negative integer quantities, got {symbol!r}: {quantity!r}")
    return dict(values)


def _bars(rows):
    days = {}
    for row in rows:
        day, symbol = _day(row["session"]), row["symbol"]
        if not isinstance(symbol, str) or not symbol:
            raise ValueError("symbol must be a non-empty string")
        if symbol in days.setdefault(day, {}):
            raise ValueError(f"Duplicate bar: {day} {symbol}")
        bar = {k: _number(row[k], f"{day} {symbol} {k}", positive=True) for k in ("open", "close")}
        if row.get("volume") is not None:
            bar["volume"] = _number(row["volume"], f"{day} {symbol} volume")
        days[day][symbol] = bar
    if not days:
        raise ValueError("No bars supplied")
    return {day: dict(sorted(days[day].items())) for day in sorted(days)}


def _schedules(fees):
    if fees is None:
        return None
    schedules = []
    for item in ([fees] if isinstance(fees, dict) else list(fees)):
        if not set(item) <= {*_FEE_KEYS, "effective_from"} or not set(item) & set(_FEE_KEYS):
            raise ValueError(f"A fee schedule takes {', '.join(_FEE_KEYS)} and optional effective_from")
        schedule = {k: _number(item.get(k, 0), k) for k in _FEE_KEYS}
        since = item.get("effective_from")
        schedule["effective_from"] = None if since is None else _day(since)
        schedules.append(schedule)
    schedules.sort(key=lambda s: s["effective_from"] or "")
    if not schedules or len({s["effective_from"] for s in schedules}) != len(schedules):
        raise ValueError("Fee schedules need distinct effective_from dates")
    return schedules


def _rates(schedules, day, side):
    if schedules is None:
        return 0.0, 0.0
    current = [s for s in schedules if (s["effective_from"] or "") <= day]
    if not current:
        raise ValueError(f"No fee schedule covers {day}")
    return current[-1][f"{side}_bps"] / 10000, current[-1][f"{side}_fixed"]


def _source_digest(function):
    try:
        return hashlib.sha256(inspect.getsource(function).encode()).hexdigest()
    except (OSError, TypeError):
        return None


def backtest(rows, targets, *, capital=100000, params=None, fees=None, slippage_bps=0,
             fill="next_open", start=None, lookback=None, initial_holdings=None, initial_state=None,
             reuse_sale_proceeds=False, benchmark=None, metadata=None):
    """Run ``targets(inputs)`` once per session and return a JSON-serializable result.

    ``targets`` returns {symbol: absolute quantity} or None. Unlisted symbols keep
    their quantity; use 0 to exit. Buys are funded in the returned dict order.
    In-place changes to ``inputs["state"]`` persist to the next session.
    ``start`` is the first decision session; earlier rows are warm-up history.
    """
    days = _bars(rows)
    capital = _number(capital, "capital")
    slip = _number(slippage_bps, "slippage_bps") / 10000
    if slip >= 1:
        raise ValueError("slippage_bps must be below 10000")
    if fill not in ("next_open", "next_close"):
        raise ValueError("fill must be next_open or next_close")
    if lookback is not None and (type(lookback) is not int or lookback < 1):
        raise ValueError("lookback must be a positive integer")
    if start is not None:
        _day(start)
    sessions = [day for day in days if start is None or day >= start]
    if not sessions:
        raise ValueError("No sessions on or after start")
    params = _copy({} if params is None else params)
    state = _copy({} if initial_state is None else initial_state)
    schedules = _schedules(fees)
    holdings = {s: q for s, q in _quantities(initial_holdings or {}, "initial_holdings").items() if q}
    absent = set(holdings) - set(days[sessions[0]])
    if absent:
        raise ValueError(f"Initial holdings have no bar on {sessions[0]}: {sorted(absent)}")

    cash, pending, decided_on = capital, None, None
    history, marks, timeline = {}, {}, []
    opening = {s: q * days[sessions[0]][s]["open"] for s, q in holdings.items()}
    initial_equity = capital + sum(opening.values())
    if initial_equity <= 0:
        raise ValueError("Capital plus initial holdings must be positive")
    contribution = {s: -value for s, value in opening.items()}
    digest = hashlib.sha256()

    for day, bars in days.items():
        digest.update(_json([day, bars]).encode())
        for symbol, bar in bars.items():
            history.setdefault(symbol, []).append(bar["close"])
        if start is not None and day < start:
            continue

        orders = []
        if pending:
            changes = [(s, q - holdings.get(s, 0)) for s, q in pending.items() if q != holdings.get(s, 0)]
            proceeds = 0.0
            for symbol, change in sorted(changes, key=lambda item: item[1] > 0):  # sells first, stable
                side, requested = ("buy", change) if change > 0 else ("sell", -change)
                order = dict(symbol=symbol, side=side, requested=requested, filled=0, price=None,
                             fee=0.0, slippage=0.0, reason=None, decided_on=decided_on)
                orders.append(order)
                bar = bars.get(symbol)
                if bar is None or bar.get("volume") == 0:
                    order["reason"] = "no_bar" if bar is None else "zero_volume"
                    continue
                reference = bar["open" if fill == "next_open" else "close"]
                price = reference * (1 + slip if side == "buy" else 1 - slip)
                rate, fixed = _rates(schedules, day, side)
                quantity = requested
                if side == "buy":
                    quantity = min(requested, max(0, math.floor((cash - fixed) / (price * (1 + rate)) + 1e-9)))
                    if quantity < requested:
                        order["reason"] = "insufficient_cash"
                if not quantity:
                    continue
                value = quantity * price
                fee = value * rate + fixed
                order.update(filled=quantity, price=price, fee=fee,
                             slippage=abs(price - reference) * quantity)
                flow = -(value + fee) if side == "buy" else value - fee
                contribution[symbol] = contribution.get(symbol, 0.0) + flow
                if side == "sell" and not reuse_sale_proceeds:
                    proceeds += flow
                else:
                    cash += flow
                holdings[symbol] = holdings.get(symbol, 0) + (quantity if side == "buy" else -quantity)
                if not holdings[symbol]:
                    del holdings[symbol]
            cash += proceeds

        for symbol, bar in bars.items():
            marks[symbol] = bar["close"]
        invested = sum(q * marks[s] for s, q in holdings.items())
        record = dict(session=day, decision_time=f"{day}T15:30:00+05:30", data_digest=digest.hexdigest(),
                      orders=orders, cash=cash, holdings=dict(holdings), equity=cash + invested,
                      stale=sorted(set(holdings) - set(bars)), missing=sorted(set(history) - set(bars)))
        closes = {s: history[s][-lookback:] if lookback else list(history[s]) for s in sorted(history)}
        inputs = dict(
            state=state, decision_time=record["decision_time"],
            snapshot={"input": dict(closes=closes, holdings=dict(holdings), cash=cash,
                                    params=deepcopy(params), session=day)},
        )
        wanted = targets(inputs)
        pending = None if wanted is None else _quantities(wanted, "targets")
        decided_on = day
        state = inputs["state"]
        record.update(targets=None if pending is None else dict(pending), state=_copy(state))
        timeline.append(record)

    gross_only = schedules is None
    limitations = [
        "Daily bars only: no intraday path, liquidity, spread, margin or partial volume fills.",
        "Splits, bonuses, dividends and delistings are not modeled; supply a consistently adjusted series.",
        "Missing bars are not forward-filled in closes; held positions are valued at the last seen close.",
        "Universe membership is taken from the rows and may be survivorship-biased.",
        "Unfilled quantities expire after one session.",
        "Sale proceeds can fund same-bar buys (assumption)." if reuse_sale_proceeds
        else "Sale proceeds become available after the fill session.",
    ]
    if gross_only:
        limitations.append("GROSS ONLY: no fee schedule, so no after-cost result is claimed.")
    result = dict(
        sessions=sessions, timeline=timeline, unfilled_final_targets=pending,
        gross_only=gross_only, limitations=limitations,
        reproducibility=dict(
            engine=ENGINE, python=platform.python_version(), data_digest=digest.hexdigest(),
            targets_digest=_source_digest(targets), params=params, capital=capital, fees=schedules,
            slippage_bps=float(slippage_bps), fill=fill, start=start, lookback=lookback,
            initial_holdings=dict(initial_holdings or {}), initial_state=_copy(initial_state or {}),
            reuse_sale_proceeds=bool(reuse_sale_proceeds), benchmark=benchmark,
            metadata=_copy(metadata or {}),
        ),
    )
    for symbol, quantity in holdings.items():
        contribution[symbol] = contribution.get(symbol, 0.0) + quantity * marks[symbol]
    result["metrics"] = summarize(timeline, initial_equity, gross_only)
    result["metrics"]["contribution"] = contribution
    result["benchmark"] = None
    if benchmark is not None:
        series = [days[day].get(benchmark) for day in sessions]
        if series[0] is None or series[-1] is None:
            raise ValueError("Benchmark needs bars on the first and last session")
        result["benchmark"] = dict(symbol=benchmark, basis="close-to-close price, gross",
                                   total_return=series[-1]["close"] / series[0]["close"] - 1)
    _json(result)
    return result

"""Deterministic NIFTY 50 close report using only dated market observations."""

from collections import defaultdict
from datetime import date
from math import isfinite

from backend.market.index_membership import EXPECTED_MEMBERS

_INDEX = "NIFTY 50"
_SIZE = EXPECTED_MEMBERS["Nifty50"]
_WINDOWS = (30, 40, 50)


def _number(value):
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if isfinite(value) else None


def _rounded(value):
    return round(value, 5) if value is not None else None


def _weight(member):
    weight = _number(member.get("weight_pct"))
    return weight if weight is not None and 0 < weight <= 100 else None


def _basket(rows):
    """Never infer a removed stock from an incomplete list or reweight its survivors."""
    symbols = {row.get("symbol") for row in rows}
    if (
        len(rows) != _SIZE
        or len(symbols) != _SIZE
        or not all(symbols)
        or _INDEX in symbols
    ):
        return []
    weights = [_weight(row) for row in rows]
    if None in weights or abs(sum(weights) - 100) > 0.5:
        return [
            dict(
                row,
                weight_pct=None,
                weight_as_of=None,
                weight_source=None,
                factor_date=None,
                factor_source=None,
            )
            for row in rows
        ]
    return rows


def _price(bar, key):
    value = _number(bar.get(key))
    factor = _number(bar.get("adjustment_factor", 1))
    return value * factor if value and value > 0 and factor and factor > 0 else None


def _series(bars, sessions):
    """Break continuity on gaps or an unexplained price jump. Never guess a split."""
    result = {}
    prior = None
    for day in sessions:
        bar = bars.get(day, {})
        close, low = _price(bar, "close"), _price(bar, "low")
        change = close / prior - 1 if prior and close else None
        if change is not None and abs(change) > 0.35:
            change = None
        result[day] = (close, low, change)
        prior = close
    return result


def _distance(lows, close, period):
    window = lows[-period:]
    if len(window) == period and None not in window:
        return _rounded(100 * (close / min(window) - 1))
    return None


def _checklist(member, prices, benchmark, days, facts):
    # Keep the SDK indicator stack out of API startup and attribution-only requests.
    from kite_algo_worker.indicators import TechnicalAnalysis

    symbol = member["symbol"]
    earnings = facts.get(symbol, {})
    profit = _number(earnings.get("latest_quarter_net_profit"))
    closes, lows = [], []
    close, _, change = prices[days[-1]]
    for day in reversed(days):
        price, low, move = prices[day]
        if price is None:
            break
        closes.append(price)
        lows.append(low)
        if move is None:
            break
    closes.reverse()
    lows.reverse()
    ta = TechnicalAnalysis()
    fast = ta.ema(closes, 20) if len(closes) >= 20 else []
    ema20 = _number(fast[-1]) if len(fast) else None
    ema50 = _number(ta.ema(closes, 50)[-1]) if len(closes) >= 50 else None
    prior = _number(fast[-6]) if len(fast) >= 25 else None
    rsi = _number(ta.rsi(closes, 14)[-1]) if len(closes) >= 15 else None
    relative = None
    if len(closes) >= 21:
        start, end = benchmark[days[-21]][0], benchmark[days[-1]][0]
        if start and end:
            relative = 100 * (close / closes[-21] - end / start)
    checks = {
        "above_ema20": close > ema20 if ema20 is not None else None,
        "ema20_above_ema50": ema20 > ema50 if ema50 is not None else None,
        "ema20_rising": ema20 > prior if prior is not None else None,
        "rsi_at_least_50": rsi >= 50 if rsi is not None else None,
    }
    strong = all(checks.values()) if None not in checks.values() else None
    checks["profitable"] = profit > 0 if profit is not None else None
    complete = None not in checks.values()
    return {
        "symbol": symbol,
        "sector": member.get("sector") or "Unknown",
        "in_bank": member.get("in_bank"),
        "weight_pct": _weight(member),
        "weight_as_of": member.get("weight_as_of"),
        "weight_source": member.get("weight_source"),
        "factor_date": member.get("factor_date"),
        "factor_source": member.get("factor_source"),
        "membership_observed_at": member.get("observed_at"),
        "membership_confirmed_at": member.get("confirmed_at"),
        "earnings_confirmed_at": earnings.get("confirmed_at"),
        "earnings_published_at": earnings.get("published_at"),
        "earnings_as_of": earnings.get("as_of_date"),
        "earnings_source": earnings.get("source_url"),
        "earnings_observed_at": earnings.get("observed_at"),
        "net_profit": profit,
        "profit_yoy_pct": _number(earnings.get("quarterly_profit_yoy_pct")),
        "profitable": checks["profitable"],
        "close": close,
        "advancing": change > 0 if change is not None else None,
        "change_pct": _rounded(100 * change) if change is not None else None,
        "ema20": _rounded(ema20),
        "ema50": _rounded(ema50),
        "ema20_5d_ago": _rounded(prior),
        "ema20_rising": checks["ema20_rising"],
        "rsi14": _rounded(rsi),
        "relative_20d_pct": _rounded(relative),
        "above_low_40d_pct": _distance(lows, close, 40),
        "above_low_60d_pct": _distance(lows, close, 60),
        "checks": checks,
        "strong": strong,
        "qualified": all(checks.values()) if complete else None,
        "near_miss": list(checks.values()).count(False) == 1 if complete else None,
    }


def _weight_sum(rows):
    if any(r["weight_pct"] is None for r in rows):
        return None
    return _rounded(sum(r["weight_pct"] for r in rows))


def _breadth(rows, key):
    known = [row for row in rows if row[key] is not None]
    passed = [row for row in known if row[key]]
    covered = _weight_sum(known) if known else None
    return {
        "count": len(passed),
        "known": len(known),
        "weight_pct": _weight_sum(passed) if covered is not None else None,
        "covered_weight_pct": covered,
    }


def _attribution(days, members, series, window):
    """Return full-window member points only where each expected daily leg is known."""
    benchmark = series[_INDEX]
    totals = defaultdict(float)
    missing = set()
    covered = 0
    known_points = 0.0
    observed = 0
    dates = days[-window - 1 :]
    for previous, day in zip(dates, dates[1:]):
        rows = members.get(day, [])
        prior = benchmark[previous][0]
        weight = 0.0
        priced = 0
        for row in rows:
            symbol = row["symbol"]
            change = series[symbol][day][2]
            pct = _weight(row)
            if prior is None or change is None or pct is None:
                missing.add(symbol)
                continue
            points = prior * pct / 100 * change
            totals[symbol] += points
            known_points += points
            observed += 1
            weight += pct
            priced += 1
        if len(rows) == priced == _SIZE and abs(weight - 100) <= 0.5:
            covered += 1
    start, end = benchmark[dates[0]][0], benchmark[dates[-1]][0]
    move = end - start if len(dates) == window + 1 and start and end else None
    complete = covered == window and not missing and move is not None
    # Missing dated membership makes the expected participation of each stock unknowable.
    have_rosters = len(dates) == window + 1 and all(
        len(members.get(d, [])) == _SIZE for d in dates[1:]
    )
    valid = {
        s: _rounded(p) for s, p in totals.items() if s not in missing and have_rosters
    }
    ranked = (
        sorted(valid.items(), key=lambda item: (-item[1], item[0])) if complete else []
    )
    return {
        "status": "complete"
        if complete
        else ("partial" if observed else "unavailable"),
        "covered_sessions": covered,
        "index_move": _rounded(move),
        "estimated_points": _rounded(known_points) if observed else None,
        "residual": _rounded(move - known_points) if complete else None,
        "leaders": [{"symbol": s, "points": p} for s, p in ranked if p > 0][:5],
        "laggards": [{"symbol": s, "points": p} for s, p in reversed(ranked) if p < 0][
            :5
        ],
        "points": valid,
    }


def _changes(current, previous):
    now = {r["symbol"]: r["qualified"] for r in current}
    old = {r["symbol"]: r["qualified"] for r in previous}
    comparable = [s for s in now.keys() & old.keys() if None not in (now[s], old[s])]
    full = len(now) == len(old) == _SIZE
    return {
        "added": sorted(now.keys() - old.keys()) if full else None,
        "removed": sorted(old.keys() - now.keys()) if full else None,
        "compared": len(comparable),
        "newly_qualified": sorted(s for s in comparable if now[s] and not old[s])
        if comparable
        else None,
        "dropped": sorted(s for s in comparable if old[s] and not now[s])
        if comparable
        else None,
    }


def build_nifty_report(
    *,
    as_of: date,
    sessions: list[date],
    members: dict[date, list[dict]],
    candles: dict[str, dict[date, dict]],
    fundamentals: dict[str, dict],
    fundamentals_by_session: dict[date, dict] | None = None,
) -> dict:
    """Inputs are as-of observations. Sessions must include days with unavailable candles."""
    days = sorted({d for d in sessions if d <= as_of})
    if not days or days[-1] != as_of:
        raise ValueError("as_of must be the requested completed trading session")
    members = {d: _basket(members.get(d, [])) for d in days[-50:]}
    symbols = {m["symbol"] for d in days[-50:] for m in members.get(d, [])}
    series = {s: _series(candles.get(s, {}), days) for s in symbols | {_INDEX}}

    def rows_at(dates, facts):
        return [
            _checklist(m, series[m["symbol"]], series[_INDEX], dates, facts)
            for m in sorted(members.get(dates[-1], []), key=lambda row: row["symbol"])
        ]

    rows = rows_at(days, fundamentals)
    changes = {}
    for n in (1, 5):
        older = days[:-n]
        facts = (fundamentals_by_session or {}).get(older[-1]) if older else None
        changes[str(n)] = _changes(rows, rows_at(older, facts or {}) if older else [])
    attribution = {str(n): _attribution(days, members, series, n) for n in _WINDOWS}
    groups = defaultdict(list)
    for row in rows:
        row["points"] = {
            n: info["points"].get(row["symbol"]) for n, info in attribution.items()
        }
        groups[row["sector"]].append(row)
    sectors = [
        {
            "sector": name,
            "count": len(group),
            "weight_pct": _weight_sum(group),
            "qualified": _breadth(group, "qualified")["count"],
            "known": _breadth(group, "qualified")["known"],
        }
        for name, group in groups.items()
    ]
    index_close, _, index_change = series[_INDEX][as_of]
    return {
        "as_of": as_of.isoformat(),
        "index_close": index_close,
        "index_change_pct": _rounded(100 * index_change)
        if index_change is not None
        else None,
        "members": rows,
        "expected_members": _SIZE,
        "breadth": {
            key: _breadth(rows, key)
            for key in ("advancing", "profitable", "strong", "qualified")
        },
        "attribution": attribution,
        "changes": changes,
        "sectors": sorted(sectors, key=lambda sector: -(sector["weight_pct"] or 0)),
    }

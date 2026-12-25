"""Deterministic NIFTY 50 breadth over recent minutes, from completed minute bars."""

from datetime import datetime, timedelta
from math import hypot, isfinite, log

from sqlalchemy import text

from backend.assistant.market_history import _candles, _members, _valid_roster
from backend.market.market_hours import IST

INDEX = "NIFTY 50"
MINUTE = timedelta(minutes=1)
# Bars are stored shortly after each minute ends; anything older is stale.
MAX_LAG = 5
# Larger moves by the first minute suggest a split or bonus, not a comparable close.
MAX_GAP = 0.35
# Sector totals need most of the index weight; the largest movers are listed.
SECTOR_COVERAGE_PCT = 90
SECTORS_SHOWN = 6


def _ok(x) -> bool:
    return x is not None and isfinite(x)


def _pct(a, b):
    return (b - a) / a * 100 if a is not None and b is not None else None


def _state(now, prior):
    if now is None or prior is None:
        return None
    if now == 0:
        return "unchanged"
    up = now > 0
    if prior == 0:
        return "started rising" if up else "started falling"
    if up != (prior > 0):
        return "reversed up" if up else "reversed down"
    # Same direction: compare speed at the decimals the table shows. Direction above uses exact moves.
    if _round(now) == _round(prior):
        return "rising steadily" if up else "falling steadily"
    if abs(now) > abs(prior):
        return "rising faster" if up else "falling faster"
    return "slowing up" if up else "slowing down"


def _path(prices, end, window):
    """Every minute's price in the window, or None. Gaps are never filled."""
    path = [prices.get(m) for m in range(end - window, end + 1)]
    return path if all(_ok(p) and p > 0 for p in path) else None


def _volatility(prices, end, window):
    """Realised volatility: the root of the summed squared one-minute log returns, in percent."""
    path = _path(prices, end, window)
    if path is None:
        return None
    logs = [log(p) for p in path]
    return hypot(*(b - a for a, b in zip(logs, logs[1:]))) * 100


def _travel(prices, end, window):
    """Every minute's move added up, as a percent of the window's first price."""
    path = _path(prices, end, window)
    if path is None:
        return None
    return sum(abs(b - a) for a, b in zip(path, path[1:])) / path[0] * 100


def _pace(prices, end, move):
    """Rounded prior travel, change in travel (percentage points) and efficiency for one window."""
    window, travel = move["minutes"], move["travel_pct"]
    prior = _travel(prices, end - window, window)
    change = efficiency = None
    if travel is not None and prior is not None:
        # Adding zero turns a rounded -0.0 into 0.0.
        change = round(travel - prior, 2) + 0.0
    if travel:
        efficiency = min(100.0, abs(move["return_pct"]) / travel * 100)
    return _round(prior), change, _round(efficiency)


def _versus(changes, end, window, more, less):
    """How many stocks went each way against the preceding window, out of those with both."""
    known = [c for c in changes if c is not None]
    if end <= 2 * window:
        return f"unavailable, two {window}m windows need {2 * window + 1} minutes of this session"
    if not known:
        return f"unavailable, 0 of {len(changes)} stocks have every minute of both windows"
    rose, fell = sum(c > 0 for c in known), sum(c < 0 for c in known)
    value = (
        f"{rose} {more}, {fell} {less}, {len(known) - rose - fell} unchanged to 2 decimals "
        f"({len(known)} of {len(changes)} stocks comparable"
    )
    if len(known) < len(changes):
        value += f", {len(changes) - len(known)} missing minutes"
    return value + ")"


def _volatility_rows(pairs, end, window):
    """How many stocks were more volatile than in the preceding window, and what the columns mean."""
    changes = [None if None in pair else pair[0] - pair[1] for pair in pairs]
    return [
        dict(
            label=f"Volatility vs preceding {window}m",
            value=_versus(changes, end, window, "expanded", "contracted"),
        ),
        dict(
            label="Volatility",
            value="Square root of the summed squared one-minute log returns, in %, not annualised. "
            "It shows the size of moves, not their direction. Unlike travel, one large minute "
            "counts more than several small ones. Blank if any minute is missing. Past prices only.",
        ),
    ]


def _travel_rows(changes, end, window):
    """How many stocks travelled more than in the preceding window, and what the columns mean."""
    return [
        dict(
            label=f"Travel vs preceding {window}m",
            value=_versus(changes, end, window, "rose", "fell"),
        ),
        dict(
            label="Travel and efficiency",
            value="Travel adds up every minute's move, up or down. Efficiency is the net move "
            "as a share of travel: 100% went one way, 0% ended where it started, "
            "blank had no travel or missing minutes. Both describe past prices only.",
        ),
    ]


def motion(prices: dict[int, float], end: int, windows: list[int]) -> list[dict]:
    def price(minute):
        p = prices.get(minute)
        return p if _ok(p) and p > 0 else None

    out = []
    for w in windows:
        ret = travel = prior = None
        if w > 0:
            base = price(end - w)
            ret = _pct(base, price(end))
            prior = _pct(price(end - 2 * w), base)
            travel = _travel(prices, end, w)
        out.append({
            "minutes": w,
            "return_pct": ret,
            "travel_pct": travel,
            "prior_pct": prior,
            "state": _state(ret, prior),
        })
    return out


def contribution(weight_pct, index_start, return_pct):
    """Estimated signed index points; weight and index level as of the window start."""
    if not all(map(_ok, (weight_pct, index_start, return_pct))) or weight_pct < 0 or index_start <= 0:
        return None
    return index_start * weight_pct / 100 * return_pct / 100


def _sessions(db, now):
    """The latest opened session and the one before it, on an unbroken verified calendar."""
    expected = now.astimezone(IST).date()
    rows = db.execute(
        text("""
        SELECT session_date, verified,
            (session_date + opens_at) AT TIME ZONE 'Asia/Kolkata' AS opens_at,
            (session_date + closes_at) AT TIME ZONE 'Asia/Kolkata' AS closes_at
        FROM exchange_calendar_sessions
        WHERE exchange='NSE' AND segment='CM' AND session_date <= :today
          AND calendar_version=(
              SELECT max(calendar_version) FROM exchange_calendar_source_documents
              WHERE exchange='NSE' AND segment='CM' AND imported_at <= :now)
        ORDER BY session_date DESC LIMIT 15
    """),
        dict(today=expected, now=now),
    ).all()
    found = []
    for row in rows:
        if (
            not row.verified
            or row.session_date != expected
            or (row.opens_at is None) != (row.closes_at is None)
        ):
            break
        expected -= timedelta(days=1)
        if row.opens_at and row.opens_at < now:
            found.append(row)
            if len(found) == 2:
                return found
    raise ValueError("The verified NSE calendar does not cover the last two sessions.")


def _load(db, now):
    current, previous = _sessions(db, now)
    snapshot = db.execute(
        text("""
        SELECT observed_at, members FROM assistant_nifty_history
        WHERE observed_at BETWEEN :start AND :opened
        ORDER BY observed_at DESC LIMIT 1
    """),
        dict(start=current.opens_at - timedelta(days=7), opened=current.opens_at),
    ).first()
    if snapshot is None or not _valid_roster(snapshot.members, current.opens_at):
        raise ValueError(
            f"No verified NIFTY 50 membership was recorded before the {_day(current.opens_at)} open."
        )
    tokens = {m["token"]: m["symbol"] for m in snapshot.members}
    # Also adds the index token.
    daily = _candles(db, tokens, [previous], now)
    if INDEX not in tokens.values():
        raise ValueError("The NIFTY 50 index instrument is unavailable.")
    prices = {symbol: {} for symbol in tokens.values()}
    rows = db.execute(
        text("""
        SELECT instrument_token, ts, close FROM historical_candles
        WHERE instrument_token = ANY(:tokens) AND interval='minute'
          AND ts >= :opened AND ts < :closed
          AND updated_at >= ts + interval '1 minute' AND updated_at <= :now
    """),
        dict(
            tokens=list(tokens),
            opened=current.opens_at,
            closed=current.closes_at,
            now=now,
        ),
    )
    for token, ts, close in rows:
        index, offset = divmod(ts - current.opens_at, MINUTE)
        close = float(close)
        if not offset and isfinite(close) and close > 0:
            # ts is the bar start, so its close is the price one minute later.
            prices[tokens[token]][index + 1] = close
    day = previous.session_date
    closes = {s: c[day]["close"] for s, c in daily.items() if day in c}
    return dict(
        opens=current.opens_at,
        closes=current.closes_at,
        members=_members(snapshot, day, current.opens_at, daily),
        previous={s: c for s, c in closes.items() if isfinite(c) and c > 0},
        prices=prices,
        tokens={symbol: token for token, symbol in tokens.items()},
    )


def _day(stamp):
    local = stamp.astimezone(IST)
    return f"{local.day} {local:%b %Y}"


def _names(symbols):
    return ", ".join(symbols[:5]) + (", …" if len(symbols) > 5 else "")


def _endpoint(prices, symbols, last, window):
    """Newest recent minute pricing every stock at both ends, else the fewest missing."""
    best, fewest = None, symbols
    for end in range(last, max(last - MAX_LAG, window + 1) - 1, -1):
        ends = {end, end - window}
        if not ends <= prices[INDEX].keys():
            continue
        missing = [s for s in symbols if not ends <= prices[s].keys()]
        if best is None or len(missing) < len(fewest):
            best, fewest = end, missing
        if not missing:
            break
    if best is None:
        raise ValueError(
            f"Current {INDEX} minute prices are missing for the {window}-minute window."
        )
    # Tolerate a tenth of the group, or one stock, but never half of it.
    count = len(symbols)
    if len(fewest) > min(max(1, count // 10), (count - 1) // 2):
        raise ValueError(
            f"Current minute prices for the {window}-minute window are missing for "
            f"{len(fewest)} of {count} stocks: {_names(fewest)}."
        )
    return best, fewest


def _weights(members, previous, prices, minute):
    """Previous-close weights repriced to one minute, for the stocks that can be."""
    values = {}
    for m in members:
        symbol = m["symbol"]
        price, base = prices[symbol].get(minute), previous.get(symbol)
        if m["weight_pct"] is not None and price and base:
            values[symbol] = m["weight_pct"] * price / base
    total = sum(values.values())
    if len(values) < len(members):
        # An incomplete basket cannot be its own denominator. Use the index's growth.
        start, base = prices[INDEX].get(minute), previous.get(INDEX)
        if not start or not base:
            return {}
        total = 100 * start / base
    return {s: v / total * 100 for s, v in values.items()}


def factor_note(members):
    """The free-float factor dates behind the known weights. A range when they differ."""
    dates = sorted({
        m["factor_date"] for m in members
        if m.get("weight_pct") is not None and m.get("factor_date")
    })
    if not dates:
        return ""
    span = dates[0] if len(dates) == 1 else f"from {dates[0]} to {dates[-1]}"
    return f" Free-float factors dated {span}. Later changes may be missing."


def _sides(points):
    points = list(points)
    return sum(p for p in points if p > 0), sum(p for p in points if p < 0)


def _sector_points(sectors, points):
    """Largest gross movers first, so sectors that cancel out stay visible."""
    groups = {}
    for symbol, value in points.items():
        groups.setdefault(sectors[symbol] or "Unclassified", []).append(value)
    ranked = sorted(
        ((name, *_sides(values)) for name, values in groups.items()),
        key=lambda g: (g[2] - g[1], g[0]),
    )
    parts = [
        f"{name} {_signed(up + down, '')} ({_signed(up, '')} / {_signed(down, '')})"
        for name, up, down in ranked[:SECTORS_SHOWN]
    ]
    rest = ranked[SECTORS_SHOWN:]
    if rest:
        net = sum(up + down for _, up, down in rest)
        parts.append(f"{len(rest)} others {_signed(net, '')}")
    return "; ".join(parts)


def _signed(value, unit="%"):
    # Adding zero turns a rounded -0.0 into 0.0.
    return f"{round(value, 2) + 0.0:+.2f}{unit}" if value is not None else "unavailable"


def _round(value):
    return round(value, 2) if value is not None else None


def _prepare(db, recipe, now):
    # Imported here so the analysis module can import this one.
    from backend.assistant.analysis import select_members

    if now.utcoffset() is None:
        raise ValueError("now requires a timezone")
    windows = list(dict.fromkeys(recipe.get("windows") or []))
    if not 1 <= len(windows) <= 6 or any(type(w) is not int or w < 1 for w in windows):
        raise ValueError("Choose one to six windows in whole minutes.")
    direction = recipe.get("direction") or "all"
    if direction not in ("all", "gainers", "losers"):
        raise ValueError("Direction must be all, gainers or losers.")
    sector = recipe.get("sector")
    first = windows[0]

    data = _load(db, now)
    opens = data["opens"]
    sectors = {
        m["symbol"]: m.get("sector") for m in select_members(data["members"], sector)
    }
    symbols = list(sectors)
    if not symbols:
        raise ValueError("No NIFTY 50 stocks match that sector.")
    last = (min(now, data["closes"]) - opens) // MINUTE
    # The earliest close is one minute after the open. Never reach into the prior session.
    if last <= first:
        raise ValueError(
            f"The {_day(opens)} session has {last} minutes of trading, "
            f"too few for a {first}-minute window."
        )
    return data, sectors, windows, last


def run(db, recipe: dict, now: datetime) -> dict:
    return _report(recipe, now, *_prepare(db, recipe, now))


async def interactive(factory, recipe, now):
    import asyncio

    from backend.assistant.minute_history import supplement

    def prepare():
        with factory() as db:
            return _prepare(db, recipe, now)

    data, sectors, windows, last = await asyncio.to_thread(prepare)
    used, reasons = await supplement(factory, data, [INDEX, *sectors], windows, last, MAX_LAG)
    try:
        result = _report(recipe, now, data, sectors, windows, last, used)
    except ValueError as exc:
        if reasons:
            context = ""
            if now >= data["closes"]:
                context = f"The market is closed. Last session checked: {_day(data['opens'])} IST. "
            raise ValueError(context + " ".join([str(exc), *reasons])) from exc
        raise
    result["card"]["warnings"].extend(reasons)
    if reasons:
        result["summary"] += " " + " ".join(reasons)
    return result


def _report(recipe, now, data, sectors, windows, last, used_history=False):
    opens, prices, previous = data["opens"], data["prices"], data["previous"]
    direction = recipe.get("direction") or "all"
    sector = recipe.get("sector")
    symbols = list(sectors)
    first = windows[0]
    end, missing = _endpoint(prices, symbols, last, first)
    as_of = (opens + end * MINUTE).astimezone(IST)
    when = f"{as_of:%H:%M} IST on {_day(as_of)}"

    warnings = []
    if end < last:
        warnings.append(f"The latest usable common close was {as_of:%H:%M} IST. Newer prices were incomplete.")
    if now >= data["closes"]:
        warnings.append(f"The market is closed. Prices are as of {when}, not live.")
    if missing:
        warnings.append(
            f"Partial result: {len(missing)} of {len(symbols)} stocks lack minute prices "
            f"for this window and are excluded: {_names(missing)}."
        )
    jumped = [
        s
        for s, c in previous.items()
        if prices[s] and abs(prices[s][min(prices[s])] / c - 1) > MAX_GAP
    ]
    previous = {s: c for s, c in previous.items() if s not in jumped}
    shown = [s for s in jumped if s in sectors]
    if shown:
        warnings.append(
            f"Day change and points are omitted for {_names(shown)}: the first price is over "
            f"{MAX_GAP:.0%} from the previous close, possibly a corporate action."
        )
    skipped = [w for w in windows if end <= w]
    if skipped:
        warnings.append(
            f"Not enough of this session has traded for: {', '.join(f'{w}m' for w in skipped)}."
        )
        windows = [w for w in windows if w not in skipped]

    index = motion(prices[INDEX], end, windows)
    moves = {s: motion(prices[s], end, windows) for s in symbols}
    rows = []
    unweighted = partial = False
    for i, w in enumerate(windows):
        returns = [moves[s][i]["return_pct"] for s in symbols]
        priced = [r for r in returns if r is not None]
        up, down = sum(r > 0 for r in priced), sum(r < 0 for r in priced)
        breadth = (up, down, len(priced) - up - down)
        if i == 0:
            headline = breadth
        rows.append(
            dict(
                label=f"Breadth, {w}m",
                value="{} up, {} down, {} unchanged".format(*breadth)
                + f" ({len(priced)} of {len(symbols)} priced)",
            )
        )
        nifty = index[i]
        rows.append(
            dict(
                label=f"{INDEX}, {w}m",
                value=f"{_signed(nifty['return_pct'])} net, "
                + (
                    f"{nifty['travel_pct']:.2f}% travelled, "
                    if nifty["travel_pct"] is not None
                    else "travel unavailable, "
                )
                + f"{_signed(nifty['prior_pct'])} in the preceding {w}m",
            )
        )
        start = prices[INDEX].get(end - w)
        weights = _weights(data["members"], previous, prices, end - w)
        contributions = {
            s: contribution(weights.get(s), start, r) for s, r in zip(symbols, returns)
        }
        covered = {s: p for s, p in contributions.items() if p is not None}
        coverage = sum(weights[s] for s in covered)
        if i == 0:
            points, primary_weights = contributions, weights
        if not covered:
            unweighted = True
            continue
        gained, lost = _sides(covered.values())
        value = (
            f"{_signed(gained, '')} positive, {_signed(lost, '')} negative, "
            f"{_signed(gained + lost, '')} net from {len(covered)} of {len(symbols)} stocks, "
            f"{coverage:.1f}% of index weight"
        )
        if len(covered) == len(data["members"]):
            actual = prices[INDEX][end] - start
            value += (
                f"; {INDEX} actual {_signed(actual, '')}, "
                f"residual {_signed(actual - gained - lost, '')}"
            )
        partial |= len(covered) < len(symbols)
        rows.append(dict(label=f"Estimated points, {w}m", value=value))
        if i == 0 and not sector and coverage >= SECTOR_COVERAGE_PCT:
            rows.append(
                dict(
                    label=f"Sector points, {w}m: net (positive / negative)",
                    value=_sector_points(sectors, covered),
                )
            )

    pace = {s: _pace(prices[s], end, moves[s][0]) for s in symbols}
    rows.extend(_travel_rows([change for _, change, _ in pace.values()], end, first))
    # Rounded once, so the table, the cohort and the count always agree.
    volatility = {
        s: tuple(_round(_volatility(prices[s], at, first)) for at in (end, end - first))
        for s in symbols
    }
    rows.extend(_volatility_rows(volatility.values(), end, first))

    if unweighted:
        warnings.append(
            "Point contributions are omitted where dated weights or prices are incomplete."
        )
    if partial:
        warnings.append(
            "Some point totals exclude stocks without a price or weight, "
            "so they are not compared with the index move."
        )
    if any(p is not None for p in points.values()):
        warnings.append(
            "Point contributions are estimates from previous-close free-float weights, "
            "repriced to each window's start." + factor_note(data["members"])
        )

    sign = {"gainers": 1, "losers": -1}.get(direction)
    cohort = [
        dict(
            symbol=s,
            return_pct=moves[s][0]["return_pct"],
            day_pct=_pct(previous.get(s), prices[s][end]),
            volatility_pct=volatility[s][0],
            prior_volatility_pct=volatility[s][1],
        )
        for s in symbols
        if s not in missing
        and (sign is None or moves[s][0]["return_pct"] * sign > 0)
    ]
    cohort.sort(key=lambda m: (-m["return_pct"] * (sign or 1), m["symbol"]))
    if any(m["day_pct"] is None and m["symbol"] not in jumped for m in cohort):
        warnings.append("Day change is blank where the previous close is missing.")
    if any(moves[m["symbol"]][0]["travel_pct"] is None for m in cohort):
        warnings.append("Travel is blank where a minute inside the window is missing.")

    scope = f"{INDEX} {sector}" if sector else INDEX
    summary = (
        f"In the {first} minutes from {as_of - first * MINUTE:%H:%M} to {when}, "
        f"{headline[0]} of {sum(headline)} "
        f"{'priced ' if missing else ''}{scope} stocks "
        f"rose, {headline[1]} fell and {headline[2]} were unchanged. "
        + (
            f"{len(missing)} of {len(symbols)} could not be priced. "
            if missing
            else ""
        )
        + f"{INDEX} moved {_signed(index[0]['return_pct'])}."
    )
    return dict(
        summary=summary,
        card=dict(
            title=f"{scope} {'breadth' if sign is None else direction}, {first} minutes",
            source="NSE minute candles with Kite history" if used_history else "Stored NSE minute candles",
            as_of=as_of.isoformat(),
            rows=rows,
            warnings=warnings,
            table=dict(
                columns=[
                    "Stock",
                    "Sector",
                    f"{first}m %",
                    "Day %",
                    f"Preceding {first}m %",
                    "Travel %",
                    "Motion",
                    "Weight %",
                    "Est. points",
                    *(f"{w}m %" for w in windows[1:]),
                    "Prior travel %",
                    "Travel change pp",
                    "Efficiency %",
                    "Volatility %",
                    "Prior volatility %",
                ],
                rows=[
                    [
                        m["symbol"],
                        sectors[m["symbol"]],
                        _round(m["return_pct"]),
                        _round(m["day_pct"]),
                        _round(move[0]["prior_pct"]),
                        _round(move[0]["travel_pct"]),
                        move[0]["state"],
                        _round(primary_weights.get(m["symbol"])),
                        _round(points[m["symbol"]]),
                        *(_round(x["return_pct"]) for x in move[1:]),
                        *pace[m["symbol"]],
                        *volatility[m["symbol"]],
                    ]
                    for m in cohort
                    for move in [moves[m["symbol"]]]
                ],
            ),
        ),
        cohort=cohort,
    )

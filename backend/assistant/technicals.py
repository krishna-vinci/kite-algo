"""Technical indicators and safe derived columns for generic stocks."""
import ast
import math
import operator
import re
from datetime import datetime
from graphlib import CycleError, TopologicalSorter
from keyword import iskeyword

from sqlalchemy import text as sql

from backend.assistant import market_history, nifty_report
from backend.assistant.intraday import _day, _names, factor_note
from backend.market.market_hours import IST

MAX_COLUMNS, MAX_LENGTH, MAX_NODES, MAX_CONSTANT = 6, 200, 100, 1e12
OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub,
    ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.UAdd: operator.pos, ast.USub: operator.neg,
    ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge,
    ast.Eq: operator.eq, ast.NotEq: operator.ne,
}
ALLOWED = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Compare, ast.Load, *OPS)


def _number(value):
    """Return a bool or finite float; anything else is missing."""
    if isinstance(value, bool):
        return value
    if not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _ema(prices: list[float], period: int) -> float | None:
    if len(prices) < period:
        return None
    value, alpha = sum(prices[:period]) / period, 2 / (period + 1)
    for price in prices[period:]:
        value += alpha * (price - value)
    return _number(value)


def _rsi(prices: list[float], period: int) -> float | None:
    if len(prices) <= period:
        return None
    changes = [b - a for a, b in zip(prices, prices[1:])]
    gain = sum(max(c, 0.0) for c in changes[:period]) / period
    loss = sum(max(-c, 0.0) for c in changes[:period]) / period
    for change in changes[period:]:
        gain = (gain * (period - 1) + max(change, 0.0)) / period
        loss = (loss * (period - 1) + max(-change, 0.0)) / period
    total = gain + loss
    return _number(100 * gain / total) if total else 50.0  # flat is neutral


def indicators(closes: list[float | None], emas: list[int], rsi: int,
               lookback: int) -> dict[str, float | None]:
    if any(type(n) is not int or n < 1 for n in (*emas, rsi, lookback)):
        raise ValueError("periods must be positive integers")
    prices = [_number(close) for close in closes]
    # EMA and RSI use only the unbroken run ending at the latest date.
    start = max((i + 1 for i, p in enumerate(prices) if p is None), default=0)
    run = prices[start:]
    close = prices[-1] if prices else None
    # Return compares exact dates; a missing endpoint is never substituted.
    base = prices[-1 - lookback] if len(prices) > lookback else None
    result = {"close": close}
    result.update({f"ema{period}": _ema(run, period) for period in emas})
    result[f"rsi{rsi}"] = _rsi(run, rsi)
    result["return_pct"] = (
        None if close is None or not base else _number((close / base - 1) * 100))
    return result


def _parse(name: str, text: str, known: set[str]) -> ast.expr:
    if not isinstance(text, str) or len(text) > MAX_LENGTH:
        raise ValueError(f"{name}: formula must be text up to {MAX_LENGTH} characters")
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise ValueError(f"{name}: invalid syntax") from exc
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_NODES:
        raise ValueError(f"{name}: formula too complex")
    for node in nodes:
        if isinstance(node, ast.Name):
            if node.id not in known:
                raise ValueError(f"{name}: unknown field {node.id!r}")
        elif isinstance(node, ast.Constant):
            if type(node.value) not in (int, float) or abs(node.value) > MAX_CONSTANT:
                raise ValueError(f"{name}: invalid constant")
        elif not isinstance(node, ALLOWED):
            raise ValueError(f"{name}: unsupported {type(node).__name__}")
    return tree.body


def _compile(formulas: dict[str, str], fields: set[str]) -> dict[str, ast.expr]:
    """Validate formulas and return their trees in dependency order."""
    if len(formulas) > MAX_COLUMNS:
        raise ValueError(f"at most {MAX_COLUMNS} derived columns allowed")
    for name in formulas:
        if (not isinstance(name, str) or not name.isascii()
                or not name.isidentifier() or iskeyword(name)):
            raise ValueError(f"invalid column name {name!r}")
        if name in fields:
            raise ValueError(f"column {name!r} already exists")
    known = set(fields) | set(formulas)
    trees = {name: _parse(name, text, known) for name, text in formulas.items()}
    graph = {name: {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} & set(trees)
             for name, tree in trees.items()}
    try:
        return {name: trees[name] for name in TopologicalSorter(graph).static_order()}
    except CycleError as exc:
        raise ValueError(f"formula cycle: {' -> '.join(exc.args[1])}") from exc


def _evaluate(node: ast.expr, values: dict):
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        return _number(values[node.id])
    if isinstance(node, ast.UnaryOp):
        parts = [node.operand]
    elif isinstance(node, ast.BinOp):
        parts = [node.left, node.right]
    else:
        parts = [node.left, *node.comparators]
    args = [_evaluate(part, values) for part in parts]
    if None in args:
        return None
    if isinstance(node, ast.Compare):
        return all(OPS[type(op)](a, b) for op, a, b in zip(node.ops, args, args[1:]))
    try:
        return _number(OPS[type(node.op)](*args))
    except ZeroDivisionError:
        return None


def validate_formulas(formulas: dict[str, str], fields: set[str]) -> None:
    _compile(formulas, fields)


def calculate(formulas: dict[str, str], values: dict) -> dict:
    scope = dict(values)
    for name, tree in _compile(formulas, set(values)).items():
        scope[name] = _evaluate(tree, scope)
    return {name: scope[name] for name in formulas}


DEFAULTS = {"sector": None, "emas": [8, 16, 50], "rsi": 14, "lookback": 30, "formulas": {}}
MAX_EMAS, MAX_PERIOD = 6, 200
MAX_LOOKBACK = 50  # market_history loads dated members for 50 daily moves
MAX_JUMP = 0.35  # same unexplained-jump limit as nifty_report._series
LISTED = 5  # contributors named on each side; the table has them all


def _whole(value, low, high):
    return type(value) is int and low <= value <= high


def _settings(recipe):
    """Validate a daily recipe before any database read."""
    if not isinstance(recipe, dict):
        raise ValueError("Analysis settings must be an object.")
    if set(recipe) - set(DEFAULTS):
        raise ValueError(f"Unknown analysis setting. Use {', '.join(DEFAULTS)}.")
    settings = {**DEFAULTS, **recipe}
    sector, emas, formulas = settings["sector"], settings["emas"], settings["formulas"]
    if sector is not None and (not isinstance(sector, str) or not sector.strip()):
        raise ValueError("Sector must be a name or empty for all stocks.")
    if (not isinstance(emas, list) or len(emas) > MAX_EMAS
            or not all(_whole(n, 2, MAX_PERIOD) for n in emas)
            or len(set(emas)) != len(emas)):
        raise ValueError(
            f"Use up to {MAX_EMAS} different EMA periods from 2 to {MAX_PERIOD}.")
    if not _whole(settings["rsi"], 2, MAX_PERIOD):
        raise ValueError(f"RSI period must be from 2 to {MAX_PERIOD}.")
    if not _whole(settings["lookback"], 1, MAX_LOOKBACK):
        raise ValueError(f"Lookback must be from 1 to {MAX_LOOKBACK} sessions.")
    if not isinstance(formulas, dict):
        raise ValueError("Formulas must map column names to expressions.")
    validate_formulas(formulas, {
        "close", *(f"ema{n}" for n in emas), f"rsi{settings['rsi']}",
        "return_pct", "weight_pct", "points"})
    return sector, emas, settings["rsi"], settings["lookback"], formulas


def _latest_close(db, now):
    """Latest completed session and its close, only with a gapless calendar to today."""
    session = market_history.last_completed(db, now)
    today = now.astimezone(IST).date()
    row = db.execute(
        sql("""
        SELECT count(*) AS days, max((session_date + closes_at) AT TIME ZONE 'Asia/Kolkata')
            FILTER (WHERE session_date=:session) AS closed
        FROM exchange_calendar_sessions
        WHERE exchange='NSE' AND segment='CM' AND verified
          AND session_date BETWEEN :session AND :today
          AND calendar_version=(
              SELECT max(calendar_version) FROM exchange_calendar_source_documents
              WHERE exchange='NSE' AND segment='CM' AND imported_at <= :now)
    """),
        dict(session=session, today=today, now=now),
    ).one()
    if row.days != (today - session).days + 1 or row.closed is None:
        raise ValueError("The NSE calendar is incomplete, so the latest close is unconfirmed.")
    return session, row.closed


def _closes(series, days):
    """Closes by session. Prices before an unexplained jump are not comparable."""
    closes, prior = [], None
    for day in days:
        close = series[day][0]
        if close and prior and abs(close / prior - 1) > MAX_JUMP:
            closes = [None] * len(closes)
        closes.append(close)
        prior = close or prior
    return closes


def _total(values):
    return None if None in values else sum(values)


def _text(value, style="+,.2f", suffix=""):
    return "unavailable" if value is None else f"{value:{style}}{suffix}"


def _passing(flags):
    known = [flag for flag in flags if flag is not None]
    return f"{sum(known)} of {len(known)} known" if known else "unavailable"


def _alignment(values, emas):
    """Up when close > shortest EMA > ... > longest EMA, down when fully reversed."""
    line = [values["close"], *(values[f"ema{n}"] for n in sorted(emas))]
    if None in line:
        return None
    # Compare the figures as shown, so equal ones never count as an order.
    line = [round(value, 4) for value in line]
    pairs = list(zip(line, line[1:]))
    if all(a > b for a, b in pairs):
        return "Up"
    return "Down" if all(a < b for a, b in pairs) else "Mixed"


def _alignment_text(states, emas):
    known = [state for state in states if state]
    if not known:
        return "unavailable"
    order = " > ".join(["close", *(f"EMA {n}" for n in sorted(emas))])
    return (f"{known.count('Up')} up ({order}), {known.count('Down')} down (reverse order), "
            f"{known.count('Mixed')} mixed; {len(known)} of {len(states)} stocks known")


def _contributors(points, sign):
    """Stocks on one side of zero, largest first. Unknown points are never counted as zero."""
    side = sorted(((s, p) for s, p in points.items() if p is not None and p * sign > 0),
                  key=lambda item: (-abs(item[1]), item[0]))
    text = _passing([None if p is None else p * sign > 0 for p in points.values()])
    if side:
        text += ": " + ", ".join(f"{s} {_text(p)}" for s, p in side[:LISTED])
    return text + (f", {len(side) - LISTED} more" if len(side) > LISTED else "")


# Daily columns shown beside intraday moves, in this order. All but the EMAs and alignment are required once.
DAILY = ("Close", r"EMA \d+", r"RSI \d+", "EMA alignment", r"Return % \(\d+\)", r"Points \(\d+\)")
PARTIAL = "stocks have unavailable values"


def _records(card, key):
    """Table rows by stock. A repeated column or stock could pair the wrong values."""
    columns, rows = card["table"]["columns"], card["table"]["rows"]
    names = [row[columns.index(key)] for row in rows]
    if (any(len(row) != len(columns) for row in rows)
            or any(len(set(found)) < len(found) for found in (columns, names))
            or not all(isinstance(n, str) and n.strip() for n in (*columns, *names))):
        raise ValueError(f"unusable {key} table")
    return columns, {name: dict(zip(columns, row)) for name, row in zip(names, rows)}


def with_daily(movement: dict, daily: dict) -> dict:
    """An intraday result with daily-close indicators for exactly the stocks it lists.

    The intraday time, order, cohort and figures stay as they are. The daily close must not be
    later than the intraday prices. Whole-index daily counts are left out: they cover other stocks.
    """
    try:
        card, close = movement["card"], daily["card"]
        until, closed = (datetime.fromisoformat(c["as_of"]) for c in (card, close))
        columns, moves = _records(card, "Stock")
        offered, values = _records(close, "Symbol")
        if [m["symbol"] for m in movement["cohort"]] != list(moves):
            raise ValueError("cohort and table differ")
        source = f"{card['source'].rstrip('.')}. Daily columns: {close['source']}"
        summary, rows, warnings = movement["summary"], [*card["rows"]], [*card["warnings"]]
        notes = [f"Daily columns: {w}" for w in close["warnings"] if PARTIAL not in w]
    except (AttributeError, LookupError, TypeError, ValueError) as exc:
        raise ValueError("The intraday or daily result is unavailable or malformed.") from exc
    if None in (until.utcoffset(), closed.utcoffset()) or closed > until:
        raise ValueError("The daily close is not confirmed to be at or before the intraday prices.")

    kinds = [[c for c in offered if re.fullmatch(kind, c)] for kind in DAILY]
    added = [c for kind in kinds for c in kind]
    if (any(len(kinds[i]) != 1 for i in (0, 2, 4, 5)) or set(added) & set(columns)
            or set(offered) - {"Symbol", "Weight %", *added}):
        raise ValueError("Only the standard daily columns can be added, without formulas.")
    for record in values.values():
        for name in added:
            value = record[name]
            valid = (value in ("Up", "Down", "Mixed") if name == "EMA alignment"
                     else not isinstance(value, bool) and _number(value) is not None)
            if value is not None and not valid:
                raise ValueError(f"The daily {name} values are malformed.")

    blank = dict.fromkeys(added)
    found = {symbol: values.get(symbol, blank) for symbol in moves}
    known = sum(record["Close"] is not None for record in found.values())
    if moves and not known:
        raise ValueError("No daily close is available for the listed stocks.")
    when = f"{closed.astimezone(IST):%H:%M} IST on {_day(closed)}"
    rows += [
        dict(label="Daily columns",
             value=f"{', '.join(added)}: from the close at {when}, not the intraday move"),
        dict(label="Daily coverage", value=f"{known} of {len(moves)} listed stocks have that close"),
    ]
    if missing := [symbol for symbol in moves if symbol not in values]:
        warnings.append(f"No daily record for {_names(missing)}. Their daily columns are blank.")
    gaps = [s for s in moves if s in values and None in [found[s][name] for name in added]]
    if gaps:
        warnings.append(f"Some daily values are unavailable for {_names(gaps)}.")
    return {
        **movement,
        "summary": f"{summary} Daily indicators are from the close at {when}, "
                   f"known for {known} of {len(moves)} listed stocks.",
        "card": {
            **card, "source": f"{source} Daily close: {when}.", "rows": rows, "warnings": warnings + notes,
            "table": {**card["table"], "columns": [*columns, *added], "rows": [
                [*move.values(), *(found[symbol][name] for name in added)]
                for symbol, move in moves.items()]},
        },
    }


def _cell(value):
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return None if value is None else round(value, 4)


def run(db, recipe: dict, now: datetime) -> dict:
    """Daily close table for current NIFTY 50 members from stored observations."""
    # Imported here because analysis dispatches to this module.
    from backend.assistant.analysis import select_members

    sector, emas, rsi, lookback, formulas = _settings(recipe)
    session, closed = _latest_close(db, now)
    data = market_history.load_history(db, as_of=now, session=session)
    days = data["sessions"]
    members = {day: nifty_report._basket(data["members"].get(day, []))
               for day in days[-lookback:]}
    current = members[session]
    if not current or not all(m.get("confirmed_at") for m in current):
        raise ValueError(f"NIFTY 50 membership is not verified for {session}.")
    selected = select_members(current, sector)
    if not selected:
        raise ValueError("No current NIFTY 50 stocks match that sector.")
    selected = sorted(selected, key=lambda m: (-(m["weight_pct"] or 0), m["symbol"]))

    index = nifty_report._INDEX
    symbols = {m["symbol"] for rows in members.values() for m in rows} | {index}
    series = {s: nifty_report._series(data["candles"].get(s, {}), days) for s in symbols}
    window = nifty_report._attribution(days, members, series, lookback)
    latest = nifty_report._attribution(days, members, series, 1)

    stocks, table = [], []
    for member in selected:
        symbol = member["symbol"]
        values = indicators(_closes(series[symbol], days), emas, rsi, lookback)
        values.update(weight_pct=member["weight_pct"], points=window["points"].get(symbol))
        stocks.append(values)
        derived = calculate(formulas, values)
        table.append([symbol, *map(_cell, (*values.values(), *derived.values()))])

    # With one EMA, "Above EMA" already says the same.
    aligned = [_alignment(v, emas) for v in stocks] if len(emas) > 1 else []
    for row, state in zip(table, aligned):
        row.append(state)
    contributions = {m["symbol"]: v["points"] for m, v in zip(selected, stocks)}

    weight = _total([v["weight_pct"] for v in stocks])
    points = _total([v["points"] for v in stocks])
    moves = [series[m["symbol"]][session][2] for m in selected]
    benchmark = indicators(_closes(series[index], days), [], rsi, lookback)
    advancing = _passing([None if move is None else move > 0 for move in moves])
    rows = [
        ("Stocks", f"{len(selected)} of {len(current)}"),
        ("Return basis", f"{days[-1 - lookback]} to {session} closes"
            if len(days) > lookback else "unavailable"),
        ("Index weight", _text(weight, ",.2f", "%")),
        ("Advancing, latest session", advancing),
        *((f"Above EMA {n}", _passing([
            None if None in (v["close"], v[f"ema{n}"]) else v["close"] > v[f"ema{n}"]
            for v in stocks])) for n in emas),
        *([("EMA alignment", _alignment_text(aligned, emas))] if aligned else []),
        (f"NIFTY 50 return, {lookback} sessions", _text(benchmark["return_pct"], suffix="%")),
        ("Estimated points, latest session",
            _text(_total([latest["points"].get(m["symbol"]) for m in selected]))),
        (f"Estimated points, {lookback} sessions", _text(points)),
        (f"Positive estimated points, {lookback} sessions", _contributors(contributions, 1)),
        (f"Negative estimated points, {lookback} sessions", _contributors(contributions, -1)),
    ]

    warnings = [
        "Index points are estimates from previous-close weights. Recent entrants count only "
        "from entry. Corporate-action adjustments are unverified."
        + factor_note(m for day_rows in members.values() for m in day_rows)]
    if window["covered_sessions"] < lookback:
        warnings.append(
            f"Dated weights and prices are complete for {window['covered_sessions']} of "
            f"{lookback} sessions. Affected points are unavailable.")
    if weight is None:
        warnings.append("Current index weights are unavailable.")
    gaps = sum(any(value is None for key, value in v.items()
                   if key not in ("weight_pct", "points")) for v in stocks)
    if gaps:
        warnings.append(
            f"{gaps} of {len(stocks)} {PARTIAL} from missing closes, "
            "unexplained price jumps or short history.")

    confirmed = min(datetime.fromisoformat(m["confirmed_at"]) for m in current)
    name = f"NIFTY 50 {sector.strip()}" if sector else "NIFTY 50"
    return {
        "pending_close": session == now.astimezone(IST).date() and now.astimezone(IST).hour < 22
            and any(series[s][session][0] is None for s in [index, *(m["symbol"] for m in selected)]),
        "summary": f"{name} at the {session} close: {len(selected)} stocks. "
                   f"Advancing: {advancing}. "
                   f"Estimated points over {lookback} sessions: {_text(points)}.",
        "card": {
            "title": f"{name} daily technicals",
            "source": "Stored NSE daily closes. Membership confirmed "
                      f"{confirmed.astimezone(IST).date()}.",
            "as_of": closed.astimezone(IST).isoformat(),
            "rows": [{"label": label, "value": value} for label, value in rows],
            "warnings": warnings,
            "table": {
                "columns": ["Symbol", "Close", *(f"EMA {n}" for n in emas), f"RSI {rsi}",
                            f"Return % ({lookback})", "Weight %", f"Points ({lookback})",
                            *formulas, *(["EMA alignment"] if aligned else [])],
                "rows": table,
            },
        },
    }

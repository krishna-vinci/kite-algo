"""Public, read-only price comparisons through the same candle service as market_candles."""

import asyncio
from datetime import date, datetime, time, timedelta
import math
import re

from sqlalchemy import text

from backend.assistant import store, technicals
from backend.market import candles, returns
from backend.market.envelope import (
    MarketInputError,
    MarketResult,
    MarketSourceUnavailable,
)
from backend.market.market_hours import IST

_MONTHS = "january february march april may june july august september october november december".split()
_MONTH = "|".join([*_MONTHS, *(name[:3] for name in _MONTHS)])
DATE = rf"\b(?:\d{{4}}-\d{{2}}-\d{{2}}|(?i:{_MONTH})\s+\d{{1,2}}(?:,?\s+\d{{4}})?)\b"
DAYS = r"\b(?:past|last|previous|over)\s+(\d{1,4})\s+(?:calendar )?days?\b"
STEP = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "1D": 1440}
INTERVAL = r"\b(?:(\d+)[ -]?(min(?:ute)?s?|m|hours?|hr|h)|hourly|daily)\b"
HELP = "Give an NSE ticker, interval and dates, for example INFY hourly RSI 14 over the last 30 days."
UNVERIFIED = (
    "Saved daily bars are unverified. Older prices may not be adjusted for splits or bonuses, "
    "and the latest close may be the final traded minute, not the official close. "
    "Treat these prices, returns and indicators as provisional."
)


def requested(text, scope):
    """Specific instruments only. A constituent screen has a separate, dated universe."""
    if not re.search(DAYS, text, re.I) or re.search(
        r"\b(?:news|headlines?|straddles?|stocks|members|breadth|contribut\w*)\b",
        text,
        re.I,
    ):
        return False
    return bool(
        re.search(r"\b(?:candles?|ohlc|prices?|hourly|daily|returns?)\b", text, re.I)
        or scope not in ("NIFTY", "BANKNIFTY")
        and re.search(r"\b(?:ema|rsi)\b", text, re.I)
    )


def _calendar_day(value, year):
    if "-" in value:
        return date.fromisoformat(value)
    month, day, *explicit = value.replace(",", "").split()
    number = next(i for i, name in enumerate(_MONTHS, 1) if name.startswith(month))
    return date(int(explicit[0]) if explicit else year, number, int(day))


def window(question, now):
    words = question.lower()
    dates, days = re.findall(DATE, words), re.findall(DAYS, words)
    today = now.astimezone(IST).date()
    if re.search(
        r"\b(?:yesterday|today|tomorrow|weeks?|months?|years?|sessions?|since|ytd|ist|utc|weekly|monthly)\b|\d:\d",
        words,
    ):
        raise ValueError(
            "Use explicit start and end dates in YYYY-MM-DD format. I can check full dates in IST."
        )
    if len(dates) == 2 and not re.search(
        r"\b(?:from|between|to|through|until)\b", words
    ):
        raise ValueError(
            "Do you mean a continuous range? Say ‘from YYYY-MM-DD to YYYY-MM-DD’ to include the dates in between."
        )
    if len(dates) in (1, 2) and not days:
        try:
            # Show the resolved year in the result. Never silently roll future dates back.
            last = _calendar_day(dates[-1], today.year)
            first = _calendar_day(dates[0], last.year)
        except ValueError:
            raise ValueError("Use valid calendar dates in YYYY-MM-DD format.") from None
    elif len(days) == 1 and not dates and int(days[0]):
        last = today - timedelta(days=1)
        first = today - timedelta(days=int(days[0]))
    else:
        raise ValueError(HELP)
    if first > last or last >= today:
        raise ValueError(
            "Use an ordered range of completed dates ending before today in IST."
        )
    intervals = set()
    for match in re.finditer(INTERVAL, words):
        n, unit = match.groups()
        minutes = (
            int(n) * (60 if unit.startswith("h") else 1)
            if n
            else (60 if match[0] == "hourly" else 1440)
        )
        step = next((i for i, length in STEP.items() if length == minutes), None)
        if not step or re.search(r"(?:last|past|previous)\s*$", words[: match.start()]):
            raise ValueError(
                "Supported candle intervals are 1m, 5m, 15m, 1h and daily. " + HELP
            )
        intervals.add(step)
    if not intervals and re.search(
        r"\b(?:intraday|mins?|minutes?|hours?|hour|seconds?|ticks?)\b", words
    ):
        raise ValueError("Specify a candle interval of 1m, 5m, 15m or 1h.")
    if len(intervals) > 1:
        raise ValueError("Choose one candle interval for this comparison.")
    interval = next(iter(intervals), "1D")
    if (last - first).days >= candles.MAX_SPAN_DAYS[interval]:
        raise ValueError(
            f"Shorten the range to at most {candles.MAX_SPAN_DAYS[interval]} calendar days for {interval}."
        )
    return (
        interval,
        datetime.combine(first, time.min, IST),
        datetime.combine(last, time.max, IST),
    )


def _periods(question):
    if re.search(
        r"\b(?:macd|vwap|sma|adx|bollinger|supertrend|oi|iv|volume|ohlcv|options?|straddles?|strangles?)\b",
        question,
        re.I,
    ):
        raise ValueError(
            "This price tool covers OHLC, close-to-close changes, EMA and RSI. Other metrics need a separate source or calculation."
        )
    emas = []
    for group in re.findall(
        r"\bemas?\s*\(?([0-9]+(?:\s*[,/]\s*[0-9]+)*)", question, re.I
    ):
        emas.extend(map(int, re.findall(r"\d+", group)))
    if not emas and re.search(r"\bemas?\b", question, re.I):
        raise ValueError("Specify the EMA period, for example EMA 20.")
    rsi = re.findall(r"\brsi\s*\(?(\d*)", question, re.I)
    if (
        len(rsi) > 1
        or len(emas) > 6
        or any(not 2 <= int(p or 14) <= 200 for p in [*emas, *rsi])
    ):
        raise ValueError("Use up to six EMAs and one RSI, with periods from 2 to 200.")
    return emas, int(rsi[0] or 14) if rsi else None


class Unavailable(Exception):
    """A safe description to show for an individual price source."""


async def _stored_daily(factory, deps, symbol, start, end):
    """Unverified saved days. Show UNVERIFIED with them. Never write to the shared market cache."""
    if not factory:
        return []
    token = await deps.kite.resolve_token(symbol)

    def read():
        with factory() as db:
            rows = db.execute(
                text("""SELECT ts, open, high, low, close FROM historical_candles
                        WHERE instrument_token=:token AND interval='day'
                          AND ts BETWEEN :start AND :end ORDER BY ts LIMIT 2001"""),
                dict(token=token, start=start, end=end),
            ).all()
        if len(rows) > candles.MAX_BARS:
            return []
        return [
            dict(t=ts.astimezone(IST).isoformat(), o=o, h=h, l=low, c=c)
            for ts, o, h, low, c in rows
        ]

    return await asyncio.to_thread(read)


async def _one(deps, symbol, interval, start, end, emas, rsi, factory):
    stored = False
    try:
        result = await candles.get_candles(deps, symbol, interval, start, end)
        if result.stale or result.warnings:
            raise Unavailable(
                "The candle response was stale or truncated. Retry with a shorter range."
            )
        bars = result.data
    except MarketInputError:
        raise Unavailable(
            "Check the NSE symbol and supported candle interval."
        ) from None
    except MarketSourceUnavailable as exc:
        bars = (
            await _stored_daily(factory, deps, symbol, start, end)
            if interval == "1D"
            else []
        )
        if not bars:
            reason = (
                "Kite returned no candles"
                if "no candles" in str(exc)
                else "The Kite history request failed"
            )
            raise Unavailable(
                f"{reason} for {interval} bars ({start:%Y-%m-%d} to {end:%Y-%m-%d}). "
                "Check the broker session, symbol and trading dates, then retry."
            ) from None
        stored = True
    prices = {}
    for row in bars:
        try:
            t = datetime.fromisoformat(row["t"])
            t = t.astimezone(IST) if t.tzinfo else t.replace(tzinfo=IST)
            ohlc = tuple(float(row[key]) for key in "ohlc")
            if any(isinstance(row[k], bool) for k in "ohlc") or not start <= t <= end:
                raise ValueError
            if (
                not all(math.isfinite(v) and v > 0 for v in ohlc)
                or ohlc[1] != max(ohlc)
                or ohlc[2] != min(ohlc)
            ):
                raise ValueError
            if prices.setdefault(t, ohlc) != ohlc:
                raise ValueError
        except (TypeError, ValueError, KeyError, OverflowError):
            raise Unavailable(
                "Candle timestamps or values could not be verified. Check the data source."
            ) from None
    if not prices:
        raise Unavailable(
            "No bars in the requested range. Check the listing and session dates."
        )
    stamps = sorted(prices)
    series = [prices[t][3] for t in stamps]
    values = technicals.indicators(series, emas, rsi or 14, max(1, len(series) - 1))
    fmt = "%Y-%m-%d" if interval == "1D" else "%Y-%m-%d %H:%M"
    label = f"{symbol} · {interval} · {len(series)} bars · {stamps[0]:{fmt}} to {stamps[-1]:{fmt}} IST"
    if stored:
        label += " · unverified saved bars"
    parts = [
        f"open {prices[stamps[0]][0]:g}",
        f"high {max(v[1] for v in prices.values()):g}",
        f"low {min(v[2] for v in prices.values()):g}",
        f"close {series[-1]:g}",
    ]
    if len(series) > 1:
        parts.append(f"first to last close {values['return_pct']:+.2f}%")
    for key, required in [(f"ema{p}", p) for p in emas] + (
        [(f"rsi{rsi}", rsi + 1)] if rsi else []
    ):
        value = values[key]
        parts.append(
            f"{key.upper()} {value:.2f}"
            if value is not None
            else f"{key.upper()} needs {required} bars"
        )
    return dict(label=label, value=", ".join(parts)), stamps[-1], stored


async def report(deps, symbols, question, now, factory=None):
    interval, start, end = window(question, now)
    emas, rsi = _periods(question)
    results = await asyncio.gather(
        *(
            _one(deps, symbol, interval, start, end, emas, rsi, factory)
            for symbol in symbols
        ),
        return_exceptions=True,
    )
    rows, times, warnings, sources = [], [], [], set()
    for symbol, result in zip(symbols, results):
        if isinstance(result, asyncio.CancelledError):
            raise result
        if isinstance(result, Exception):
            reason = (
                str(result)
                if isinstance(result, Unavailable)
                else "History unavailable. Retry this symbol separately."
            )
            warnings.append(f"{symbol} — {reason}")
        else:
            row, ts, stored = result
            if stored:
                warnings.append(
                    f"{symbol} — Kite unavailable. Using saved daily bars for the dates shown."
                )
            rows.append(row)
            times.append(ts)
            sources.add(
                "Saved daily bars (unverified)" if stored else "Kite historical candles"
            )
    if not rows:
        raise ValueError(" ".join(warnings))
    # Before the figures, so a shortened model digest still carries it.
    caution = [UNVERIFIED] if "Saved daily bars (unverified)" in sources else []
    title = f"Historical prices · {start:%Y-%m-%d} to {end:%Y-%m-%d}"
    note = "Uses returned bars only. Gaps and corporate actions are not independently verified."
    summary = "\n".join(
        [
            title,
            *caution,
            *(f"{r['label']} — {r['value']}" for r in rows),
            *warnings,
            note,
        ]
    )
    return dict(
        title=title,
        source=" · ".join(sorted(sources)),
        rows=rows,
        as_of=min(times).isoformat(),
        warnings=[*caution, *warnings, note],
    ), summary


def _requested_periods(text):
    """Verify each model-selected window against the question. Lower-case m means minutes."""
    if re.search(r"\b\d+m\b", text):
        return set()
    words = re.sub(r"\bone\b", "1", text.lower())
    words = re.sub(r"\bthree\b", "3", words)
    words = re.sub(r"\bsix\b", "6", words)
    words = re.sub(r"\b(?:today|daily)\b", "1d", words)
    words = re.sub(r"\b(?:last|past|previous) (week|month|year)\b", r"1 \1", words)
    pieces = re.findall(r"\b(\d+)[ -]?(days?|weeks?|months?|years?|[dwmy])\b", words)
    return {n + unit[0].upper() for n, unit in pieces}


async def _close_returns(factory, deps, symbols, periods, *, saved):
    """The cache fetch time is not the trading date of the last daily close."""
    today = store.now().astimezone(IST).date()
    end = datetime.combine(today, time.min, IST) - timedelta(microseconds=1)
    data, dates = {}, set()
    for symbol in symbols:
        if saved:
            bars = await _stored_daily(
                factory, deps, symbol, end - timedelta(days=400), end
            )
        else:
            bars, _, stale, _ = await candles.daily_series(deps, symbol, 400)
            if stale:
                raise Unavailable(
                    "The daily prices are stale. Retry after prices refresh."
                )
        closed = []
        for bar in bars:
            stamp = datetime.fromisoformat(str(bar["t"]))
            day = (stamp.astimezone(IST) if stamp.tzinfo else stamp).date()
            if day < today:
                closed.append(dict(t=day.isoformat(), c=bar["c"]))
        if not closed or any(
            not math.isfinite(float(b["c"])) or float(b["c"]) <= 0 for b in closed
        ):
            raise Unavailable(
                f"{symbol} needs completed daily closes. Check the Kite session and retry."
            )
        dates.add(max(b["t"] for b in closed))
        data[symbol] = returns.compute_returns(closed, periods)
    if len(dates) != 1:
        raise Unavailable(
            "The latest daily closes have different dates. Retry after prices refresh."
        )
    day = dates.pop()
    source = "Saved daily closes" if saved else "Daily closes"
    return MarketResult(
        data,
        "derived",
        day,
        warnings=[
            *([UNVERIFIED] if saved else []),
            f"{source} through {day} IST. Live prices unavailable. Gaps are not independently verified.",
        ],
    )


def _dated(result):
    """Use the last bar's date when it is not today. A holiday quote is fetched today but is older."""
    days = set(result.last_bar_days.values())
    if None in days or len(days) != 1:
        raise Unavailable(
            "The latest daily prices are missing or have different dates. Retry after prices refresh."
        )
    day = days.pop()
    if day == store.now().astimezone(IST).date().isoformat():
        return result
    return MarketResult(
        result.data,
        result.source,
        day,
        warnings=[
            *result.warnings,
            f"Daily closes through {day} IST. No price from today is included. Gaps are not independently verified.",
        ],
    )


async def period_returns(deps, symbols, question, periods, factory=None):
    """Use the MCP market_returns implementation and keep its live-price caveats."""
    if (
        not periods
        or set(periods) != _requested_periods(question)
        or re.search(
            r"\b(?:since|yesterday|ytd|qtd|hours?|minutes?|sessions?|cagr|annualized)\b",
            question,
            re.I,
        )
    ):
        raise Unavailable(
            "Specify return periods such as 1D, 1W, 1M, 3M, 6M or 1Y. I could not verify every requested period."
        )
    saved = False
    try:
        result = await returns.get_returns(deps, symbols, list(periods))
    except MarketSourceUnavailable:
        saved = True
        result = await _close_returns(factory, deps, symbols, periods, saved=True)
    else:
        if result.stale:
            raise Unavailable("The returns source is stale. Retry after prices refresh.")
        if any("live price unavailable" in warning for warning in result.warnings):
            result = await _close_returns(factory, deps, symbols, periods, saved=False)
        else:
            result = _dated(result)
    rows = []
    for symbol in symbols:
        fields = []
        for period in periods:
            value = result.data.get(symbol, {}).get(period)
            text = (
                f"{value:+.2f}%"
                if isinstance(value, (int, float)) and math.isfinite(value)
                else "prior close unavailable"
            )
            fields.append(f"{period} {text}")
        if saved:
            fields.append("unverified saved closes")
        rows.append(dict(label=symbol, value=", ".join(fields)))
    note = "1D uses the previous close. Longer windows use the close on or before the calendar offset."
    summary = "\n".join(
        [*(f"{r['label']} — {r['value']}" for r in rows), note, *result.warnings]
    )
    return dict(
        title="Period returns",
        rows=rows,
        as_of=result.as_of,
        source="Saved daily closes (unverified)" if saved else "Market returns",
        warnings=[note, *result.warnings],
    ), summary

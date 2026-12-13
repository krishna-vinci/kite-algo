"""OHLC candles for charts, plus the shared daily-series helper used by volatility/returns."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from backend.market.cache import Fetched
from backend.market.deps import MarketDeps
from backend.market.envelope import MarketInputError, MarketResult, MarketSourceName
from backend.market.sources.kite_source import INTERVALS, normalize_symbol
from backend.market.sources.yahoo_source import is_yahoo_symbol, validate_symbol

IST = timezone(timedelta(hours=5, minutes=30))

MAX_BARS = 2000
INTRADAY_TTL = 5
DAILY_TTL = 3600
#: Default look-back when ``from`` is omitted.
DEFAULT_SPAN_DAYS = {"1m": 5, "5m": 20, "15m": 45, "1h": 120, "1D": 365}
#: Widest ``from..to`` span per interval (the passthrough limits of the worker history API).
MAX_SPAN_DAYS = {"1m": 60, "5m": 100, "15m": 200, "1h": 400, "1D": 2000}


def parse_when(value: str | None, *, end_of_day: bool = False) -> datetime | None:
    """Parse an ISO date/datetime; naive values are IST."""
    if value is None or not str(value).strip():
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        if len(text) == 10:
            parsed = datetime.combine(date.fromisoformat(text), time.max if end_of_day else time.min)
        else:
            parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise MarketInputError(f"invalid date/time '{value}'") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)


def resolve_range(
    interval: str, start: datetime | None, end: datetime | None, *, now: datetime | None = None
) -> tuple[datetime, datetime]:
    end = end or now or datetime.now(IST)
    start = start or end - timedelta(days=DEFAULT_SPAN_DAYS[interval])
    if start >= end:
        raise MarketInputError("'from' must be earlier than 'to'")
    if (end - start).days > MAX_SPAN_DAYS[interval]:
        raise MarketInputError(f"range for {interval} is limited to {MAX_SPAN_DAYS[interval]} days")
    return start, end


def symbol_source(symbol: str) -> MarketSourceName:
    return "yfinance" if is_yahoo_symbol(symbol) else "kite"


async def fetch_history(
    deps: MarketDeps, symbol: str, interval: str, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    if is_yahoo_symbol(symbol):
        if interval != "1D":
            raise MarketInputError("only 1D candles are available for non-Kite symbols")
        return await deps.yahoo.daily_history(validate_symbol(symbol), start, end)
    return await deps.kite.history(symbol, interval, start, end)


async def get_candles(
    deps: MarketDeps,
    symbol: str,
    interval: str,
    start: datetime | None = None,
    end: datetime | None = None,
) -> MarketResult:
    if interval not in INTERVALS:
        raise MarketInputError(f"interval must be one of {', '.join(INTERVALS)}")
    symbol = str(symbol or "").strip().upper()
    if not symbol:
        raise MarketInputError("symbol is required")
    if not is_yahoo_symbol(symbol):
        normalize_symbol(symbol)  # validates shape
    span_start, span_end = resolve_range(interval, start, end)
    key = f"candles:{symbol}:{interval}:{start.isoformat() if start else 'default'}:{end.isoformat() if end else 'now'}"

    async def fetch() -> Fetched:
        bars = await fetch_history(deps, symbol, interval, span_start, span_end)
        warnings: list[str] = []
        if len(bars) > MAX_BARS:
            warnings.append(f"truncated to the latest {MAX_BARS} of {len(bars)} bars")
            bars = bars[-MAX_BARS:]
        return Fetched(bars, warnings)

    source = symbol_source(symbol)
    result = await deps.cache.get_or_fetch(
        key, DAILY_TTL if interval == "1D" else INTRADAY_TTL, fetch, source=source
    )
    return MarketResult(result.data, source, result.as_of, result.stale, result.warnings)


async def daily_series(
    deps: MarketDeps, symbol: str, days: int, *, ttl: float = DAILY_TTL
) -> tuple[list[dict[str, Any]], str, bool, list[str]]:
    """Daily candles for the last ``days`` days, cached one hour per (symbol, days).

    Returns ``(bars, as_of, stale, warnings)``. The bars are the cached history; use
    :func:`daily_series_live` to patch the last bar with the live price.
    """
    symbol = str(symbol or "").strip().upper()
    if not is_yahoo_symbol(symbol):
        normalize_symbol(symbol)
    end = datetime.now(IST)
    start = end - timedelta(days=days)
    result = await deps.cache.get_or_fetch(
        f"daily:{symbol}:{days}",
        ttl,
        lambda: fetch_history(deps, symbol, "1D", start, end),
        source=symbol_source(symbol),
    )
    return result.data, result.as_of, result.stale, result.warnings


async def live_ltp(deps: MarketDeps, symbol: str) -> float | None:
    """Latest price from the rate-limited quote path (cached 5 s open / 10 min closed)."""
    from backend.market.market_hours import live_ttl
    from backend.market.sources.kite_source import INDEX_KEYS

    async def fetch() -> float | None:
        if is_yahoo_symbol(symbol):
            rows, _ = await deps.yahoo.quotes([validate_symbol(symbol)])
            return rows[0]["last"]
        if symbol in INDEX_KEYS:
            rows = await deps.kite.index_quotes([symbol])
            return rows[0]["ltp"] if rows else None
        exchange, _, name = normalize_symbol(symbol).partition(":")
        quotes = await deps.kite.equity_quotes([name], exchange)
        return quotes[name]["ltp"] if name in quotes else None

    ttl = 60 if is_yahoo_symbol(symbol) else await live_ttl(deps)
    try:
        result = await deps.cache.get_or_fetch(f"ltp:{symbol}", ttl, fetch, source=symbol_source(symbol))
    except Exception:  # noqa: BLE001 - a missing live price must not fail the history path
        return None
    return result.data


def patch_last_bar(
    bars: list[dict[str, Any]], ltp: float | None, today: str, market_open: bool
) -> list[dict[str, Any]]:
    """Copy of ``bars`` whose last close is the live price (appends today's bar if open and missing)."""
    if ltp is None or not bars:
        return bars
    patched = [dict(b) for b in bars]
    last = patched[-1]
    if str(last["t"])[:10] == today:
        last["c"] = ltp
        last["h"] = max(last["h"], ltp) if last.get("h") is not None else ltp
        last["l"] = min(last["l"], ltp) if last.get("l") is not None else ltp
    elif market_open and str(last["t"])[:10] < today:
        patched.append({"t": f"{today}T00:00:00+05:30", "o": ltp, "h": ltp, "l": ltp, "c": ltp, "v": 0})
    return patched


async def daily_series_live(
    deps: MarketDeps, symbol: str, days: int
) -> tuple[list[dict[str, Any]], str, bool, list[str]]:
    """Cached daily history (1 h) with the last bar's close patched to the live price."""
    bars, as_of, stale, warnings = await daily_series(deps, symbol, days)
    symbol = str(symbol).strip().upper()
    ltp = await live_ltp(deps, symbol)
    warnings = list(warnings)
    if ltp is None:
        warnings.append("live price unavailable; the last daily close is used")
        return bars, as_of, stale, warnings
    today = datetime.now(IST).date().isoformat()
    return patch_last_bar(bars, ltp, today, await deps.is_market_open()), as_of, stale, warnings

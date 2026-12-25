"""Period returns (percent) for indices and symbols."""
from __future__ import annotations

import asyncio
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from backend.market.cache import Fetched
from backend.market.candles import IST, daily_series_live, parse_when, symbol_source
from backend.market.deps import MarketDeps
from backend.market.envelope import MarketInputError, MarketResult
from backend.market.sources.kite_source import DEFAULT_INDEX_SYMBOLS

TTL_SECONDS = 60
MAX_SYMBOLS = 20
#: Calendar-day offsets; ``1D`` is the previous session close, not an offset.
PERIOD_DAYS = {"1W": 7, "1M": 30, "3M": 91, "6M": 182, "1Y": 365}
DEFAULT_PERIODS = ("1D", "1W", "1M", "3M", "1Y")
ALLOWED_PERIODS = ("1D", *PERIOD_DAYS)


@dataclass
class ReturnsResult(MarketResult):
    """Adds the IST date of each symbol's last close. Not part of the API envelope."""

    last_bar_days: dict[str, str | None] = field(default_factory=dict)


def parse_symbols(raw: str | None) -> list[str]:
    if raw is None or not raw.strip():
        return list(DEFAULT_INDEX_SYMBOLS[:2])
    symbols = []
    for part in raw.split(","):
        name = " ".join(part.strip().upper().split())
        if name and name not in symbols:
            symbols.append(name)
    if not symbols:
        return list(DEFAULT_INDEX_SYMBOLS[:2])
    if len(symbols) > MAX_SYMBOLS:
        raise MarketInputError(f"at most {MAX_SYMBOLS} symbols per call")
    return symbols


def parse_periods(raw: str | None) -> list[str]:
    if raw is None or not raw.strip():
        return list(DEFAULT_PERIODS)
    periods = [p.strip().upper() for p in raw.split(",") if p.strip()]
    bad = [p for p in periods if p not in ALLOWED_PERIODS]
    if bad:
        raise MarketInputError(f"unknown period(s) {', '.join(bad)}; use {', '.join(ALLOWED_PERIODS)}")
    return list(dict.fromkeys(periods))


def _pct(end: float, start: float | None) -> float | None:
    if start is None or start <= 0:
        return None
    return (end / start - 1.0) * 100.0


def _last_bar_day(bars: list[dict[str, Any]]) -> str | None:
    stamps = [datetime.fromisoformat(str(b["t"])) for b in bars if b.get("c") is not None]
    days = [(s.astimezone(IST) if s.tzinfo else s).date() for s in stamps]
    return max(days).isoformat() if days else None


def compute_returns(
    bars: list[dict[str, Any]],
    periods: list[str],
    custom_from: date | None = None,
    custom_to: date | None = None,
) -> dict[str, float | None]:
    points = sorted(
        (date.fromisoformat(str(b["t"])[:10]), float(b["c"])) for b in bars if b.get("c") is not None
    )
    out: dict[str, float | None] = {p: None for p in periods}
    if not points:
        return out
    dates = [d for d, _ in points]
    closes = [c for _, c in points]

    def close_on_or_before(target: date) -> float | None:
        if target < dates[0]:
            return None
        return closes[bisect_right(dates, target) - 1]

    latest_date, latest = dates[-1], closes[-1]
    for period in periods:
        if period == "1D":
            out[period] = _pct(latest, closes[-2]) if len(closes) > 1 else None
        else:
            out[period] = _pct(latest, close_on_or_before(latest_date - timedelta(days=PERIOD_DAYS[period])))
    if custom_from is not None:
        end_close = close_on_or_before(custom_to) if custom_to else latest
        out["custom"] = _pct(end_close, close_on_or_before(custom_from)) if end_close else None
    return out


async def get_returns(
    deps: MarketDeps,
    symbols: list[str],
    periods: list[str],
    custom_from: str | None = None,
    custom_to: str | None = None,
) -> ReturnsResult:
    from_dt = parse_when(custom_from)
    to_dt = parse_when(custom_to, end_of_day=True)
    if to_dt is not None and from_dt is None:
        raise MarketInputError("'to' needs 'from'")
    if from_dt and to_dt and from_dt >= to_dt:
        raise MarketInputError("'from' must be earlier than 'to'")
    days = 400
    if from_dt is not None:
        days = max(days, (datetime.now(IST) - from_dt).days + 10)
        if days > 3650:
            raise MarketInputError("custom range is limited to 10 years")
    custom_key = f"{from_dt.date() if from_dt else ''}:{to_dt.date() if to_dt else ''}"

    async def one(symbol: str):
        async def fetch() -> Fetched:
            bars, _as_of, stale, warnings = await daily_series_live(deps, symbol, days)
            data = compute_returns(
                bars, periods, from_dt.date() if from_dt else None, to_dt.date() if to_dt else None
            )
            # Cached together, so the date always describes these exact returns.
            return Fetched({"returns": data, "last_bar_day": _last_bar_day(bars)}, warnings, stale)

        return await deps.cache.get_or_fetch(
            f"returns:v2:{symbol}:{','.join(periods)}:{custom_key}", TTL_SECONDS, fetch, source=symbol_source(symbol)
        )

    results = await asyncio.gather(*(one(s) for s in symbols))
    data: dict[str, Any] = {}
    last_bar_days: dict[str, str | None] = {}
    warnings: list[str] = []
    stale = False
    as_of = ""
    for symbol, result in zip(symbols, results):
        data[symbol] = result.data["returns"]
        last_bar_days[symbol] = result.data["last_bar_day"]
        stale = stale or result.stale
        as_of = max(as_of, result.as_of)
        warnings.extend(f"{symbol}: {w}" for w in result.warnings)
    return ReturnsResult(data, "derived", as_of, stale, warnings, last_bar_days)

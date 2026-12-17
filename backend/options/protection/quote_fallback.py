"""Bounded, read-only marks for confirmed open option legs during a stream gap."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from backend.broker_api.core.timestamps import parse_kite_timestamp

if TYPE_CHECKING:
    from .live_metrics import CachedTickLoader


QuoteReader = Callable[[list[str]], Awaitable[dict[str, Any]]]
_MAX_SKEW_SECONDS = 2.0
# Never wait in the protection loop for the next multi-second quote window.
_QUOTE_WAIT_SECONDS = 0.35


@dataclass(frozen=True)
class Mark:
    price: float
    exchange_time: datetime
    trade_time: datetime
    source: str


def verified_mark(
    row: Any, token: int, key: str, source: str, now: datetime, max_age: float,
) -> Mark | None:
    if not isinstance(row, dict) or row.get("instrument_token") != token:
        return None
    exchange, _, symbol = key.partition(":")
    if row.get("exchange", exchange) != exchange or row.get("tradingsymbol", symbol) != symbol:
        return None
    rest = source == "rest"
    try:
        price = float(row.get("last_price"))
        exchanged = parse_kite_timestamp(row.get("timestamp" if rest else "exchange_timestamp"))
        traded = parse_kite_timestamp(row.get("last_trade_time"))
        received = now if rest else parse_kite_timestamp(row.get("received_at"))
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    if isinstance(row.get("last_price"), bool) or not isfinite(price) or price <= 0:
        return None
    if any(t is None or not 0 <= (now - t).total_seconds() <= max_age for t in (received, exchanged, traded)):
        return None
    if traded > exchanged:
        return None
    return Mark(price, exchanged, traded, source)


async def held_option_marks(
    positions: list[dict[str, Any]], tokens: list[int | None], loader: CachedTickLoader,
    now: datetime, max_age: float,
) -> tuple[list[float | None], dict[str, Any]]:
    """Resolve a basket without writing snapshots into either stream cache."""
    keys = [f"{p['exchange']}:{p['symbol']}" for p in positions]
    # Multiple legs may share an instrument, but never map one token to
    # different contracts (or the same contract to different tokens).
    contracts = set(zip(keys, tokens))
    if len(contracts) != len(set(keys)) or len(contracts) != len(set(tokens)) or any(
        not token or token < 0 or p["exchange"] not in ("NFO", "BFO")
        or not isinstance(p["symbol"], str) or not p["symbol"] or ":" in p["symbol"]
        for p, token in zip(positions, tokens)
    ):
        return [None] * len(keys), {"status": "unavailable", "reason": "invalid_contract"}

    def stream(i, redis):
        token = tokens[i]
        observations = (
            verified_mark(row, token, keys[i], source, now, max_age)
            for source, row in (("local", loader.local.get(token)), ("redis", redis.get(token)))
            if row is not None
        )
        return max((m for m in observations if m), key=lambda m: (m.exchange_time, m.trade_time), default=None)

    async def read_cache(missing):
        try:
            result = await loader.fallback(sorted(set(missing)))
            return result if isinstance(result, dict) else {}
        except Exception:
            return {}

    indices = range(len(keys))
    marks = [stream(i, {}) for i in indices]
    missing = [tokens[i] for i in indices if marks[i] is None]
    if missing:
        cached = await read_cache(missing)
        now = loader.clock()
        marks = [stream(i, cached) for i in indices]
    wanted = list(dict.fromkeys(keys[i] for i in indices if marks[i] is None))
    failure = None
    if wanted:
        try:
            snapshots = await asyncio.wait_for(loader.quotes(wanted), timeout=_QUOTE_WAIT_SECONDS)
            if not isinstance(snapshots, dict):
                snapshots = {}
        except Exception:
            snapshots = {}
            failure = "quote_unavailable"
        # A stream update while REST was in flight supersedes the response.
        cached = await read_cache(tokens)
        now = loader.clock()
        marks = [
            stream(i, cached) or verified_mark(snapshots.get(keys[i]), tokens[i], keys[i], "rest", now, max_age)
            for i in indices
        ]

    legs = {
        p["leg_id"]: {
            "symbol": key,
            "source": mark.source if mark else "unavailable",
            "age_seconds": round((now - mark.trade_time).total_seconds(), 3) if mark else None,
        }
        for p, key, mark in zip(positions, keys, marks)
    }
    coverage = {"status": "stream", "legs": legs, "checked_at": now.isoformat()}
    if not all(marks):
        coverage.update(status="unavailable", reason=failure or "unverified_mark")
    elif any(m.source == "rest" for m in marks):
        coverage["status"] = "degraded"
    if all(marks) and len(marks) > 1:
        for times in ([m.exchange_time for m in marks], [m.trade_time for m in marks]):
            if (max(times) - min(times)).total_seconds() > _MAX_SKEW_SECONDS:
                coverage.update(status="unavailable", reason="cross_leg_skew")
                return [None] * len(marks), coverage
    return [m.price if m else None for m in marks], coverage

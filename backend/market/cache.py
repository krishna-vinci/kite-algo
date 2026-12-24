"""Redis TTL cache for market data: single-flight fetch and stale-on-error.

Each cache key holds one record ``{"v": value, "at": ISO, "w": [warnings]}``. The record
is kept in Redis for ``STALE_TTL_SECONDS`` so the last good value survives an upstream
outage; freshness is decided by the record's age against the caller's ``ttl``. If Redis
itself is unavailable the cache falls back to process memory, so a Redis blip never
turns into a market-data outage.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from backend.market.envelope import MarketSourceUnavailable, utc_iso

logger = logging.getLogger(__name__)

KEY_PREFIX = "market:v1:"
STALE_TTL_SECONDS = 24 * 3600


@dataclass
class Fetched:
    """Return this from a fetch function to attach warnings to the value."""

    data: Any
    warnings: list[str] = field(default_factory=list)
    #: True when the value was built from a stale input (kept so the envelope can say so).
    stale: bool = False


@dataclass
class CacheResult:
    data: Any
    as_of: str
    stale: bool = False
    warnings: list[str] = field(default_factory=list)


class _MemoryStore:
    def __init__(self) -> None:
        self._items: dict[str, tuple[float, str]] = {}

    async def get(self, key: str) -> str | None:
        item = self._items.get(key)
        if item is None:
            return None
        if item[0] < time.monotonic():
            self._items.pop(key, None)
            return None
        return item[1]

    async def set(self, key: str, raw: str, ttl: int) -> None:
        self._items[key] = (time.monotonic() + ttl, raw)


class _RedisStore:
    def __init__(self, client: Any) -> None:
        self._client = client

    async def get(self, key: str) -> str | None:
        raw = await self._client.get(key)
        if isinstance(raw, bytes):
            raw = raw.decode()
        return raw

    async def set(self, key: str, raw: str, ttl: int) -> None:
        await self._client.set(key, raw, ex=ttl)


class MarketCache:
    def __init__(self, redis_getter: Callable[[], Any] | None = None) -> None:
        self._redis_getter = redis_getter
        self._memory = _MemoryStore()
        self._inflight: dict[str, asyncio.Future] = {}
        #: When a failed key may be fetched again. Only keys that ask for ``retry_after`` appear.
        self._retry_at: dict[str, float] = {}

    # -- storage -----------------------------------------------------------------
    def _redis_store(self) -> _RedisStore | None:
        if self._redis_getter is None:
            return None
        try:
            client = self._redis_getter()
        except Exception:  # noqa: BLE001 - redis not configured must not break reads
            return None
        return _RedisStore(client) if client is not None else None

    async def _read(self, key: str) -> dict[str, Any] | None:
        store = self._redis_store()
        raw = None
        if store is not None:
            try:
                raw = await store.get(key)
            except Exception:  # noqa: BLE001
                logger.warning("market cache redis read failed for %s", key, exc_info=True)
        if raw is None:
            raw = await self._memory.get(key)
        if raw is None:
            return None
        try:
            record = json.loads(raw)
        except ValueError:
            return None
        return record if isinstance(record, dict) and "v" in record and "at" in record else None

    async def _write(self, key: str, record: dict[str, Any], ttl: int = STALE_TTL_SECONDS) -> None:
        raw = json.dumps(record, default=str)
        await self._memory.set(key, raw, ttl)
        store = self._redis_store()
        if store is not None:
            try:
                await store.set(key, raw, ttl)
            except Exception:  # noqa: BLE001
                logger.warning("market cache redis write failed for %s", key, exc_info=True)

    @staticmethod
    def _age_seconds(record: dict[str, Any]) -> float:
        try:
            at = datetime.fromisoformat(str(record["at"]).replace("Z", "+00:00"))
        except ValueError:
            return float("inf")
        return (datetime.now(timezone.utc) - at).total_seconds()

    # -- public ------------------------------------------------------------------
    async def get_or_fetch(
        self,
        key: str,
        ttl: float,
        fetch: Callable[[], Awaitable[Any]],
        *,
        source: str,
        retry_after: float = 0,
    ) -> CacheResult:
        """Serve a fresh cached value, else fetch once (shared by concurrent callers).

        On fetch failure the last good value is returned with ``stale=True``; with no
        value at all this raises :class:`MarketSourceUnavailable`. With ``retry_after`` a
        failed key gives that same answer at once for so many seconds, without a new fetch.
        Use it for fixed keys only.
        """
        full_key = KEY_PREFIX + key
        record = await self._read(full_key)
        if record is not None and self._age_seconds(record) < ttl:
            return CacheResult(record["v"], record["at"], bool(record.get("s")), list(record.get("w") or []))

        task = self._inflight.get(full_key)
        if task is None:
            if retry_after and self._retry_at.get(full_key, 0) > time.monotonic():
                return self._fallback(record, source, "failed moments ago")
            self._retry_at.pop(full_key, None)
            task = asyncio.ensure_future(self._fetch_and_store(full_key, fetch))
            self._inflight[full_key] = task
            task.add_done_callback(lambda t, k=full_key: self._finished(t, k, retry_after))
        try:
            fresh = await asyncio.shield(task)
        except MarketSourceUnavailable as exc:
            return self._fallback(record, exc.source, str(exc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - any upstream failure degrades to stale
            logger.warning("market fetch failed for %s: %s", key, exc, exc_info=True)
            return self._fallback(record, source, str(exc))
        return CacheResult(fresh["v"], fresh["at"], bool(fresh.get("s")), list(fresh.get("w") or []))

    def _finished(self, task: asyncio.Future, full_key: str, retry_after: float) -> None:
        self._inflight.pop(full_key, None)
        # Set here, not by a caller, so it holds even when every caller has stopped waiting.
        if retry_after and not task.cancelled() and task.exception() is not None:
            self._retry_at[full_key] = time.monotonic() + retry_after

    async def _fetch_and_store(self, full_key: str, fetch: Callable[[], Awaitable[Any]]) -> dict[str, Any]:
        result = await fetch()
        warnings: list[str] = []
        stale = False
        if isinstance(result, Fetched):
            warnings, stale = list(result.warnings), result.stale
            result = result.data
        record = {"v": result, "at": utc_iso(), "w": warnings, "s": stale}
        await self._write(full_key, record)
        return record

    async def merge_baseline(
        self, key: str, current: dict[str, float], ttl_seconds: int
    ) -> tuple[dict[str, float], bool]:
        """Keep the first value seen per entry. Returns ``(baseline, existed_before)``."""
        full_key = KEY_PREFIX + key
        record = await self._read(full_key)
        existed = record is not None
        baseline: dict[str, float] = dict(record["v"]) if record else {}
        added = False
        for name, value in current.items():
            if name not in baseline:
                baseline[name] = value
                added = True
        if added or record is None:
            await self._write(full_key, {"v": baseline, "at": utc_iso(), "w": []}, max(int(ttl_seconds), 60))
        return baseline, existed

    @staticmethod
    def _fallback(record: dict[str, Any] | None, source: str, reason: str) -> CacheResult:
        if record is None:
            raise MarketSourceUnavailable(source, reason)
        warnings = list(record.get("w") or [])
        warnings.append(f"{source} unavailable; serving last good value from {record['at']}")
        return CacheResult(record["v"], record["at"], True, warnings)

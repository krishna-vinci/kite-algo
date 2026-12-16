"""Process-wide rate limiter for Kite historical candle requests.

Kite allows three historical-data requests per second per API key. Every
``CandleIngestion`` instance shares one limiter per process: callers wait for
a slot in a rolling one second window, and a Kite ``Too many requests``
(HTTP 429) response is retried once after a one second backoff through the
limiter.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections import deque
from typing import Any, Awaitable, Callable, TypeVar

from backend.market.envelope import MarketSourceUnavailable

logger = logging.getLogger(__name__)

ENV_MAX_PER_SEC = "KITE_HISTORICAL_MAX_PER_SEC"
DEFAULT_MAX_PER_SEC = 3
WINDOW_SECONDS = 1.0
MAX_WAIT_SECONDS = 10.0
RETRY_DELAY_SECONDS = 1.0

T = TypeVar("T")


def _configured_max_per_second() -> int:
    raw = os.getenv(ENV_MAX_PER_SEC)
    if raw is None or not raw.strip():
        return DEFAULT_MAX_PER_SEC
    try:
        return max(1, int(raw))
    except ValueError:
        logger.warning(
            "Invalid %s=%r; using %d requests/second", ENV_MAX_PER_SEC, raw, DEFAULT_MAX_PER_SEC
        )
        return DEFAULT_MAX_PER_SEC


def is_kite_too_many_requests(exc: BaseException) -> bool:
    """Return True when ``exc`` is Kite's HTTP 429 ("Too many requests") error.

    ``kiteconnect`` raises a ``KiteException`` subclass carrying the HTTP
    status in ``.code`` and Kite's message as the exception text.
    """
    if getattr(exc, "code", None) == 429:
        return True
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", None) == 429:
        return True
    return "too many requests" in str(exc).lower()


class HistoricalRateLimiter:
    """Rolling-window limiter shared by all historical candle callers in the process.

    State is guarded by ``threading.Lock`` so callers on one or more event
    loops (including event loops on other threads) and blocking thread callers
    can share the same limiter safely. A caller waits at most
    ``max_wait_seconds`` for a slot and then raises
    :class:`MarketSourceUnavailable`.
    """

    def __init__(
        self,
        max_per_second: int | None = None,
        *,
        window_seconds: float = WINDOW_SECONDS,
        max_wait_seconds: float = MAX_WAIT_SECONDS,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        async_sleep: Callable[[float], Awaitable[Any]] | None = None,
    ) -> None:
        configured = _configured_max_per_second() if max_per_second is None else int(max_per_second)
        self.max_per_second = max(1, configured)
        self.window_seconds = float(window_seconds)
        self.max_wait_seconds = max(0.0, float(max_wait_seconds))
        self._clock = clock
        self._sleep = sleep
        self._async_sleep = async_sleep
        self._lock = threading.Lock()
        self._starts: deque[float] = deque()

    def _now(self) -> float:
        return (self._clock if self._clock is not None else time.monotonic)()

    def _wait_for_slot(self, now: float) -> float:
        """Reserve ``now`` when a slot is free, else return seconds until one is."""
        with self._lock:
            cutoff = now - self.window_seconds
            while self._starts and self._starts[0] <= cutoff:
                self._starts.popleft()
            if len(self._starts) < self.max_per_second:
                self._starts.append(now)
                return 0.0
            # Positive even if the subtraction rounds to zero; zero means a slot was reserved.
            return max(self._starts[0] + self.window_seconds - now, 1e-9)

    def _wait_timeout(self) -> MarketSourceUnavailable:
        logger.warning(
            "Historical candle rate limit wait exceeded %gs", self.max_wait_seconds
        )
        return MarketSourceUnavailable(
            "kite",
            f"historical candle rate limit wait exceeded {self.max_wait_seconds:g}s",
        )

    def acquire(self) -> None:
        """Block the calling thread for a slot, or raise after the wait limit."""
        deadline = self._now() + self.max_wait_seconds
        while True:
            now = self._now()
            delay = self._wait_for_slot(now)
            if delay <= 0:
                return
            remaining = deadline - now
            if remaining <= 0:
                raise self._wait_timeout()
            sleep = self._sleep if self._sleep is not None else time.sleep
            sleep(min(delay, remaining))

    async def acquire_async(self) -> None:
        """Wait on the running event loop for a slot, or raise after the wait limit."""
        deadline = self._now() + self.max_wait_seconds
        while True:
            now = self._now()
            delay = self._wait_for_slot(now)
            if delay <= 0:
                return
            remaining = deadline - now
            if remaining <= 0:
                raise self._wait_timeout()
            async_sleep = self._async_sleep if self._async_sleep is not None else asyncio.sleep
            await async_sleep(min(delay, remaining))

    async def run_async(self, call: Callable[[], Awaitable[T]]) -> T:
        """Run ``call`` through the limiter, retrying a Kite 429 once after one second."""
        await self.acquire_async()
        try:
            return await call()
        except Exception as exc:
            if not is_kite_too_many_requests(exc):
                raise
            logger.warning(
                "Kite historical request rate limited; retrying once after %gs",
                RETRY_DELAY_SECONDS,
            )
            async_sleep = self._async_sleep if self._async_sleep is not None else asyncio.sleep
            await async_sleep(RETRY_DELAY_SECONDS)
            await self.acquire_async()
            return await call()


_LIMITER_LOCK = threading.Lock()
_LIMITER: HistoricalRateLimiter | None = None


def get_historical_limiter() -> HistoricalRateLimiter:
    """Return the process-wide limiter shared by every CandleIngestion instance."""
    global _LIMITER
    if _LIMITER is None:
        with _LIMITER_LOCK:
            if _LIMITER is None:
                _LIMITER = HistoricalRateLimiter()
    return _LIMITER


def reset_historical_limiter() -> None:
    """Drop the process-wide limiter so the next call rebuilds it (tests only)."""
    global _LIMITER
    with _LIMITER_LOCK:
        _LIMITER = None

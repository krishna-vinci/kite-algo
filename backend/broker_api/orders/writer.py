"""Own and rate-limit the finance app's Kite write requests."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, time as day_time
from typing import Any, Literal
from zoneinfo import ZoneInfo

import asyncpg
from fastapi import HTTPException
from sqlalchemy.engine import make_url

from backend.broker_api.session.kite_session import KITE_HTTP_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)

WritePriority = Literal["reduction", "normal"]
_IST = ZoneInfo("Asia/Kolkata")
IDEMPOTENCY_PROCESSING_TTL_SECONDS = max(30, int(os.getenv("KITE_ORDER_IDEMPOTENCY_PROCESSING_TTL_SECONDS", "120")))
_QUEUE_SECONDS: dict[WritePriority, int] = {"reduction": 45, "normal": 20}
_MINUTE_LIMIT: dict[WritePriority, int] = {"reduction": 200, "normal": 180}
_DAY_LIMIT: dict[WritePriority, int] = {"reduction": 3000, "normal": 2900}
_MAX_IN_FLIGHT = 4
_MAX_NORMAL_IN_FLIGHT = 3
_MAX_PREFLIGHTS = _MAX_IN_FLIGHT - 1
_MAX_NORMAL_PREFLIGHTS = _MAX_PREFLIGHTS - 1
IDEMPOTENCY_MARGIN_SECONDS = 1
_HEALTH_SECONDS = 10
_DB_TIMEOUT = 3
_REQUEUE = object()
_REFRESH_PREFLIGHT = object()
_PREFLIGHT_MAX_AGE = 2.0

_SAVE_BUDGET = """
    WITH old_day AS (DELETE FROM public.kite_write_budget WHERE day <> $1)
    INSERT INTO public.kite_write_budget (day, count, minute_window)
    VALUES ($1, $2, $3::jsonb)
    ON CONFLICT (day) DO UPDATE SET count = EXCLUDED.count, minute_window = EXCLUDED.minute_window
"""


async def connect_writer_database(database_url: str) -> asyncpg.Connection:
    """Open a physical PostgreSQL session outside the application's pool."""
    url = make_url(database_url)
    if url.get_backend_name() != "postgresql":
        raise ValueError("Kite writer requires PostgreSQL")
    dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
    return await asyncpg.connect(dsn, timeout=_DB_TIMEOUT, command_timeout=_DB_TIMEOUT)


class OrderNotSent(HTTPException):
    """Definite refusal before the order was handed to the broker."""


class KiteWriteNotSent(OrderNotSent):
    """The writer refused the request before handing it to Kite."""

    def __init__(self, code: str):
        super().__init__(status_code=429 if code == "KITE_WRITE_DAILY_LIMIT" else 503, detail=code)


@dataclass(eq=False)
class _Write:
    func: Callable[[], Any]
    result: asyncio.Future
    caller: asyncio.Task
    cancellations: int
    priority: WritePriority
    deadline: float
    before_send: Callable[[], Awaitable[None]] | None = None
    gate: threading.Lock = field(default_factory=threading.Lock)
    started: bool = False
    cancelled: bool = False

    def cancel_if_queued(self) -> bool:
        with self.gate:
            if self.started:
                return False
            self.cancelled = True
            return True


class KiteWriter:
    def __init__(
        self,
        *,
        rate_per_second: float = 9,
        clock=time.time,
        deadline_clock=time.monotonic,
        sleep=asyncio.sleep,
        retry_seconds=3,
        claim_ttl=IDEMPOTENCY_PROCESSING_TTL_SECONDS,
        kite_timeout=KITE_HTTP_TIMEOUT_SECONDS,
    ):
        # One token at a time, paced at <= 9/s. The small margin keeps float
        # rounding from admitting an extra reservation into a rolling second.
        self._interval = 1.0 / min(9.0, max(1.0, rate_per_second)) + 1e-6
        self._clock = clock
        self._deadline_clock = deadline_clock
        self._sleep = sleep
        self._retry_seconds = retry_seconds
        max_wait = max(0, claim_ttl - kite_timeout - IDEMPOTENCY_MARGIN_SECONDS)
        self._queue_seconds = {priority: min(wait, max_wait) for priority, wait in _QUEUE_SECONDS.items()}
        if self._queue_seconds != _QUEUE_SECONDS:
            logger.warning("Clamped Kite queue deadlines to %s for the idempotency claim TTL", self._queue_seconds)
        self._connection: asyncpg.Connection | None = None
        self._tasks: tuple[asyncio.Task, ...] = ()
        self._stopping = True
        self._accepting = False
        self._queues: dict[WritePriority, deque[_Write]] = {"reduction": deque(), "normal": deque()}
        self._in_flight: dict[asyncio.Future, _Write] = {}
        self._preparing = False
        self._day: date | None = None
        self._count = 0
        self._recent: deque[float] = deque()
        self._last_saved = 0.0

    def start(
        self,
        connect: Callable[[], Awaitable[asyncpg.Connection]],
        *,
        on_ownership: Callable[[bool], None] | None = None,
        before_ownership: Callable[[asyncpg.Connection], Awaitable[None]] | None = None,
    ) -> None:
        if self._tasks:
            raise RuntimeError("Kite writer already started")
        self._stopping = False
        self._accepting = True
        self._on_ownership = on_ownership
        self._before_ownership = before_ownership
        self._db_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._recheck = asyncio.Event()
        self._failed_attempts = 0
        self._executor = ThreadPoolExecutor(max_workers=_MAX_IN_FLIGHT, thread_name_prefix="kite-writer")
        self._report_ownership()
        self._tasks = (asyncio.create_task(self._monitor(connect)), asyncio.create_task(self._dispatch()))

    async def quiesce(self) -> None:
        """Decline new work and drain broker callbacks while still holding the lock."""
        self._accepting = False
        self._reject_queued()
        await asyncio.gather(*self._in_flight, return_exceptions=True)

    async def stop(self) -> None:
        if not self._tasks:
            return
        self._stopping = True
        self._recheck.set()
        try:
            await self.quiesce()
            await asyncio.gather(*self._tasks)
            if self._has_connection():
                try:
                    await self._save_budget(self._connection)
                except Exception:
                    logger.exception("Could not checkpoint Kite write budget at shutdown")
        finally:
            await self._disconnect()
            self._executor.shutdown(wait=False)
            self._tasks = ()

    def _has_connection(self) -> bool:
        return self._connection is not None and not self._connection.is_closed()

    def owns_writer_lock(self) -> bool:
        return not self._stopping and self._has_connection()

    def health_snapshot(self) -> dict[str, Any]:
        """Local dispatcher state only. No quota, broker or database probe."""
        owned = self.owns_writer_lock()
        running = bool(self._tasks) and all(not task.done() and not task.cancelling() for task in self._tasks)
        return {
            "scope": "process",
            "owns_writer_lock": owned,
            "ready": owned and self._accepting and running,
            "queued": {priority: len(queue) for priority, queue in self._queues.items()},
            "in_flight": len(self._in_flight),
        }

    def ownership_token(self) -> object | None:
        return self._connection if self.owns_writer_lock() else None

    def _report_ownership(self) -> None:
        if self._on_ownership is not None:
            self._on_ownership(self.owns_writer_lock())

    def queue_timeout(self, priority: WritePriority) -> int:
        return self._queue_seconds[priority]

    async def execute(
        self,
        action: str,
        corr_id: str,
        func: Callable[[], Any],
        *,
        priority: WritePriority = "normal",
        meta: dict | None = None,
        deadline: float | None = None,
        before_send: Callable[[], Awaitable[None]] | None = None,
    ) -> Any:
        if not self._accepting or not self.owns_writer_lock():
            raise KiteWriteNotSent("KITE_WRITER_NOT_OWNED")
        if self._daily_limit_reached(self._clock(), priority):
            raise KiteWriteNotSent("KITE_WRITE_DAILY_LIMIT")
        now = self._deadline_clock()
        expires_at = now + self.queue_timeout(priority)
        if deadline is not None:
            expires_at = min(expires_at, deadline)
        if expires_at <= now:
            raise KiteWriteNotSent("KITE_WRITE_QUEUE_TIMEOUT")

        loop = asyncio.get_running_loop()
        caller = asyncio.current_task()
        request = _Write(func, loop.create_future(), caller, caller.cancelling(), priority, expires_at, before_send)
        logger.debug("Queued Kite write", extra={"action": action, "correlation_id": corr_id, "kite_meta": meta})
        expiry = loop.call_later(expires_at - now, self._expire, request)
        self._queues[priority].append(request)
        self._wake.set()

        try:
            while True:
                try:
                    return await asyncio.shield(request.result)
                except asyncio.CancelledError:
                    if request.cancel_if_queued():
                        if not request.result.cancel() and not request.result.cancelled():
                            request.result.exception()
                        self._remove_queued(request)
                        raise
                    # Surface the real acknowledgement or failure after handoff.
                    caller.uncancel()
        finally:
            expiry.cancel()

    def _remove_queued(self, request: _Write) -> None:
        queue = self._queues[request.priority]
        if request in queue:
            queue.remove(request)
        self._wake.set()

    def _expire(self, request: _Write) -> None:
        if not request.result.done() and request.cancel_if_queued():
            request.result.set_exception(KiteWriteNotSent("KITE_WRITE_QUEUE_TIMEOUT"))
            self._remove_queued(request)

    async def _monitor(self, connect: Callable[[], Awaitable[asyncpg.Connection]]) -> None:
        while not self._stopping:
            self._recheck.clear()
            async with self._db_lock:
                try:
                    if self._connection is None:
                        await self._try_acquire(connect)
                    else:
                        await self._connection.fetchval("SELECT 1")
                        if self._clock() - self._last_saved >= 60:
                            await self._save_budget(self._connection)
                    self._failed_attempts = 0
                except Exception as exc:
                    # A first failure is usually the database still starting; the retry follows shortly.
                    self._failed_attempts += 1
                    if self._failed_attempts == 1 and self._connection is None:
                        logger.info("Kite writer could not reach the database yet (%r); retrying", exc)
                    else:
                        logger.exception("Kite writer could not establish or verify ownership")
                    await self._disconnect()

            self._report_ownership()
            delay = _HEALTH_SECONDS if self.owns_writer_lock() else self._retry_seconds
            try:
                await asyncio.wait_for(self._recheck.wait(), timeout=delay)
            except TimeoutError:
                pass

    async def _try_acquire(self, connect: Callable[[], Awaitable[asyncpg.Connection]]) -> None:
        conn = await connect()
        try:
            if await conn.fetchval("SELECT pg_try_advisory_lock(hashtext('kite-writer'))"):
                await self._load_budget(conn)
                if self._before_ownership is not None:
                    await self._before_ownership(conn)
                self._connection = conn
                logger.info("Acquired Kite writer lock")
        finally:
            if self._connection is not conn:
                await conn.close(timeout=_DB_TIMEOUT)

    async def _disconnect(self) -> None:
        conn, self._connection = self._connection, None
        self._reject_queued()
        self._report_ownership()
        if conn is not None:
            try:
                await conn.close(timeout=_DB_TIMEOUT)
            except Exception:
                logger.exception("Failed to close Kite writer connection")

    def _reject_queued(
        self, code: str = "KITE_WRITER_NOT_OWNED", *, priority: WritePriority | None = None,
    ) -> None:
        queues = self._queues.values() if priority is None else (self._queues[priority],)
        for queue in queues:
            while queue:
                request = queue.popleft()
                if not request.result.done():
                    request.result.set_exception(KiteWriteNotSent(code))
        self._wake.set()

    async def _load_budget(self, conn: asyncpg.Connection) -> None:
        rows = await conn.fetch("SELECT day, count, minute_window FROM public.kite_write_budget")
        now = self._clock()
        today = datetime.fromtimestamp(now, _IST).date()
        day, count, window = rows[0] if rows else (today, 0, [])
        if isinstance(window, str):
            window = json.loads(window)
        if len(rows) > 1 or day > today or not 0 <= count <= _DAY_LIMIT["reduction"] or not isinstance(window, list):
            raise ValueError("Invalid persisted Kite write budget")
        if len(window) > _MINUTE_LIMIT["reduction"] or any(
            type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0 for stamp in window
        ):
            raise ValueError("Invalid persisted Kite minute window")
        self._recent = deque(sorted(window))
        self._day = day
        self._count = count
        self._last_saved = now

    async def _save_budget(self, conn: asyncpg.Connection) -> None:
        await conn.execute(_SAVE_BUDGET, self._day, self._count, json.dumps(list(self._recent)))
        self._last_saved = self._clock()

    def _daily_limit_reached(self, now: float, priority: WritePriority) -> bool:
        return datetime.fromtimestamp(now, _IST).date() <= self._day and self._count >= _DAY_LIMIT[priority]

    def _delay(self, now: float, priority: WritePriority) -> float:
        today = datetime.fromtimestamp(now, _IST).date()
        while self._recent and self._recent[0] + 60 <= now:
            self._recent.popleft()
        ready_at = self._recent[-1] + self._interval if self._recent else now
        limit = _MINUTE_LIMIT[priority]
        if len(self._recent) >= limit:
            ready_at = max(ready_at, self._recent[-limit] + 60)
        if today < self._day:
            start_of_day = datetime.combine(self._day, day_time.min, _IST)
            ready_at = max(ready_at, start_of_day.timestamp())
        return max(0.0, ready_at - now)

    async def _dispatch(self) -> None:
        loop = asyncio.get_running_loop()
        while not self._stopping:
            self._wake.clear()
            if not self._accepting or not self.owns_writer_lock():
                await self._wake.wait()
                continue
            now = self._clock()
            for priority, queue in self._queues.items():
                if queue and self._daily_limit_reached(now, priority):
                    self._reject_queued("KITE_WRITE_DAILY_LIMIT", priority=priority)
            if self._preparing or len(self._in_flight) >= _MAX_IN_FLIGHT:
                await self._wake.wait()
                continue

            normal_in_flight = sum(request.priority == "normal" for request in self._in_flight.values())
            preflights = [request for request in self._in_flight.values()
                          if request.before_send is not None and not request.started]
            normal_preflights = sum(request.priority == "normal" for request in preflights)
            request = next(
                (item for priority in ("reduction", "normal")
                 if priority == "reduction" or normal_in_flight < _MAX_NORMAL_IN_FLIGHT
                 for item in self._queues[priority]
                 if item.before_send is None or (
                     len(preflights) < _MAX_PREFLIGHTS
                     and (priority == "reduction" or normal_preflights < _MAX_NORMAL_PREFLIGHTS)
                 )),
                None,
            )
            if request is None:
                await self._wake.wait()
                continue

            remaining = request.deadline - self._deadline_clock()
            if remaining <= 0:
                self._expire(request)
                continue
            delay = self._delay(now, request.priority)
            if delay:
                await self._wait_for_slot(min(delay, remaining))
                continue

            self._queues[request.priority].remove(request)
            self._preparing = request.before_send is None
            future = loop.run_in_executor(self._executor, self._send, loop, self._connection, request)
            self._in_flight[future] = request
            future.add_done_callback(self._complete)

    def _prepared(self) -> None:
        self._preparing = False
        self._wake.set()

    def _complete(self, future: asyncio.Future) -> None:
        request = self._in_flight.pop(future)
        self._wake.set()
        try:
            result = future.result()
        except asyncio.CancelledError:
            if not request.result.done():
                request.result.set_exception(RuntimeError("Kite write callback cancelled after handoff"))
        except Exception as exc:
            if not request.result.done():
                request.result.set_exception(exc)
        else:
            if request.result.done():
                return
            if result is _REQUEUE:
                if self._accepting and self.owns_writer_lock():
                    self._queues[request.priority].appendleft(request)
                else:
                    request.result.set_exception(KiteWriteNotSent("KITE_WRITER_NOT_OWNED"))
            else:
                request.result.set_result(result)

    async def _wait_for_slot(self, delay: float) -> None:
        timer = asyncio.create_task(self._sleep(delay))
        wake = asyncio.create_task(self._wake.wait())
        try:
            await asyncio.wait((timer, wake), return_when=asyncio.FIRST_COMPLETED)
        finally:
            timer.cancel()
            wake.cancel()
            await asyncio.gather(timer, wake, return_exceptions=True)

    async def _reserve(self, conn: asyncpg.Connection, request: _Write, preflight_at: float | None = None):
        async with self._db_lock:
            if self._connection is not conn or not self._accepting or not self.owns_writer_lock():
                raise KiteWriteNotSent("KITE_WRITER_NOT_OWNED")
            if request.result.done() or request.caller.cancelling() > request.cancellations:
                return None
            if self._deadline_clock() >= request.deadline:
                raise KiteWriteNotSent("KITE_WRITE_QUEUE_TIMEOUT")

            now = self._clock()
            if self._daily_limit_reached(now, request.priority):
                raise KiteWriteNotSent("KITE_WRITE_DAILY_LIMIT")
            if self._delay(now, request.priority):
                return None
            if preflight_at is not None and self._deadline_clock() - preflight_at > _PREFLIGHT_MAX_AGE:
                return _REFRESH_PREFLIGHT
            day = datetime.fromtimestamp(now, _IST).date()
            if day != self._day:
                self._day, self._count = day, 0
            self._count += 1
            self._recent.append(now)
            try:
                # Persist the reservation before the callback. Probe the same
                # physical session last, immediately before handoff.
                await self._save_budget(conn)
                await conn.fetchval("SELECT 1")
            except Exception as exc:
                logger.exception("Kite writer lost ownership or could not reserve quota")
                await self._disconnect()
                self._recheck.set()
                raise KiteWriteNotSent("KITE_WRITER_NOT_OWNED") from exc
            return day

    async def _reserve_after_preflight(self, conn: asyncpg.Connection, request: _Write):
        before_send = request.before_send
        assert before_send is not None
        for attempt in range(2):
            remaining = request.deadline - self._deadline_clock()
            if remaining <= 0:
                raise KiteWriteNotSent("KITE_WRITE_QUEUE_TIMEOUT")
            try:
                await asyncio.wait_for(before_send(), timeout=remaining)
            except TimeoutError as exc:
                raise KiteWriteNotSent("KITE_WRITE_QUEUE_TIMEOUT") from exc
            preflight_at = self._deadline_clock()
            while not request.result.done():
                day = await self._reserve(conn, request, preflight_at)
                if day is _REFRESH_PREFLIGHT:
                    break
                if day is not None:
                    if self._deadline_clock() - preflight_at <= _PREFLIGHT_MAX_AGE:
                        return day
                    break
                if request.caller.cancelling() > request.cancellations:
                    return None
                delay = self._delay(self._clock(), request.priority)
                remaining = request.deadline - self._deadline_clock()
                if remaining <= 0:
                    raise KiteWriteNotSent("KITE_WRITE_QUEUE_TIMEOUT")
                await self._sleep(min(delay, remaining))
            if request.result.done():
                return None
        raise KiteWriteNotSent("REDUCTION_PREFLIGHT_UNAVAILABLE")

    def _send(self, loop: asyncio.AbstractEventLoop, conn: asyncpg.Connection, request: _Write) -> Any:
        # Run the final live-session check from the actual send thread.
        if request.before_send is not None:
            day = asyncio.run_coroutine_threadsafe(self._reserve_after_preflight(conn, request), loop).result()
        else:
            try:
                day = asyncio.run_coroutine_threadsafe(self._reserve(conn, request), loop).result()
            finally:
                loop.call_soon_threadsafe(self._prepared)

        with request.gate:
            if request.cancelled or request.caller.cancelling() > request.cancellations:
                return None
            if self._connection is not conn or not self._accepting or not self.owns_writer_lock():
                raise KiteWriteNotSent("KITE_WRITER_NOT_OWNED")
            if self._deadline_clock() >= request.deadline:
                raise KiteWriteNotSent("KITE_WRITE_QUEUE_TIMEOUT")
            if day != datetime.fromtimestamp(self._clock(), _IST).date():
                if request.before_send is not None:
                    raise KiteWriteNotSent("KITE_WRITE_QUEUE_TIMEOUT")
                return _REQUEUE
            request.started = True
        if request.before_send is not None:
            # The thread remains in flight while its broker call runs, but
            # the next queued request can now use the freed preflight slot.
            loop.call_soon_threadsafe(self._wake.set)
        return request.func()


kite_writer = KiteWriter(rate_per_second=float(os.getenv("KITE_WRITE_OPS_PER_SEC", "9")))

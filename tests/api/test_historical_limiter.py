from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs(stub_kite_orders=False)

from backend.broker_api.market import candle_ingestion, historical_limiter  # noqa: E402
from backend.broker_api.market.candle_ingestion import CandleIngestion  # noqa: E402
from backend.broker_api.market.historical_limiter import (  # noqa: E402
    DEFAULT_MAX_PER_SEC,
    ENV_MAX_PER_SEC,
    HistoricalRateLimiter,
    get_historical_limiter,
    is_kite_too_many_requests,
    reset_historical_limiter,
)
from backend.market.envelope import MarketSourceUnavailable  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_global_limiter():
    reset_historical_limiter()
    yield
    reset_historical_limiter()


class KiteTooManyRequests(Exception):
    def __init__(self, message: str = "Too many requests", code: int = 429) -> None:
        super().__init__(message)
        self.code = code


class AsyncFakeClock:
    """Deterministic event-loop clock: sleepers wake only as the test advances time."""

    def __init__(self) -> None:
        self.now = 0.0
        self._waiters: list[tuple[float, asyncio.Future]] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        self._waiters.append((round(self.now + delay, 9), future))
        await future

    async def advance(self, delta: float) -> None:
        self.now = round(self.now + delta, 9)
        ready = [future for wake_at, future in self._waiters if wake_at <= self.now + 1e-9]
        self._waiters = [
            (wake_at, future)
            for wake_at, future in self._waiters
            if wake_at > self.now + 1e-9
        ]
        for future in ready:
            if not future.done():
                future.set_result(None)
        for _ in range(3):
            await asyncio.sleep(0)

    async def run_until_done(
        self, future: asyncio.Future, *, step: float = 0.5, limit: float = 30.0
    ) -> None:
        await asyncio.sleep(0)
        while not future.done():
            assert self.now < limit, f"fake clock exceeded {limit}s"
            await self.advance(step)


class ThreadFakeClock:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._now = 0.0

    def __call__(self) -> float:
        with self._condition:
            return self._now

    def sleep(self, delay: float) -> None:
        with self._condition:
            wake_at = round(self._now + delay, 9)
            while self._now < wake_at:
                self._condition.wait()

    def advance(self, delta: float) -> None:
        with self._condition:
            self._now = round(self._now + delta, 9)
            self._condition.notify_all()


async def _inline_to_thread(func, /, *args, **kwargs):
    return func(*args, **kwargs)


def _use_fake_loop(monkeypatch: pytest.MonkeyPatch, clock: AsyncFakeClock) -> None:
    monkeypatch.setattr(
        candle_ingestion,
        "asyncio",
        SimpleNamespace(to_thread=_inline_to_thread, sleep=clock.sleep),
    )


class FakeKite:
    def __init__(self, clock: AsyncFakeClock, *, rate_limit_failures: int = 0) -> None:
        self.clock = clock
        self.rate_limit_failures = rate_limit_failures
        self.call_times: list[float] = []

    def historical_data(
        self, instrument_token, from_date, to_date, interval, continuous=False, oi=False
    ):
        self.call_times.append(self.clock.now)
        if len(self.call_times) <= self.rate_limit_failures:
            raise KiteTooManyRequests()
        return [
            {
                "date": datetime(2026, 12, 1, 9, 15),
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.5,
                "volume": 10,
            }
        ]


def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out waiting for worker threads"
        time.sleep(0.001)


def test_ten_concurrent_async_acquires_keep_three_per_rolling_second() -> None:
    async def scenario() -> None:
        clock = AsyncFakeClock()
        limiter = HistoricalRateLimiter(3, clock=clock, async_sleep=clock.sleep)
        starts: list[float] = []

        async def acquire() -> None:
            await limiter.acquire_async()
            starts.append(clock.now)

        group = asyncio.gather(*(acquire() for _ in range(10)))
        await clock.run_until_done(group)
        await group

        starts.sort()
        assert len(starts) == 10
        for index in range(len(starts) - 3):
            assert starts[index + 3] - starts[index] >= 1.0 - 1e-9

    asyncio.run(scenario())


def test_acquire_blocks_threads_to_the_same_rolling_window() -> None:
    clock = ThreadFakeClock()
    limiter = HistoricalRateLimiter(3, clock=clock, sleep=clock.sleep)
    starts: list[float] = []

    def worker() -> None:
        limiter.acquire()
        starts.append(clock())

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for thread in threads:
        thread.start()

    for expected in (3, 6, 9, 10):
        _wait_until(lambda: len(starts) >= expected)
        if expected < 10:
            clock.advance(1.0)

    for thread in threads:
        thread.join(timeout=2.0)
        assert not thread.is_alive()

    starts.sort()
    assert len(starts) == 10
    for index in range(len(starts) - 3):
        assert starts[index + 3] - starts[index] >= 1.0 - 1e-9


def test_429_is_retried_once_after_one_second_through_limiter() -> None:
    async def scenario() -> None:
        clock = AsyncFakeClock()
        limiter = HistoricalRateLimiter(3, clock=clock, async_sleep=clock.sleep)
        attempts: list[float] = []
        acquires = 0
        original_acquire = limiter.acquire_async

        async def counting_acquire() -> None:
            nonlocal acquires
            acquires += 1
            await original_acquire()

        limiter.acquire_async = counting_acquire  # type: ignore[method-assign]

        async def call() -> str:
            attempts.append(clock.now)
            if len(attempts) == 1:
                raise KiteTooManyRequests()
            return "candles"

        task = asyncio.create_task(limiter.run_async(call))
        await clock.run_until_done(task)

        assert await task == "candles"
        assert attempts == [0.0, 1.0]
        assert acquires == 2

    asyncio.run(scenario())


def test_429_twice_raises_after_one_retry() -> None:
    async def scenario() -> None:
        clock = AsyncFakeClock()
        limiter = HistoricalRateLimiter(3, clock=clock, async_sleep=clock.sleep)
        attempts: list[float] = []

        async def call() -> None:
            attempts.append(clock.now)
            raise KiteTooManyRequests()

        task = asyncio.create_task(limiter.run_async(call))
        await clock.run_until_done(task)

        with pytest.raises(KiteTooManyRequests):
            await task
        assert attempts == [0.0, 1.0]

    asyncio.run(scenario())


def test_non_429_error_is_not_retried() -> None:
    async def scenario() -> None:
        clock = AsyncFakeClock()
        limiter = HistoricalRateLimiter(3, clock=clock, async_sleep=clock.sleep)
        attempts = 0

        async def call() -> None:
            nonlocal attempts
            attempts += 1
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            await limiter.run_async(call)
        assert attempts == 1

    asyncio.run(scenario())


def test_wait_limit_raises_source_error_after_ten_seconds() -> None:
    async def scenario() -> None:
        clock = AsyncFakeClock()
        # A 20 s window puts the fourth slot beyond the 10 s wait limit.
        limiter = HistoricalRateLimiter(
            3, window_seconds=20.0, clock=clock, async_sleep=clock.sleep
        )
        for _ in range(3):
            await limiter.acquire_async()

        task = asyncio.create_task(limiter.acquire_async())
        await clock.run_until_done(task)

        with pytest.raises(MarketSourceUnavailable) as excinfo:
            await task
        assert excinfo.value.source == "kite"
        assert clock.now == pytest.approx(10.0)

    asyncio.run(scenario())


def test_kite_429_detection_by_code_or_message() -> None:
    assert is_kite_too_many_requests(KiteTooManyRequests())
    assert is_kite_too_many_requests(RuntimeError("Too many requests"))
    assert not is_kite_too_many_requests(RuntimeError("invalid token"))


def test_max_per_second_env_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_MAX_PER_SEC, "2")
    assert get_historical_limiter().max_per_second == 2

    reset_historical_limiter()
    monkeypatch.setenv(ENV_MAX_PER_SEC, "not-a-number")
    assert get_historical_limiter().max_per_second == DEFAULT_MAX_PER_SEC

    reset_historical_limiter()
    monkeypatch.delenv(ENV_MAX_PER_SEC, raising=False)
    assert get_historical_limiter().max_per_second == DEFAULT_MAX_PER_SEC


def test_candle_ingestion_retries_429_once_through_shared_limiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        clock = AsyncFakeClock()
        limiter = HistoricalRateLimiter(3, clock=clock, async_sleep=clock.sleep)
        monkeypatch.setattr(historical_limiter, "_LIMITER", limiter)
        _use_fake_loop(monkeypatch, clock)
        kite = FakeKite(clock, rate_limit_failures=1)
        ingestion = CandleIngestion(kite)

        task = asyncio.create_task(
            ingestion.fetch_raw_records(
                101,
                "day",
                datetime(2026, 12, 1, tzinfo=timezone.utc),
                datetime(2026, 12, 2, tzinfo=timezone.utc),
            )
        )
        await clock.run_until_done(task)
        records = await task

        assert kite.call_times == [0.0, 1.0]
        assert records[0]["close"] == 100.5

    asyncio.run(scenario())


def test_candle_ingestion_surfaces_second_429(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        clock = AsyncFakeClock()
        limiter = HistoricalRateLimiter(3, clock=clock, async_sleep=clock.sleep)
        monkeypatch.setattr(historical_limiter, "_LIMITER", limiter)
        _use_fake_loop(monkeypatch, clock)
        kite = FakeKite(clock, rate_limit_failures=2)
        ingestion = CandleIngestion(kite)

        task = asyncio.create_task(
            ingestion.fetch_raw_records(
                101,
                "day",
                datetime(2026, 12, 1, tzinfo=timezone.utc),
                datetime(2026, 12, 2, tzinfo=timezone.utc),
            )
        )
        await clock.run_until_done(task)

        with pytest.raises(KiteTooManyRequests):
            await task
        assert kite.call_times == [0.0, 1.0]

    asyncio.run(scenario())


def test_two_candle_ingestion_instances_share_one_limiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        clock = AsyncFakeClock()
        limiter = HistoricalRateLimiter(3, clock=clock, async_sleep=clock.sleep)
        monkeypatch.setattr(historical_limiter, "_LIMITER", limiter)
        _use_fake_loop(monkeypatch, clock)

        starts: list[float] = []
        original_acquire = limiter.acquire_async

        async def recording_acquire() -> None:
            await original_acquire()
            starts.append(clock.now)

        monkeypatch.setattr(limiter, "acquire_async", recording_acquire)
        kites = [FakeKite(clock), FakeKite(clock)]
        ingestions = [CandleIngestion(kite) for kite in kites]

        tasks = [
            asyncio.create_task(
                ingestions[index % 2].fetch_raw_records(
                    101 + index,
                    "day",
                    datetime(2026, 12, 1, tzinfo=timezone.utc),
                    datetime(2026, 12, 2, tzinfo=timezone.utc),
                )
            )
            for index in range(6)
        ]
        group = asyncio.gather(*tasks)
        await clock.run_until_done(group)
        results = await group

        assert len(results) == 6
        starts.sort()
        assert starts == [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]

    asyncio.run(scenario())

from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace

import pytest

from backend.market.cache import Fetched, MarketCache
from backend.market.envelope import MarketSourceUnavailable, make_envelope
from tests.market.conftest import FakeRedis


def run(coro):
    return asyncio.run(coro)


def test_envelope_shape_and_nan_cleaned() -> None:
    env = make_envelope({"x": math.nan, "y": [1.0, math.inf]}, "derived", warnings=["w"])
    assert set(env) == {"data", "as_of", "source", "stale", "warnings"}
    assert env["data"] == {"x": None, "y": [1.0, None]}
    assert env["stale"] is False and env["warnings"] == ["w"] and env["as_of"].endswith("Z")


def test_ttl_hit_then_refetch_after_expiry() -> None:
    async def scenario() -> list[int]:
        cache, calls = MarketCache(None), []

        async def fetch():
            calls.append(1)
            return {"n": len(calls)}

        first = await cache.get_or_fetch("k", 60, fetch, source="kite")
        second = await cache.get_or_fetch("k", 60, fetch, source="kite")
        assert first.data == second.data == {"n": 1} and not second.stale
        third = await cache.get_or_fetch("k", 0, fetch, source="kite")
        assert third.data == {"n": 2}
        return calls

    assert len(run(scenario())) == 2


def test_single_flight_one_upstream_call_for_concurrent_requests() -> None:
    async def scenario() -> int:
        cache, calls = MarketCache(None), []

        async def fetch():
            calls.append(1)
            await asyncio.sleep(0.05)
            return "v"

        results = await asyncio.gather(*(cache.get_or_fetch("k", 60, fetch, source="kite") for _ in range(8)))
        assert all(r.data == "v" for r in results)
        return len(calls)

    assert run(scenario()) == 1


def test_stale_on_error_returns_last_good_value_with_warning() -> None:
    async def scenario():
        cache = MarketCache(None)

        async def good():
            return Fetched([1, 2], ["from upstream"])

        async def bad():
            raise RuntimeError("boom")

        await cache.get_or_fetch("k", 60, good, source="yfinance")
        return await cache.get_or_fetch("k", 0, bad, source="yfinance")

    result = run(scenario())
    assert result.stale is True and result.data == [1, 2]
    assert result.warnings[0] == "from upstream"
    assert "yfinance unavailable" in result.warnings[-1]


def test_no_value_and_upstream_failure_raises_source_unavailable() -> None:
    async def scenario():
        async def bad():
            raise MarketSourceUnavailable("biquote", "down")

        await MarketCache(None).get_or_fetch("k", 60, bad, source="kite")

    with pytest.raises(MarketSourceUnavailable) as info:
        run(scenario())
    assert info.value.source == "biquote"


@pytest.fixture
def clock(monkeypatch):
    """The cache's own clock. The event loop keeps the real one."""
    value = SimpleNamespace(now=1000.0)
    monkeypatch.setattr("backend.market.cache.time", SimpleNamespace(monotonic=lambda: value.now))
    return value


def test_cooldown_serves_the_same_stale_copy_then_retries(clock) -> None:
    async def scenario() -> None:
        cache, calls = MarketCache(None), []

        async def good():
            return "new" if calls else "old"

        async def bad():
            calls.append(1)
            raise RuntimeError("boom")

        def ask(fetch, ttl=0):
            return cache.get_or_fetch("k", ttl, fetch, source="zerodha", retry_after=30)

        first = await ask(good)
        failed = await ask(bad)
        clock.now += 29.5
        waiting = await ask(bad)
        assert len(calls) == 1
        assert failed == waiting  # the same answer, only without a new fetch
        assert (waiting.data, waiting.as_of, waiting.stale) == ("old", first.as_of, True)
        # A copy that is still fresh is served as fresh.
        assert not (await ask(bad, ttl=60)).stale

        clock.now += 0.5
        await ask(bad)
        assert len(calls) == 2
        clock.now += 30
        fresh = await ask(good)
        assert (fresh.data, fresh.stale) == ("new", False) and not cache._retry_at

    run(scenario())


def test_cooldown_without_a_copy_is_unavailable_and_touches_no_other_key(clock) -> None:
    async def scenario() -> list[str]:
        cache, calls = MarketCache(None), []

        async def ask(key, **options):
            async def bad():
                calls.append(key)
                raise RuntimeError("boom")

            with pytest.raises(MarketSourceUnavailable) as info:
                await cache.get_or_fetch(key, 60, bad, source="zerodha", **options)
            assert info.value.source == "zerodha"

        for _ in range(2):
            await ask("a", retry_after=30)
            await ask("b", retry_after=30)
            await ask("default")
        assert set(cache._retry_at) == {"market:v1:a", "market:v1:b"}
        return calls

    assert run(scenario()) == ["a", "b", "default", "default"]


def test_cooldown_keeps_one_shared_fetch_and_survives_a_caller_that_left(clock) -> None:
    async def scenario() -> int:
        cache, calls, release = MarketCache(None), [], asyncio.Event()

        async def slow():
            calls.append(1)
            await release.wait()
            raise RuntimeError("boom")

        def ask():
            return cache.get_or_fetch("k", 60, slow, source="zerodha", retry_after=30)

        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(ask(), 0.01)
        # The fetch goes on, and later callers join it.
        joined = [asyncio.create_task(ask()) for _ in range(3)]
        await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(*joined, return_exceptions=True)
        assert all(isinstance(result, MarketSourceUnavailable) for result in results)
        with pytest.raises(MarketSourceUnavailable):
            await ask()
        return len(calls)

    assert run(scenario()) == 1


def test_a_cancelled_fetch_starts_no_cooldown(clock) -> None:
    async def scenario() -> None:
        cache = MarketCache(None)

        async def slow():
            await asyncio.Event().wait()

        caller = asyncio.create_task(
            cache.get_or_fetch("k", 60, slow, source="zerodha", retry_after=30)
        )
        await asyncio.sleep(0)
        cache._inflight["market:v1:k"].cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert not cache._inflight and not cache._retry_at

    run(scenario())


def test_redis_is_used_and_a_redis_outage_falls_back_to_memory() -> None:
    async def scenario():
        redis = FakeRedis()
        cache = MarketCache(lambda: redis)
        calls = []

        async def fetch():
            calls.append(1)
            return "v"

        await cache.get_or_fetch("k", 60, fetch, source="kite")
        assert any(key.startswith("market:v1:k") for key in redis.data)
        # A fresh cache instance (another worker) sees the Redis value without fetching.
        other = MarketCache(lambda: redis)
        assert (await other.get_or_fetch("k", 60, fetch, source="kite")).data == "v"
        assert len(calls) == 1
        redis.fail = True
        assert (await cache.get_or_fetch("k", 60, fetch, source="kite")).data == "v"

    run(scenario())

from __future__ import annotations

import asyncio
import math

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

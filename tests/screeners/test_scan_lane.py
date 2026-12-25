"""Slow scans must not hold up the rest of the app."""

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from backend.market.sources import kite_source
from backend.screeners import scan_lane as lanes
from backend.screeners.market_reads import build_market_reads


def test_scans_run_one_at_a_time_apart_from_the_shared_threads_and_the_queue_is_bounded():
    release, running, most = threading.Event(), [], []

    def scan(name):
        running.append(name)
        most.append((len(running), threading.current_thread().name))
        release.wait(5)
        running.remove(name)
        return name

    async def scenario():
        app = SimpleNamespace(state=SimpleNamespace())
        lane = lanes.scan_lane(app)
        assert lanes.scan_lane(app) is lane
        for name in ("a", "b", "c", "d"):
            lane.submit("me", name, scan, name)
        lane.submit("me", "a", scan, "again")  # joins the first
        with pytest.raises(lanes.ScanBusy):
            lane.submit("me", "e", scan, "e")
        # The shared threads and the loop stay free while a scan is stuck.
        assert await asyncio.wait_for(asyncio.gather(*(asyncio.to_thread(int, n) for n in range(40))), 2)
        assert await lane.answer("me", "a", 0.01) == (False, None)
        with pytest.raises(KeyError):
            await lane.answer("someone else", "a", 0.01)
        release.set()
        assert [await lane.answer("me", name, 5) for name in "abcd"] == [(True, name) for name in "abcd"]
        with pytest.raises(KeyError):  # handed over once
            await lane.answer("me", "a", 0.01)
        assert await lane.run(scan, "f") == "f"

    asyncio.run(scenario())
    assert {count for count, _ in most} == {1}
    assert all(name.startswith("scan") for _, name in most)


def test_uncollected_answers_are_bounded_and_a_failure_reaches_its_caller():
    def fail():
        raise ValueError("no")

    async def scenario():
        lane = lanes.ScanLane(asyncio.get_running_loop())
        for number in range(12):
            lane.submit("me", str(number), fail)
            await asyncio.sleep(0.02)
        assert len(lane._jobs) <= lanes.MAX_UNCOLLECTED + 1
        with pytest.raises(ValueError):
            await lane.answer("me", "11", 5)

    asyncio.run(scenario())


def test_a_scan_asks_for_prices_through_the_shared_quote_queue(monkeypatch):
    order = []

    class Client:
        def quote(self, keys):
            order.append(keys)
            return {key: {"last_price": 1.0} for key in keys}

    batcher = kite_source.QuoteBatcher(interval=0.05)
    monkeypatch.setattr(kite_source, "_BATCHER", batcher)
    warmer = SimpleNamespace(_ingestion=lambda: SimpleNamespace(kite=Client()))

    async def scenario():
        loop = asyncio.get_running_loop()
        market = build_market_reads(SimpleNamespace(_token_for=lambda key: 1), warmer, lambda: loop)
        batcher._last_call = time.monotonic()  # the queue is closed for a moment
        scan = asyncio.create_task(asyncio.to_thread(market._quote, ["NSE:SCAN"]))
        await asyncio.sleep(0.01)

        async def held(keys):
            order.append(keys)
            return {}

        await batcher.request(["NFO:HELD"], held, protection=True)
        assert await scan == {"NSE:SCAN": {"last_price": 1.0}}

    asyncio.run(scenario())
    assert order == [["NFO:HELD"], ["NSE:SCAN"]]


def test_scheduled_and_requested_scans_take_turns_at_the_broker():
    from backend.screeners.candle_warming import _run_sync

    reading, most = [], []

    async def read():
        reading.append(1)
        most.append(len(reading))
        await asyncio.sleep(0.02)
        reading.pop()

    threads = [threading.Thread(target=_run_sync, args=(read,)) for _ in range(4)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert most == [1, 1, 1, 1]

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from backend.market.envelope import MarketInputError, MarketSourceUnavailable
from backend.market.sources.kite_source import KiteSource, normalize_symbol
from backend.market.sources.yahoo_source import YahooSource
from tests.market.conftest import FakeYFinance, frame


class FakeKiteClient:
    def quote(self, keys):
        return {
            "NSE:NIFTY 50": {"last_price": 20100.0, "ohlc": {"open": 20010.0, "high": 20150.0, "low": 19990.0, "close": 20000.0}},
            "NSE:AAA": {"last_price": 102.0, "ohlc": {"open": 100.0, "high": 103.0, "low": 99.0, "close": 100.0}},
        }


class FakeInstruments:
    def resolve_market_symbol(self, key):
        return {"instrument_token": 256265} if key == "NSE:NIFTY 50" else None


class FakeIngestion:
    def __init__(self, _client) -> None:
        pass

    async def fetch_raw_records(self, token, interval, start, end):
        assert (token, interval) == (256265, "5minute")
        return [{"date": datetime(2026, 12, 11, 9, 15), "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10}]


def source(**kwargs) -> KiteSource:
    async def client():
        return FakeKiteClient()

    return KiteSource(client_factory=client, instruments=FakeInstruments(), ingestion_factory=FakeIngestion, **kwargs)


def test_index_and_equity_quotes_compute_change_from_prev_close() -> None:
    kite = source()
    row = asyncio.run(kite.index_quotes(["NIFTY 50"]))[0]
    assert row["ltp"] == 20100.0 and row["prev_close"] == 20000.0 and row["change"] == 100.0
    assert row["change_pct"] == pytest.approx(0.5)
    assert asyncio.run(kite.equity_quotes(["AAA"]))["AAA"]["change_pct"] == pytest.approx(2.0)


def test_history_maps_records_and_unknown_symbol_is_input_error() -> None:
    kite = source()
    bars = asyncio.run(kite.history("NIFTY 50", "5m", datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 11, tzinfo=timezone.utc)))
    assert bars == [{"t": "2026-12-11T09:15:00", "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5, "v": 10}]
    with pytest.raises(MarketInputError):
        asyncio.run(kite.history("NSE:ZZZ", "5m", datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 11, tzinfo=timezone.utc)))


def test_missing_kite_session_is_source_unavailable() -> None:
    async def no_session():
        raise RuntimeError("Not authenticated")

    with pytest.raises(MarketSourceUnavailable):
        asyncio.run(KiteSource(client_factory=no_session).quote(["NSE:X"]))


def test_normalize_symbol() -> None:
    assert normalize_symbol("nifty bank") == "NSE:NIFTY BANK"
    assert normalize_symbol("RELIANCE") == "NSE:RELIANCE"
    assert normalize_symbol("bse:sensex") == "BSE:SENSEX"
    with pytest.raises(MarketInputError):
        normalize_symbol("a;drop table")


def test_yahoo_daily_history_from_fake_frame() -> None:
    yahoo = YahooSource(loader=lambda: FakeYFinance({"^GSPC": frame([10.0, 11.0, 12.0])}))
    bars = asyncio.run(yahoo.daily_history("^GSPC", datetime(2026, 12, 1), datetime(2026, 12, 12)))
    assert [b["c"] for b in bars] == [10.0, 11.0, 12.0] and bars[-1]["t"].startswith("2026-12-11")


# --- quote limiter / batching -------------------------------------------------------------

import time as _time  # noqa: E402

from backend.market.sources.kite_source import QuoteBatcher  # noqa: E402


class CountingClient:
    def __init__(self) -> None:
        self.calls: list[tuple[float, list[str]]] = []

    def quote(self, keys):
        self.calls.append((_time.monotonic(), list(keys)))
        return {k: {"last_price": 10.0, "ohlc": {"open": 9.0, "high": 11.0, "low": 8.0, "close": 9.5}} for k in keys}


def counting_source(client: CountingClient, interval: float = 0.2, max_keys: int = 500) -> KiteSource:
    async def factory():
        return client

    return KiteSource(client_factory=factory, instruments=FakeInstruments(), batcher=QuoteBatcher(interval, max_keys))


def test_five_concurrent_callers_make_one_kite_quote_call() -> None:
    client = CountingClient()
    kite = counting_source(client)

    async def burst():
        return await asyncio.gather(*(kite.equity_quotes([f"S{i}"]) for i in range(5)))

    results = asyncio.run(burst())
    assert len(client.calls) == 1 and sorted(client.calls[0][1]) == [f"NSE:S{i}" for i in range(5)]
    assert [list(r) for r in results] == [[f"S{i}"] for i in range(5)]  # each caller gets only its keys


def test_second_burst_inside_the_window_waits_for_the_next_slot() -> None:
    client = CountingClient()
    kite = counting_source(client, interval=0.3)

    async def scenario():
        await asyncio.gather(*(kite.equity_quotes(["A"]) for _ in range(3)))
        await asyncio.gather(*(kite.equity_quotes(["B"]) for _ in range(3)))

    asyncio.run(scenario())
    assert len(client.calls) == 2
    assert client.calls[1][0] - client.calls[0][0] >= 0.28


def test_batch_is_capped_and_overflow_goes_to_the_next_window() -> None:
    client = CountingClient()
    kite = counting_source(client, interval=0.05, max_keys=3)

    async def scenario():
        await asyncio.gather(kite.equity_quotes(["A", "B"]), kite.equity_quotes(["C", "D"]))

    asyncio.run(scenario())
    assert [len(keys) for _, keys in client.calls] == [2, 2]


def test_quote_failure_reaches_every_merged_caller_as_source_unavailable() -> None:
    class Broken:
        def quote(self, keys):
            raise RuntimeError("429")

    kite = counting_source(Broken())  # type: ignore[arg-type]

    async def scenario():
        return await asyncio.gather(kite.equity_quotes(["A"]), kite.equity_quotes(["B"]), return_exceptions=True)

    assert all(isinstance(r, MarketSourceUnavailable) for r in asyncio.run(scenario()))


def test_prev_close_is_remembered_for_the_trading_day() -> None:
    kite = counting_source(CountingClient())
    first = asyncio.run(kite.equity_quotes(["A"]))["A"]
    assert first["prev_close"] == 9.5
    kite._baselines._items["NSE:A"]["prev_close"] = 9.0  # the day's baseline wins over later payloads
    row = {"ltp": 10.0, "prev_close": None, "open": None}
    kite._baselines.apply("NSE:A", row)
    assert row["prev_close"] == 9.0 and row["change"] == pytest.approx(1.0)


def test_option_quotes_batch_catalog_strikes_into_one_kite_quote() -> None:
    class Catalog(FakeInstruments):
        def get_distinct_strikes(self, underlying, expiry):
            return [22400.0, 22450.0, 22500.0, 22550.0, 22600.0]

        def window_strikes(self, strikes, atm, k):
            return strikes[1:4]

        def nearest_strike(self, strikes, ref):
            return 22500.0

        def get_option_instruments_for_strikes(self, underlying, expiry, strikes):
            return [
                {"tradingsymbol": f"NIFTY{int(k)}{t}", "strike": k, "option_type": t}
                for k in strikes for t in ("CE", "PE")
            ]

    client = CountingClient()

    async def factory():
        return client

    kite = KiteSource(client_factory=factory, instruments=Catalog(), batcher=QuoteBatcher(0.05))
    out = asyncio.run(kite.option_quotes("NIFTY", datetime(2026, 12, 17).date(), 22510.0, 15))
    assert len(client.calls) == 1 and len(client.calls[0][1]) == 6
    assert all(k.startswith("NFO:NIFTY") for k in client.calls[0][1])
    assert out["atm_strike"] == 22500.0 and [r["strike"] for r in out["chain"]] == [22450.0, 22500.0, 22550.0]
    assert out["chain"][0]["ce"]["ltp"] == 10.0


def test_protection_gets_first_slot_and_cancelled_reads_are_skipped():
    calls = []
    batcher = QuoteBatcher(interval=0, max_keys=1)

    async def read(keys):
        calls.append(keys)
        return {}

    async def scenario():
        ordinary = asyncio.create_task(batcher.request(["other"], read))
        cancelled = asyncio.create_task(batcher.request(["cancelled"], read, protection=True))
        stop = asyncio.create_task(batcher.request(["held"], read, protection=True))
        await asyncio.sleep(0)
        cancelled.cancel()
        await asyncio.gather(ordinary, stop)

    asyncio.run(scenario())
    assert calls == [["held"], ["other"]]


def test_throttle_blocks_shared_quote_reader_across_priorities():
    class Throttle(Exception):
        code = 429

    async def throttled(keys):
        raise Throttle()

    batcher = QuoteBatcher(interval=0)

    async def scenario():
        with pytest.raises(Throttle):
            await batcher.request(["held"], throttled, protection=True)
        with pytest.raises(MarketSourceUnavailable, match="cooldown"):
            await batcher.request(["other"], throttled)

    asyncio.run(scenario())
    assert batcher.calls == 1


def test_protection_uses_its_own_session_after_entering_quote_queue():
    batcher = QuoteBatcher(interval=0)

    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        held_price = 20

        async def first(keys):
            started.set()
            await release.wait()
            return {key: 10 for key in keys}

        async def held(keys):
            return {key: held_price for key in keys}

        ordinary = asyncio.create_task(batcher.request(["NSE:INDEX"], first))
        await started.wait()
        protection = asyncio.create_task(batcher.request(["NFO:HELD"], held, protection=True))
        await asyncio.sleep(0)
        held_price = 30
        release.set()
        assert await ordinary == {"NSE:INDEX": 10}
        assert await protection == {"NFO:HELD": 30}

    asyncio.run(scenario())
    assert batcher.calls == 2


def test_each_quote_waits_for_its_turn_between_processes(monkeypatch):
    from backend.broker_api.core import redis_events
    from backend.market.sources import kite_source

    class Redis:
        def __init__(self):
            self.answers, self.asked = [None, True], []

        async def set(self, key, value, *, nx, px):
            self.asked.append((key, nx, px))
            return self.answers.pop(0) if self.answers else None

    redis = Redis()
    monkeypatch.setattr(redis_events, "get_redis", lambda: redis)

    async def read(keys):
        return {key: len(redis.asked) for key in keys}

    batcher = QuoteBatcher(interval=0, turn=kite_source.take_quote_turn)
    # The other process holds the first turn; this quote goes out on the next one.
    assert asyncio.run(batcher.request(["NSE:A"], read, protection=True)) == {"NSE:A": 2}
    assert redis.asked[0] == ("kite:quote:turn", True, 1100)

    # A turn that never comes, or no Redis at all, delays a quote but never stops it.
    monkeypatch.setattr(kite_source, "QUOTE_TURN_SECONDS", 0.05)
    assert asyncio.run(batcher.request(["NSE:A"], read))["NSE:A"] > 2
    monkeypatch.setattr(redis_events, "get_redis", lambda: (_ for _ in ()).throw(OSError("down")))
    assert "NSE:A" in asyncio.run(batcher.request(["NSE:A"], read))

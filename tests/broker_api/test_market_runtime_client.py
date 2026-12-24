import asyncio
import unittest
from datetime import datetime, timezone
from importlib.util import find_spec
from unittest.mock import AsyncMock, Mock, patch


if find_spec("redis") is not None:
    from backend.broker_api.orders.market_runtime_client import MarketDataRuntime
else:
    MarketDataRuntime = None


@unittest.skipIf(MarketDataRuntime is None, "redis package not installed in test environment")
class MarketDataRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.runtime = MarketDataRuntime()

    def test_get_websocket_status_maps_runtime_status(self):
        self.runtime.runtime_status = {"status": "healthy"}
        self.assertEqual(self.runtime.get_websocket_status(), "CONNECTED")

        self.runtime.runtime_status = {"status": "waiting_for_token"}
        self.assertEqual(self.runtime.get_websocket_status(), "WAITING_FOR_TOKEN")

    def test_normalize_tick_payload_parses_iso_timestamps(self):
        tick = self.runtime._normalize_tick_payload(
            {
                "instrument_token": "256265",
                "last_price": "24850.35",
                "exchange_timestamp": "2026-04-05T04:15:10+00:00",
                "last_trade_time": "2026-04-05T04:15:09+00:00",
            }
        )
        self.assertIsNotNone(tick)
        assert tick is not None
        self.assertEqual(tick["instrument_token"], 256265)
        self.assertEqual(tick["last_price"], 24850.35)
        self.assertIsInstance(tick["exchange_timestamp"], datetime)
        self.assertEqual(tick["exchange_timestamp"].tzinfo, timezone.utc)

    def test_normalize_order_update_payload_uses_runtime_shape(self):
        payload = self.runtime._normalize_order_update_payload(
            {
                "order_id": "123",
                "status": "COMPLETE",
                "exchange": "NFO",
                "tradingsymbol": "NIFTY26APR22500CE",
                "instrument_token": 101,
                "quantity": 50,
                "filled_quantity": 50,
                "average_price": 125.5,
                "order_timestamp": "2026-04-05T04:15:10+00:00",
            }
        )
        self.assertIsNotNone(payload)
        assert payload is not None
        self.assertEqual(payload["order_id"], "123")
        self.assertEqual(payload["instrument_token"], 101)
        self.assertEqual(payload["status"], "COMPLETE")
        self.assertEqual(payload["order_timestamp"], "2026-04-05T04:15:10+00:00")

    def test_tick_listeners_receive_ticks_and_a_failing_listener_is_isolated(self):
        seen = []

        def boom(_token, _tick):
            raise RuntimeError("listener bug")

        self.runtime.add_tick_listener(boom)
        remove = self.runtime.add_tick_listener(
            lambda token, tick: seen.append((token, tick.get("last_price")))
        )
        asyncio.run(
            self.runtime._handle_tick_message(
                {"instrument_token": 256265, "last_price": 25000.5}
            )
        )
        self.assertEqual(seen, [(256265, 25000.5)])
        self.assertEqual(self.runtime.latest_ticks[256265]["last_price"], 25000.5)
        remove()
        asyncio.run(
            self.runtime._handle_tick_message(
                {"instrument_token": 256265, "last_price": 25001.0}
            )
        )
        self.assertEqual(len(seen), 1)

    def test_tick_subscriptions_deliver_in_order_and_close_removes_listener(self):
        previous_count = self.runtime.tick_listener_count
        subscription = self.runtime.subscribe_ticks(maxsize=4)
        asyncio.run(
            self.runtime._handle_tick_message(
                {"instrument_token": 256265, "last_price": 25000.5}
            )
        )
        asyncio.run(
            self.runtime._handle_tick_message(
                {"instrument_token": 256265, "last_price": 25001.0}
            )
        )
        self.assertEqual(subscription.get_nowait()["last_price"], 25000.5)
        self.assertEqual(subscription.get_nowait()["last_price"], 25001.0)
        subscription.close()
        self.assertEqual(self.runtime.tick_listener_count, previous_count)
        asyncio.run(
            self.runtime._handle_tick_message(
                {"instrument_token": 256265, "last_price": 25002.0}
            )
        )
        self.assertIsNone(subscription.get_nowait())

    def test_tick_subscription_drops_oldest_and_counts(self):
        subscription = self.runtime.subscribe_ticks(maxsize=2)
        for price in (25000.5, 25001.0, 25002.0):
            asyncio.run(
                self.runtime._handle_tick_message(
                    {"instrument_token": 256265, "last_price": price}
                )
            )
        self.assertEqual(subscription.dropped, 1)
        self.assertEqual(subscription.get_nowait()["last_price"], 25001.0)
        self.assertEqual(subscription.get_nowait()["last_price"], 25002.0)
        self.assertEqual(self.runtime.dropped, 1)
        self.assertEqual(self.runtime.tick_status_meta()["tick_listener_count"], 1)
        subscription.close()
        self.assertEqual(self.runtime.dropped, 1)

    def test_order_update_listeners_are_called(self):
        seen = []
        self.runtime.add_order_update_listener(
            lambda update: seen.append(update.get("order_id"))
        )
        with (
            patch(
                "backend.broker_api.orders.market_runtime_client.order_event_runtime.ingest_ws_event",
                new=AsyncMock(return_value={"duplicate": False, "canonical_event_id": "event-1"}),
            ),
            patch(
                "backend.broker_api.orders.market_runtime_client.publish_event",
                new=AsyncMock(),
            ),
        ):
            asyncio.run(
                self.runtime._handle_order_update_message(
                    {"order_id": "order-1", "status": "COMPLETE"}
                )
            )

        self.assertEqual(seen, ["order-1"])


if __name__ == "__main__":
    unittest.main()


def test_paper_engine_skips_ticks_for_tokens_it_does_not_trade():
    import asyncio as _asyncio

    from backend.paper_runtime.market_engine import PaperMarketEngine

    class Svc:
        def __init__(self):
            self.ticks = []

        async def active_market_tokens(self):
            return [111]

        async def process_tick(self, tick):
            self.ticks.append(tick["instrument_token"])

    class NoRedis:
        def pubsub(self):
            raise AssertionError("not used")

    async def run():
        svc = Svc()
        engine = PaperMarketEngine(service=svc, redis_client=NoRedis())
        await engine.sync_subscriptions()
        await engine.process_tick({"instrument_token": 111, "last_price": 1.0})
        await engine.process_tick({"instrument_token": 999, "last_price": 1.0})
        return svc.ticks

    assert _asyncio.run(run()) == [111]


class MarketRuntimeSigningTests(unittest.TestCase):
    base = "http://runtime.test"
    config = {
        "MARKET_RUNTIME_REQUIRE_AUTH": "1",
        "MARKET_RUNTIME_AUTH_ACCOUNT": "demo-account",
        "MARKET_RUNTIME_AUTH_SECRET": "fixture-only-" + "x" * 20,
    }

    def test_privileged_calls_use_final_body_and_decoded_owner_path(self):
        import httpx
        from backend.broker_api import broker_api
        from backend.broker_api.orders.market_runtime_client import MarketRuntimeClient

        requests = []

        def accept(request):
            requests.append(request)
            return httpx.Response(200, json={})

        transport = httpx.MockTransport(accept)
        async_client, sync_client = httpx.AsyncClient, httpx.Client

        async def subscriptions():
            client = MarketRuntimeClient(self.base)
            try:
                await client.set_owner_subscriptions("backend:options-sessions", {9: "full"})
                await client.get_status()
                await client.delete_owner("backend:options-sessions")
            finally:
                await client.aclose()

        with (
            patch.dict("os.environ", self.config, MARKET_RUNTIME_HTTP_URL=self.base),
            patch("backend.broker_api.core.market_runtime_auth.time.time", return_value=1700000000),
            patch("backend.broker_api.core.market_runtime_auth.secrets.token_hex",
                  side_effect=["0123456789abcdef0123456789abcdef", "a" * 32, "b" * 32, "c" * 32]),
            patch.object(httpx, "AsyncClient", lambda **kw: async_client(transport=transport, **kw)),
            patch.object(httpx, "Client", lambda **kw: sync_client(transport=transport, **kw)),
            patch.object(broker_api, "SessionLocal"),
            patch.object(broker_api, "_parse_and_backfill_underlying",
                         return_value={"processed": 0, "updated": 0, "skipped": 0}),
        ):
            asyncio.run(subscriptions())
            result = broker_api._sync_instruments(False, True)

        self.assertTrue(result["go_reload"]["notified"])
        self.assertEqual([r.method for r in requests], ["PUT", "GET", "DELETE", "POST"])
        self.assertEqual(requests[-1].url.path, "/internal/market-runtime/instruments/refresh")
        self.assertEqual(requests[0].content, b'{"tokens":{"9":"full"}}')
        self.assertIn(b"backend%3Aoptions-sessions", requests[0].url.raw_path)
        # Shared with the Go verifier. No newline follows the body digest.
        self.assertEqual(requests[0].headers["X-Market-Signature"],
                         "de65890a362b366dc7518820fad08eeff9c68de9780b5b0bfce90d3998859600")
        self.assertEqual(len({r.headers["X-Market-Nonce"] for r in requests}), 4)
        for request in requests:
            self.assertEqual(request.headers["X-Market-Time"], "1700000000")
            self.assertRegex(request.headers["X-Market-Signature"], r"^[a-f0-9]{64}$")
            self.assertNotIn(self.config["MARKET_RUNTIME_AUTH_SECRET"], str(request.headers))

    def test_signing_config_is_opt_in_and_invalid_config_fails_closed(self):
        from backend.broker_api.core.market_runtime_auth import market_runtime_auth

        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(market_runtime_auth(self.base))
        for override in (
            {"MARKET_RUNTIME_REQUIRE_AUTH": ""},
            {"MARKET_RUNTIME_REQUIRE_AUTH": "true"},
            {"MARKET_RUNTIME_AUTH_ACCOUNT": ""},
            {"MARKET_RUNTIME_AUTH_ACCOUNT": "a\nb"},
            {"MARKET_RUNTIME_AUTH_SECRET": ""},
            {"MARKET_RUNTIME_AUTH_SECRET": "short-fixture"},
            {"MARKET_RUNTIME_AUTH_SECRET": " " + "x" * 32},
        ):
            with patch.dict("os.environ", {**self.config, **override}), self.assertRaises(ValueError) as error:
                market_runtime_auth(self.base)
            self.assertNotIn("short-fixture", str(error.exception))

    def test_privileged_client_rejects_queries_and_does_not_follow_redirects(self):
        import httpx
        from backend.broker_api.orders.market_runtime_client import MarketRuntimeClient

        requests = []

        def redirect(request):
            requests.append(request)
            return httpx.Response(307, headers={"Location": "http://elsewhere.test/"})

        async_client = httpx.AsyncClient
        transport = httpx.MockTransport(redirect)

        async def run():
            with self.assertRaises(ValueError):
                MarketRuntimeClient(self.base + "?query=1")
            client = MarketRuntimeClient(self.base)
            try:
                with self.assertRaises(ValueError):
                    await client._request_json("GET", "/internal/market-runtime/status?query=1")
                with self.assertRaises(httpx.HTTPStatusError):
                    await client.get_status()
            finally:
                await client.aclose()

        with (
            patch.dict("os.environ", self.config),
            patch.object(httpx, "AsyncClient", lambda **kw: async_client(transport=transport, **kw)),
        ):
            asyncio.run(run())
        self.assertEqual([r.url.host for r in requests], ["runtime.test"])

    def test_instrument_lookups_use_signed_token_and_queryless_symbol_requests_when_enabled(self):
        import httpx
        from backend.broker_api.instruments import instruments_repository as instruments

        requests = []

        def lookup(request):
            requests.append(request)
            return httpx.Response(200, json={"instrument_token": 9})

        sync_client = httpx.Client
        transport = httpx.MockTransport(lookup)
        repo = instruments.InstrumentsRepository()
        for flag in ("1", "0"):
            with (
                patch.dict("os.environ", self.config, MARKET_RUNTIME_REQUIRE_AUTH=flag),
                patch.object(httpx, "Client", lambda **kw: sync_client(transport=transport, **kw)),
                patch.object(instruments, "_sync_client", None),
                patch.object(instruments, "_sync_breaker", instruments._CircuitBreaker()),
            ):
                with instruments._get_sync():
                    self.assertEqual(repo._lookup_token_via_http(9), {"instrument_token": 9})
                    self.assertEqual(repo._lookup_symbol_via_http("NFO", "TEST"), {"instrument_token": 9})
        by_token, by_symbol, legacy_token, legacy_symbol = requests
        self.assertEqual(by_token.url.path, "/instruments/9")
        self.assertEqual(by_symbol.method, "POST")
        self.assertEqual(by_symbol.url.path, "/instruments/by-symbol")
        self.assertEqual(by_symbol.content, b'{"exchange":"NFO","symbol":"TEST"}')
        for request in (by_token, by_symbol):
            self.assertFalse(request.url.query)
            self.assertIn("X-Market-Signature", request.headers)
        self.assertEqual(legacy_symbol.method, "GET")
        self.assertEqual(dict(legacy_symbol.url.params), {"exchange": "NFO", "symbol": "TEST"})
        for request in (legacy_token, legacy_symbol):
            self.assertNotIn("X-Market-Signature", request.headers)


@unittest.skipIf(MarketDataRuntime is None, "redis package not installed in test environment")
class OrderedFeedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from backend.broker_api.orders.market_runtime_client import FeedGap

        self.gap = FeedGap
        with patch("backend.broker_api.orders.market_runtime_client.get_redis", return_value=AsyncMock()):
            self.runtime = MarketDataRuntime()

    @staticmethod
    def tick(sequence, **changes):
        return {
            "instrument_token": 9, "last_price": 42, "feed_epoch": "123",
            "shard_id": 1, "sequence": sequence, "received_at": datetime.now(timezone.utc).isoformat(),
            **changes,
        }

    async def test_order_checked_before_instrument_filter_and_across_restarts(self):
        sub = self.runtime.subscribe_ordered_ticks(max_age_seconds=5, cursors={1: ("123", 4)})
        for tick in [self.tick(5), self.tick(1, shard_id=2), self.tick(6, instrument_token=10)]:
            await self.runtime._handle_tick_message(tick)
        self.assertEqual([(await sub.get())["sequence"] for _ in range(3)], [5, 1, 6])
        for payload, reason in [
            (self.tick(8), "sequence_gap"), (self.tick(6), "duplicate_or_reordered"),
            (self.tick(5), "duplicate_or_reordered"), (self.tick(1, feed_epoch="124"), "epoch_changed"),
            (self.tick(None), "invalid_cursor"), (self.tick(7, replayed=True), "replayed_input"),
        ]:
            resumed = self.runtime.subscribe_ordered_ticks(max_age_seconds=5, cursors={1: ("123", 6)})
            await self.runtime._handle_tick_message(payload)
            with self.assertRaisesRegex(self.gap, reason):
                await resumed.get()
        self.assertEqual(sub.gap, "sequence_gap")
        self.assertFalse(self.runtime.latest_ticks[9].get("replayed"))

    async def test_recovery_is_bounded_and_polling_does_not_cancel_redis(self):
        import json

        self.runtime.runtime_status = {"replay_enabled": True}

        def resume():
            return self.runtime.subscribe_ordered_ticks(
                max_age_seconds=5, cursors={1: ("123", 4)}, maxsize=2, reconstruct=True,
            )

        rows = [(f"123-{i}", {"tick": json.dumps(self.tick(i))}) for i in (5, 6)]
        seen = []
        self.runtime.add_tick_listener(lambda _, tick: seen.append(tick["sequence"]))

        async def history(*args, **kwargs):
            await asyncio.sleep(0.02)
            return rows

        self.runtime.redis.xrange.side_effect = history
        resumed = resume()
        await self.runtime._handle_tick_message(self.tick(7))
        batch = await resumed.get(poll_seconds=0.005)
        self.assertEqual([(item["sequence"], bool(item.get("replayed"))) for item in batch],
                         [(5, True), (6, True), (7, False)])
        self.assertEqual(seen, [7])
        resumed.close()
        rows.pop()
        incomplete = resume()
        await self.runtime._handle_tick_message(self.tick(7))
        with self.assertRaisesRegex(self.gap, "replay_incomplete"):
            await incomplete.get()
        for item, reason in [(self.tick(8), "sequence_gap"), (self.tick(7, feed_epoch="124"), "epoch_changed")]:
            blocked = resume()
            await self.runtime._handle_tick_message(item)
            with self.assertRaisesRegex(self.gap, reason):
                await blocked.get()
        self.assertEqual(self.runtime.redis.xrange.await_count, 2)

    async def test_overflow_disconnect_and_stale_input_do_not_starve_protection(self):
        seen = []
        self.runtime.add_tick_listener(lambda token, tick: seen.append(tick["sequence"]))
        slow = self.runtime.subscribe_ordered_ticks(max_age_seconds=5, maxsize=1)
        fast = self.runtime.subscribe_ordered_ticks(max_age_seconds=5)
        await self.runtime._handle_tick_message(self.tick(1))
        await self.runtime._handle_tick_message(self.tick(2))
        with self.assertRaisesRegex(self.gap, "queue_overflow"):
            slow.get_nowait()
        self.assertEqual(slow.dropped, 1)
        self.assertEqual([fast.get_nowait()["sequence"] for _ in range(2)], [1, 2])
        waiter = asyncio.create_task(fast.get())
        await asyncio.sleep(0)
        with patch("backend.broker_api.orders.market_runtime_client.heartbeat"):
            await self.runtime._handle_status_message({"shards": [{"shard_id": 1, "connected": False}]})
        with self.assertRaisesRegex(self.gap, "shard_disconnected"):
            await waiter
        for index, field in enumerate(("received_at", "exchange_timestamp"), start=3):
            fresh = self.runtime.subscribe_ordered_ticks(max_age_seconds=5)
            await self.runtime._handle_tick_message(self.tick(index, **{field: "2001-01-01T00:00:00+00:00"}))
            with self.assertRaisesRegex(self.gap, "stale_or_invalid_timestamp"):
                await fresh.get()
        self.assertEqual(seen, [1, 2, 3, 4])
        self.assertEqual(self.runtime.latest_ticks[9]["sequence"], 4)
        self.assertEqual(self.runtime.tick_status_meta()["feed_gaps"], 4)

    async def test_buffered_redis_burst_allows_ordered_reader_to_drain(self):
        runtime = self.runtime
        stream = runtime.subscribe_ordered_ticks(max_age_seconds=5, maxsize=128)
        wire = AsyncMock()
        runtime.redis.pubsub = Mock(return_value=wire)
        seen = []
        runtime.add_tick_listener(lambda _, tick: seen.append(tick["sequence"]))

        async def buffered(**kwargs):
            sequence = len(seen) + 1
            if sequence == 512:
                runtime._running = False
            return {"type": "message", "data": self.tick(sequence, depth={"buy": [sequence]})}

        wire.get_message.side_effect = buffered
        runtime._running = True
        producer = asyncio.create_task(runtime._ticks_loop())
        await asyncio.sleep(0)
        try:
            for sequence in range(1, 513):
                tick = await stream.get()
                self.assertEqual(tick["sequence"], sequence)
                tick["depth"]["buy"].clear()
            self.assertEqual(runtime.latest_ticks[9]["depth"]["buy"], [512])
            self.assertEqual(seen, list(range(1, 513)))
            self.assertEqual(stream.dropped, 0)
        finally:
            runtime._running = False
            await producer
            stream.close()

    async def test_replay_is_contiguous_and_never_fed_to_live_listeners(self):
        import json

        rows = [(f"123-{i}", {"tick": json.dumps(self.tick(i))}) for i in (5, 6)]
        self.runtime.redis.xrange.return_value = rows
        sub = self.runtime.subscribe_ordered_ticks(max_age_seconds=5)
        ticks = await self.runtime.replay_ticks(1, "123", 4, 6)
        self.runtime.redis.xrange.assert_awaited_once_with("market:ordered:1", min="123-5", max="123-6", count=2)
        self.assertEqual([tick["sequence"] for tick in ticks if tick["replayed"]], [5, 6])
        self.assertIsNone(sub.get_nowait())
        self.assertFalse(self.runtime.latest_ticks)
        for incomplete in (rows[1:], rows[::-1], [rows[0], rows[0]]):
            self.runtime.redis.xrange.return_value = incomplete
            with self.assertRaises(self.gap):
                await self.runtime.replay_ticks(1, "123", 4, 6)
        self.runtime.redis.xrange.side_effect = ConnectionError()
        with self.assertRaisesRegex(self.gap, "replay_unavailable"):
            await self.runtime.replay_ticks(1, "123", 4, 6)

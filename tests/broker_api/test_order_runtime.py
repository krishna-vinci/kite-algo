import json
import os
import unittest
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from backend.broker_api.instruments.instruments_repository import InstrumentsRepository
from backend.broker_api.orders.order_runtime import (
    CanonicalOrderEventRuntime,
    RealTimePositionsService,
    _acquire_advisory_lock_session,
    _close_locked_session,
    ensure_order_runtime_schema_compatibility,
    order_loop_interval,
)
from backend.broker_api.orders.autoslice import (
    autoslice_parent_id,
    recover_autoslice_children,
    should_autoslice,
)


async def _run_to_thread_inline(func, /, *args, **kwargs):
    return func(*args, **kwargs)


class FakeResult:
    def __init__(self, rows=None, one=None, scalar=None):
        self._rows = rows or []
        self._one = one
        self._scalar = scalar

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._one

    def scalar_one_or_none(self):
        return self._scalar


class FakeLockSession:
    def __init__(self, connection):
        self.connection = connection
        self.info = {}
        self.rollback = MagicMock()
        self.close = MagicMock()


class FakeApplyDB:
    def __init__(self, positions, pending_trades):
        self.positions = positions
        self.pending_trades = pending_trades
        self.applied_trade_ids = set()

    def execute(self, statement, params=None):
        params = params or {}
        sql = str(statement)

        if "SELECT trade_id, instrument_token" in sql:
            rows = [
                SimpleNamespace(**trade)
                for trade in self.pending_trades
                if trade["account_id"] == params["account_id"]
                and trade["order_id"] == params["order_id"]
                and trade["trade_id"] not in self.applied_trade_ids
            ]
            return FakeResult(rows=rows)

        if "SELECT COALESCE(MAX(reconcile_version), 0)" in sql:
            versions = [position["reconcile_version"] for position in self.positions.values()] or [0]
            return FakeResult(one=(max(versions),))

        if "SELECT net_quantity, buy_quantity, sell_quantity, buy_value, sell_value" in sql:
            key = (params["account_id"], params["instrument_token"], params["product"])
            position = self.positions.get(key)
            if not position:
                return FakeResult(one=None)
            return FakeResult(
                one=(
                    position["net_quantity"],
                    position["buy_quantity"],
                    position["sell_quantity"],
                    position["buy_value"],
                    position["sell_value"],
                    position["version"],
                    position["reconcile_version"],
                    position["average_price"],
                    position["realized_pnl"],
                )
            )

        if "UPDATE account_positions" in sql:
            key = (params["account_id"], params["instrument_token"], params["product"])
            self.positions[key].update(
                {
                    "net_quantity": params["net_quantity"],
                    "buy_quantity": params["buy_quantity"],
                    "sell_quantity": params["sell_quantity"],
                    "buy_value": params["buy_value"],
                    "sell_value": params["sell_value"],
                    "average_price": params["average_price"],
                    "realized_pnl": params["realized_pnl"],
                    "reconcile_version": params["reconcile_version"],
                    "version": params["version"],
                }
            )
            return FakeResult()

        if "INSERT INTO account_positions" in sql:
            key = (params["account_id"], params["instrument_token"], params["product"])
            self.positions[key] = {
                "net_quantity": params["net_quantity"],
                "buy_quantity": params["buy_quantity"],
                "sell_quantity": params["sell_quantity"],
                "buy_value": params["buy_value"],
                "sell_value": params["sell_value"],
                "average_price": params["average_price"],
                "realized_pnl": params["realized_pnl"],
                "reconcile_version": params["reconcile_version"],
                "version": 1,
            }
            return FakeResult()

        if "UPDATE order_trade_fills" in sql:
            self.applied_trade_ids.add(params["trade_id"])
            return FakeResult()

        raise AssertionError(f"Unhandled SQL in test fake: {sql}")


class FakeRedisPipeline:
    def __init__(self, redis_client):
        self.redis_client = redis_client
        self.ops = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def sadd(self, key, *values):
        self.ops.append(("sadd", key, values))
        return self

    def srem(self, key, *values):
        self.ops.append(("srem", key, values))
        return self

    def delete(self, key):
        self.ops.append(("delete", key, ()))
        return self

    def hset(self, key, mapping):
        self.ops.append(("hset", key, mapping))
        return self

    async def execute(self):
        for op, key, payload in self.ops:
            if op == "sadd":
                await self.redis_client.sadd(key, *payload)
            elif op == "srem":
                for value in payload:
                    await self.redis_client.srem(key, value)
            elif op == "delete":
                await self.redis_client.delete(key)
            elif op == "hset":
                await self.redis_client.hset(key, mapping=payload)
        self.ops.clear()


class FakeRedis:
    def __init__(self):
        self.hashes = {}
        self.sets = {}

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def hset(self, key, mapping):
        bucket = self.hashes.setdefault(key, {})
        bucket.update(mapping)

    async def smembers(self, key):
        return set(self.sets.get(key, set()))

    async def sadd(self, key, *values):
        self.sets.setdefault(key, set()).update(str(value) for value in values)

    async def srem(self, key, value):
        self.sets.setdefault(key, set()).discard(str(value))

    async def delete(self, key):
        self.hashes.pop(key, None)
        self.sets.pop(key, None)

    def pipeline(self):
        return FakeRedisPipeline(self)


class FakeCompatDB:
    def __init__(self):
        self.statements = []
        self.commit = MagicMock()
        self.rollback = MagicMock()
        self.close = MagicMock()

    def execute(self, statement, params=None):
        self.statements.append(str(statement))
        return FakeResult()


class OrderRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def test_rest_order_and_trade_times(self):
        runtime = CanonicalOrderEventRuntime(execution_links_store=MagicMock())
        order_at = datetime(2026, 12, 9, 18, 31)
        expected = datetime(2026, 12, 9, 13, 1, tzinfo=timezone.utc)
        db = MagicMock()
        with patch("backend.broker_api.orders.order_runtime.SessionLocal") as sessions:
            sessions.begin.return_value = nullcontext(db)
            runtime._queue_order_book("kite:A", [{
                "order_id": "O1", "status": "COMPLETE", "order_timestamp": order_at,
                "exchange_update_timestamp": "2026-12-09 18:31:00.123",
            }])
        observations = db.execute.call_args.args[1]
        self.assertEqual(observations[0]["event_timestamp"], expected.replace(microsecond=123000))
        self.assertEqual(observations[0]["exchange_update_timestamp"], observations[0]["event_timestamp"])

        for raw in (order_at, "2026-12-09 18:31:00", "2026-12-09T18:31:00+05:30", expected):
            with self.subTest(raw=raw):
                runtime._store_trade_fills(db, "kite:A", "O1", [{"trade_id": "T1", "fill_timestamp": raw}])
                self.assertEqual(db.execute.call_args.args[1]["fill_timestamp"], expected)

    async def test_postback_and_go_order_times(self):
        from backend.broker_api.orders.models import PostbackPayload

        runtime = CanonicalOrderEventRuntime()
        runtime.ingest_event = AsyncMock()
        db = MagicMock()
        payload = PostbackPayload.model_construct(order_id="O1", order_timestamp="2026-12-09 18:31:00")
        await runtime.ingest_webhook_event(payload, "test", db)
        postback = runtime.ingest_event.call_args.kwargs
        normalized = runtime.normalize_payload(postback["source"], postback["payload"])
        expected = datetime(2026, 12, 9, 13, 1, tzinfo=timezone.utc)
        self.assertEqual(normalized["event_timestamp"], expected)
        self.assertEqual(payload.get_event_timestamp(), expected)

        from backend.broker_api.orders.market_runtime_client import MarketDataRuntime

        for raw in ("2026-12-09T18:31:00+05:30", "2026-12-09T13:01:00Z"):
            payload = MarketDataRuntime._normalize_order_update_payload(
                None, {"order_id": "O1", "order_timestamp": raw, "exchange_update_timestamp": "0001-01-01T00:00:00Z"}
            )
            await runtime.ingest_ws_event(payload, "test")
            ws = runtime.ingest_event.call_args.kwargs
            self.assertEqual(runtime.normalize_payload(ws["source"], ws["payload"])["event_timestamp"], expected)

    async def test_redis_worker_event_serializes_datetimes(self):
        from backend.broker_api.core.redis_events import publish_event

        redis = MagicMock(publish=AsyncMock())
        at = datetime(2026, 12, 9, 13, 1, tzinfo=timezone.utc)
        with patch("backend.broker_api.core.redis_events.get_redis", return_value=redis):
            await publish_event("worker.execution.events", {"fill": {"at": at}})
        channel, payload = redis.publish.call_args.args
        self.assertEqual(channel, "worker.execution.events")
        self.assertEqual(json.loads(payload), {"fill": {"at": "2026-12-09T13:01:00+00:00"}})

    def test_order_loop_interval_uses_fast_cadence_for_session_windows(self):
        now = datetime(2026, 9, 29, 10, 0, tzinfo=timezone.utc)
        active = lambda _exchange, moment: moment is now

        for window in ("in-session", "pre-open", "after-close"):
            with self.subTest(window=window):
                self.assertEqual(
                    order_loop_interval(now, session_open_fn=active),
                    (1.0, 30.0),
                )

    def test_order_loop_interval_uses_offhours_cadence_outside_session_windows(self):
        now = datetime(2026, 9, 27, 10, 0, tzinfo=timezone.utc)
        inactive = lambda _exchange, _moment: False

        self.assertEqual(order_loop_interval(now, session_open_fn=inactive), (15.0, 600.0))

    def test_order_loop_interval_offhours_values_are_env_overridable(self):
        now = datetime(2026, 9, 27, 10, 0, tzinfo=timezone.utc)
        inactive = lambda _exchange, _moment: False
        overrides = {
            "ORDER_WORKER_OFFHOURS_INTERVAL_S": "7",
            "POSITIONS_RECONCILE_OFFHOURS_INTERVAL_S": "70",
        }

        with patch.dict(os.environ, overrides, clear=True):
            self.assertEqual(
                order_loop_interval(now, session_open_fn=inactive),
                (7.0, 70.0),
            )

    def test_autoslice_parent_is_read_from_kite_child_tags(self):
        self.assertEqual(
            autoslice_parent_id({"tags": ["autoslice", "autoslice:240001"]}),
            "240001",
        )
        self.assertIsNone(autoslice_parent_id({"tags": ["autoslice"]}))
        self.assertTrue(should_autoslice("NFO"))
        self.assertFalse(should_autoslice("NSE"))

    def test_autoslice_child_inherits_exactly_one_parent_run_link(self):
        runtime = CanonicalOrderEventRuntime(
            basket_store=MagicMock(),
            bracket_store=MagicMock(),
            execution_links_store=MagicMock(),
        )
        row = SimpleNamespace(
            account_id="kite:A",
            order_id="CHILD-1",
            payload_json={"tags": ["autoslice:PARENT-1"]},
        )
        db = MagicMock()
        db.execute.return_value = FakeResult(rows=[("run-1",), ("run-1",)])

        runtime._link_autoslice_child(db, row)

        runtime.execution_links_store.upsert_order_link.assert_called_once_with(
            strategy_run_id="run-1",
            account_id="kite:A",
            broker_order_id="CHILD-1",
            db=db,
        )

    def test_ambiguous_autoslice_parent_ownership_is_not_linked(self):
        runtime = CanonicalOrderEventRuntime(
            basket_store=MagicMock(),
            bracket_store=MagicMock(),
            execution_links_store=MagicMock(),
        )
        row = SimpleNamespace(
            account_id="kite:A",
            order_id="CHILD-1",
            payload_json={"tags": ["autoslice:PARENT-1"]},
        )
        db = MagicMock()
        db.execute.return_value = FakeResult(rows=[("run-1",), ("run-2",)])

        runtime._link_autoslice_child(db, row)

        runtime.execution_links_store.upsert_order_link.assert_not_called()

    async def test_an_unowned_autoslice_child_is_requeued_not_processed(self):
        runtime = CanonicalOrderEventRuntime(
            basket_store=MagicMock(),
            bracket_store=MagicMock(),
            execution_links_store=MagicMock(),
        )
        row = SimpleNamespace(
            id=7,
            account_id="kite:A",
            order_id="CHILD-1",
            payload_json={"tags": ["autoslice:PARENT-1"]},
        )
        db = MagicMock()
        db.begin_nested.return_value = nullcontext()

        with patch(
            "backend.broker_api.orders.order_runtime.ensure_order_runtime_schema_compatibility",
            AsyncMock(),
        ), patch(
            "backend.broker_api.orders.order_runtime._acquire_advisory_lock_session",
            AsyncMock(return_value=db),
        ), patch(
            "backend.broker_api.orders.order_runtime._release_advisory_lock"
        ), patch(
            "backend.broker_api.orders.order_runtime._close_locked_session"
        ), patch.object(
            runtime, "_claim_pending_events", return_value=[row]
        ), patch.object(
            runtime, "_upsert_projection_from_event", return_value=False
        ):
            processed = await runtime.process_pending_events(batch_size=10)

        self.assertEqual(processed, 0)
        retry_sql = [str(call.args[0]) for call in db.execute.call_args_list]
        self.assertTrue(any("processing_state = 'pending'" in sql for sql in retry_sql))
        self.assertGreaterEqual(db.commit.call_count, 2)
        runtime.basket_store.apply_order_event.assert_not_called()

    def test_recover_autoslice_children_links_and_requeues_in_one_transaction(self):
        class RecordingSession:
            def __init__(self):
                self.sql = []
                self.committed = False

            def execute(self, statement, params=None):
                self.sql.append(str(statement))

                class Result:
                    rowcount = 2

                return Result()

            def commit(self):
                self.committed = True

            def rollback(self):
                raise AssertionError("successful recovery must not roll back")

            def close(self):
                pass

        class Factory:
            def __init__(self):
                self.session = RecordingSession()

            def __call__(self):
                return self.session

        factory = Factory()
        requeued = recover_autoslice_children(
            factory,
            account_id="kite:A",
            run_id="run-1",
            parent_order_id="PARENT-1",
        )

        self.assertEqual(requeued, 2)
        self.assertTrue(factory.session.committed)
        self.assertTrue(any("DO NOTHING" in sql for sql in factory.session.sql))
        self.assertTrue(any("processing_state = 'pending'" in sql for sql in factory.session.sql))

    async def test_schema_compatibility_adds_processing_started_at_once(self):
        fake_db = FakeCompatDB()

        with patch("backend.broker_api.orders.order_runtime.SessionLocal", return_value=fake_db), patch(
            "backend.broker_api.orders.order_runtime._ORDER_RUNTIME_SCHEMA_COMPAT_READY", False
        ):
            await ensure_order_runtime_schema_compatibility()
            await ensure_order_runtime_schema_compatibility()

        alter_calls = [sql for sql in fake_db.statements if "ADD COLUMN IF NOT EXISTS processing_started_at" in sql]
        self.assertEqual(len(alter_calls), 1)
        fake_db.commit.assert_called_once()
        fake_db.rollback.assert_not_called()

    async def test_acquire_advisory_lock_retries_with_fresh_sessions(self):
        connections = [MagicMock(), MagicMock(), MagicMock()]
        sessions = [FakeLockSession(connection) for connection in connections]

        with patch("backend.broker_api.orders.order_runtime.engine.connect", side_effect=connections), patch(
            "backend.broker_api.orders.order_runtime.Session",
            side_effect=sessions,
        ), patch(
            "backend.broker_api.orders.order_runtime._try_advisory_lock",
            side_effect=[False, False, True],
        ):
            session = await _acquire_advisory_lock_session(99, timeout_seconds=1.0)

        self.assertIs(session, sessions[2])
        sessions[0].rollback.assert_called_once()
        sessions[1].rollback.assert_called_once()
        sessions[0].close.assert_called_once()
        sessions[1].close.assert_called_once()
        sessions[2].close.assert_not_called()
        connections[0].close.assert_called_once()
        connections[1].close.assert_called_once()
        connections[2].close.assert_not_called()

    def test_close_locked_session_invalidates_connection_when_requested(self):
        connection = MagicMock()
        session = FakeLockSession(connection)
        session.info["_advisory_lock_connection"] = connection

        _close_locked_session(session, invalidate_connection=True)

        session.close.assert_called_once()
        connection.invalidate.assert_called_once()
        connection.close.assert_called_once()

    def test_apply_pending_trade_fills_handles_reduce_flip_and_close(self):
        runtime = CanonicalOrderEventRuntime()
        account_id = "kite:AB1234"
        key = (account_id, 12345, "MIS")
        db = FakeApplyDB(
            positions={
                key: {
                    "net_quantity": 10,
                    "buy_quantity": 10,
                    "sell_quantity": 0,
                    "buy_value": 1000.0,
                    "sell_value": 0.0,
                    "average_price": 100.0,
                    "realized_pnl": 0.0,
                    "reconcile_version": 1,
                    "version": 1,
                }
            },
            pending_trades=[
                {
                    "account_id": account_id,
                    "order_id": "OID-1",
                    "trade_id": "T1",
                    "instrument_token": 12345,
                    "exchange": "NSE",
                    "tradingsymbol": "SBIN",
                    "product": "MIS",
                    "transaction_type": "SELL",
                    "quantity": 4,
                    "price": 110.0,
                    "fill_timestamp": "2026-04-05T09:16:00+00:00",
                },
                {
                    "account_id": account_id,
                    "order_id": "OID-1",
                    "trade_id": "T2",
                    "instrument_token": 12345,
                    "exchange": "NSE",
                    "tradingsymbol": "SBIN",
                    "product": "MIS",
                    "transaction_type": "SELL",
                    "quantity": 10,
                    "price": 90.0,
                    "fill_timestamp": "2026-04-05T09:17:00+00:00",
                },
                {
                    "account_id": account_id,
                    "order_id": "OID-1",
                    "trade_id": "T3",
                    "instrument_token": 12345,
                    "exchange": "NSE",
                    "tradingsymbol": "SBIN",
                    "product": "MIS",
                    "transaction_type": "BUY",
                    "quantity": 4,
                    "price": 80.0,
                    "fill_timestamp": "2026-04-05T09:18:00+00:00",
                },
            ],
        )

        applied = runtime._apply_pending_trade_fills(db, account_id, "OID-1")

        self.assertEqual(applied, 3)
        self.assertEqual(db.applied_trade_ids, {"T1", "T2", "T3"})
        final_position = db.positions[key]
        self.assertEqual(final_position["net_quantity"], 0)
        self.assertEqual(final_position["average_price"], 0.0)
        self.assertEqual(final_position["buy_quantity"], 14)
        self.assertEqual(final_position["sell_quantity"], 14)
        self.assertEqual(final_position["buy_value"], 1320.0)
        self.assertEqual(final_position["sell_value"], 1340.0)
        self.assertAlmostEqual(final_position["realized_pnl"], 20.0)

    async def test_get_positions_computes_short_side_pnl_from_overlay(self):
        account_id = "kite:AB1234"
        position_key = "NSE:SBIN:MIS"
        service = RealTimePositionsService()
        redis_client = FakeRedis()
        redis_client.hashes[service._base_key(account_id)] = {
            position_key: json.dumps(
                {
                    "position_key": position_key,
                    "account_id": account_id,
                    "instrument_token": 12345,
                    "tradingsymbol": "SBIN",
                    "exchange": "NSE",
                    "product": "MIS",
                    "quantity": -5,
                    "buy_quantity": 0,
                    "sell_quantity": 5,
                    "buy_value": 0.0,
                    "sell_value": 500.0,
                    "average_price": 100.0,
                    "realized_pnl": 10.0,
                    "last_price": 95.0,
                    "close_price": 95.0,
                    "last_reconciled_at": None,
                }
            )
        }
        redis_client.hashes[service._ltp_key(account_id)] = {position_key: "90.0"}

        with patch("backend.broker_api.orders.order_runtime.get_redis", return_value=redis_client):
            positions = await service.get_positions(account_id, corr_id="test")

        position = positions[position_key]
        self.assertEqual(position.last_price, 90.0)
        self.assertEqual(position.unrealized_pnl, 50.0)
        self.assertEqual(position.realized_pnl, 10.0)
        self.assertEqual(position.pnl, 60.0)
        self.assertEqual(position.day_change, 25.0)

    async def test_process_ticks_updates_overlay_and_publishes_delta(self):
        account_id = "kite:AB1234"
        position_key = "NSE:SBIN:MIS"
        service = RealTimePositionsService()
        redis_client = FakeRedis()
        redis_client.hashes[service._base_key(account_id)] = {
            position_key: json.dumps(
                {
                    "position_key": position_key,
                    "account_id": account_id,
                    "instrument_token": 12345,
                    "tradingsymbol": "SBIN",
                    "exchange": "NSE",
                    "product": "MIS",
                    "quantity": 2,
                    "buy_quantity": 2,
                    "sell_quantity": 0,
                    "buy_value": 200.0,
                    "sell_value": 0.0,
                    "average_price": 100.0,
                    "realized_pnl": 0.0,
                    "last_price": 100.0,
                    "close_price": 100.0,
                    "last_reconciled_at": None,
                }
            )
        }
        redis_client.hashes[service._ltp_key(account_id)] = {position_key: "100.0"}
        redis_client.sets[service._token_accounts_key(12345)] = {account_id}
        redis_client.sets[service._token_keys_key(account_id, 12345)] = {position_key}
        publish_event = AsyncMock()

        with patch("backend.broker_api.orders.order_runtime.get_redis", return_value=redis_client), patch(
            "backend.broker_api.orders.order_runtime.publish_event",
            publish_event,
        ):
            await service.process_ticks([{"instrument_token": 12345, "last_price": 120.0}], corr_id="tick")

        self.assertEqual(redis_client.hashes[service._ltp_key(account_id)][position_key], "120.0")
        publish_event.assert_awaited_once()
        channel, payload = publish_event.await_args.args
        self.assertEqual(channel, service._channel(account_id))
        self.assertEqual(payload["reason"], "tick")
        self.assertEqual(payload["positions"][position_key]["pnl"], 40.0)

    async def test_sync_dirty_orders_projects_live_fills_after_trade_sync(self):
        runtime = CanonicalOrderEventRuntime()
        dirty_row = SimpleNamespace(account_id="kite:AB1234", order_id="OID-1")
        db = MagicMock()
        db.execute.side_effect = [
            FakeResult(rows=[dirty_row]), SimpleNamespace(one=lambda: SimpleNamespace(expected=1, applied=1)),
            FakeResult(), FakeResult(),
        ]
        positions_service = SimpleNamespace(
            sync_account_cache_from_db=AsyncMock(),
            publish_snapshot=AsyncMock(),
        )
        kite = SimpleNamespace(order_trades=MagicMock(return_value=[{"trade_id": "T1", "order_id": "OID-1"}]))

        with patch("backend.broker_api.orders.order_runtime._acquire_advisory_lock_session", AsyncMock(return_value=db)), patch(
            "backend.broker_api.orders.order_runtime._release_advisory_lock"
        ), patch("backend.broker_api.orders.order_runtime._close_locked_session"), patch.object(
            runtime, "_store_trade_fills", return_value=1
        ), patch.object(
            runtime, "_apply_pending_trade_fills", return_value=1
        ), patch("backend.broker_api.orders.order_runtime.asyncio.to_thread", _run_to_thread_inline), patch(
            "backend.broker_api.orders.order_runtime.LiveJournalProjector"
        ) as projector_cls:
            projector = MagicMock()
            projector.project.return_value = {"projected": 1, "imported": 0}
            projector_cls.return_value = projector

            synced = await runtime.sync_dirty_orders(kite, positions_service, batch_size=25, account_id="kite:AB1234")

        self.assertEqual(synced, 1)
        positions_service.sync_account_cache_from_db.assert_awaited_once_with("kite:AB1234")
        positions_service.publish_snapshot.assert_awaited_once_with("kite:AB1234", reason="trade_sync")
        projector.project.assert_called_once_with(batch_size=50)

    async def test_process_pending_events_projects_linked_basket_and_publishes_run_event(self):
        basket_store = MagicMock()
        basket_store.apply_order_event.return_value = [
            {
                "cursor": 11,
                "strategy_run_id": "run-1",
                "account_id": "kite:AB1234",
                "basket_execution_id": "basket-1",
                "event_type": "basket.status_changed",
                "payload": {"status": "completed"},
            }
        ]
        runtime = CanonicalOrderEventRuntime(basket_store=basket_store)
        row = SimpleNamespace(
            id=1,
            account_id="kite:AB1234",
            order_id="OID-1",
            status="COMPLETE",
            event_timestamp="2026-05-07T10:00:00+00:00",
            filled_quantity=1,
            quantity=1,
            exchange="NSE",
            tradingsymbol="INFY",
            instrument_token=408065,
            product="CNC",
            transaction_type="BUY",
            average_price=100.0,
        )
        db = MagicMock()
        db.begin_nested.return_value = nullcontext()

        with patch("backend.broker_api.orders.order_runtime.ensure_order_runtime_schema_compatibility", AsyncMock()), patch(
            "backend.broker_api.orders.order_runtime._acquire_advisory_lock_session",
            AsyncMock(return_value=db),
        ), patch("backend.broker_api.orders.order_runtime._release_advisory_lock"), patch(
            "backend.broker_api.orders.order_runtime._close_locked_session"
        ), patch.object(runtime, "_claim_pending_events", return_value=[row]), patch.object(
            runtime, "_upsert_projection_from_event"
        ), patch("backend.broker_api.orders.order_runtime.publish_event", AsyncMock()) as publish_event:
            processed = await runtime.process_pending_events(batch_size=10)

        self.assertEqual(processed, 1)
        basket_store.apply_order_event.assert_called_once()
        publish_event.assert_awaited_once_with("worker.execution.events:run-1", basket_store.apply_order_event.return_value[0])

    async def test_process_pending_events_basket_projection_failure_does_not_poison_order_projection(self):
        basket_store = MagicMock()
        basket_store.apply_order_event.side_effect = RuntimeError("boom")
        runtime = CanonicalOrderEventRuntime(basket_store=basket_store)
        row = SimpleNamespace(
            id=1,
            account_id="kite:AB1234",
            order_id="OID-1",
            status="COMPLETE",
            event_timestamp="2026-05-07T10:00:00+00:00",
            filled_quantity=1,
            quantity=1,
            exchange="NSE",
            tradingsymbol="INFY",
            instrument_token=408065,
            product="CNC",
            transaction_type="BUY",
            average_price=100.0,
        )
        db = MagicMock()
        db.begin_nested.return_value = nullcontext()

        with patch("backend.broker_api.orders.order_runtime.ensure_order_runtime_schema_compatibility", AsyncMock()), patch(
            "backend.broker_api.orders.order_runtime._acquire_advisory_lock_session",
            AsyncMock(return_value=db),
        ), patch("backend.broker_api.orders.order_runtime._release_advisory_lock"), patch(
            "backend.broker_api.orders.order_runtime._close_locked_session"
        ), patch.object(runtime, "_claim_pending_events", return_value=[row]), patch.object(
            runtime, "_upsert_projection_from_event"
        ), patch("backend.broker_api.orders.order_runtime.publish_event", AsyncMock()) as publish_event:
            processed = await runtime.process_pending_events(batch_size=10)

        self.assertEqual(processed, 1)
        basket_store.mark_projection_inconsistent_if_linked.assert_called_once()
        publish_event.assert_not_awaited()

    async def test_process_pending_events_emits_non_basket_order_updated_event(self):
        basket_store = MagicMock()
        basket_store.apply_order_event.return_value = [
            {
                "cursor": 5,
                "strategy_run_id": "run-2",
                "account_id": "kite:AB1234",
                "basket_execution_id": None,
                "event_kind": "execution",
                "event_source": "basket_runtime",
                "event_type": "order.updated",
                "related_resource_type": "broker_order",
                "related_resource_id": "OID-2",
                "payload": {"order_id": "OID-2", "status": "COMPLETE"},
            }
        ]
        runtime = CanonicalOrderEventRuntime(basket_store=basket_store)
        row = SimpleNamespace(
            id=2,
            account_id="kite:AB1234",
            order_id="OID-2",
            status="COMPLETE",
            event_timestamp="2026-05-07T10:00:00+00:00",
            filled_quantity=1,
            quantity=1,
            exchange="NSE",
            tradingsymbol="INFY",
            instrument_token=408065,
            product="CNC",
            transaction_type="BUY",
            average_price=100.0,
        )
        db = MagicMock()
        db.begin_nested.return_value = nullcontext()

        with patch("backend.broker_api.orders.order_runtime.ensure_order_runtime_schema_compatibility", AsyncMock()), patch(
            "backend.broker_api.orders.order_runtime._acquire_advisory_lock_session",
            AsyncMock(return_value=db),
        ), patch("backend.broker_api.orders.order_runtime._release_advisory_lock"), patch(
            "backend.broker_api.orders.order_runtime._close_locked_session"
        ), patch.object(runtime, "_claim_pending_events", return_value=[row]), patch.object(
            runtime, "_upsert_projection_from_event"
        ), patch("backend.broker_api.orders.order_runtime.publish_event", AsyncMock()) as publish_event:
            processed = await runtime.process_pending_events(batch_size=10)

        self.assertEqual(processed, 1)
        publish_event.assert_awaited_once_with("worker.execution.events:run-2", basket_store.apply_order_event.return_value[0])

    async def test_process_pending_events_observes_bracket_and_publishes_event(self):
        basket_store = MagicMock()
        basket_store.apply_order_event.return_value = []
        bracket_store = MagicMock()
        bracket_store.apply_order_event_observation.return_value = [
            {
                "cursor": 21,
                "strategy_run_id": "run-1",
                "account_id": "kite:AB1234",
                "basket_execution_id": None,
                "event_kind": "execution",
                "event_source": "bracket_runtime",
                "event_type": "bracket.state_changed",
                "related_resource_type": "bracket_intent",
                "related_resource_id": "brk-1",
                "payload": {"bracket_intent_id": "brk-1", "status": "arming_exits"},
            }
        ]
        runtime = CanonicalOrderEventRuntime(basket_store=basket_store, bracket_store=bracket_store)
        row = SimpleNamespace(
            id=3,
            account_id="kite:AB1234",
            order_id="OID-BRACKET-1",
            status="COMPLETE",
            event_timestamp="2026-05-07T10:00:00+00:00",
            filled_quantity=1,
            quantity=1,
            exchange="NSE",
            tradingsymbol="INFY",
            instrument_token=408065,
            product="MIS",
            transaction_type="BUY",
            average_price=100.0,
        )
        db = MagicMock()
        db.begin_nested.return_value = nullcontext()

        with patch("backend.broker_api.orders.order_runtime.ensure_order_runtime_schema_compatibility", AsyncMock()), patch(
            "backend.broker_api.orders.order_runtime._acquire_advisory_lock_session",
            AsyncMock(return_value=db),
        ), patch("backend.broker_api.orders.order_runtime._release_advisory_lock"), patch(
            "backend.broker_api.orders.order_runtime._close_locked_session"
        ), patch.object(runtime, "_claim_pending_events", return_value=[row]), patch.object(
            runtime, "_upsert_projection_from_event"
        ), patch("backend.broker_api.orders.order_runtime.publish_event", AsyncMock()) as publish_event:
            processed = await runtime.process_pending_events(batch_size=10)

        self.assertEqual(processed, 1)
        bracket_store.apply_order_event_observation.assert_called_once()
        publish_event.assert_awaited_once_with("worker.execution.events:run-1", bracket_store.apply_order_event_observation.return_value[0])

    async def test_process_pending_events_bracket_observation_failure_does_not_poison_projection(self):
        basket_store = MagicMock()
        basket_store.apply_order_event.return_value = []
        bracket_store = MagicMock()
        bracket_store.apply_order_event_observation.side_effect = RuntimeError("boom")
        runtime = CanonicalOrderEventRuntime(basket_store=basket_store, bracket_store=bracket_store)
        row = SimpleNamespace(
            id=4,
            account_id="kite:AB1234",
            order_id="OID-BRACKET-2",
            status="COMPLETE",
            event_timestamp="2026-05-07T10:00:00+00:00",
            filled_quantity=1,
            quantity=1,
            exchange="NSE",
            tradingsymbol="INFY",
            instrument_token=408065,
            product="MIS",
            transaction_type="BUY",
            average_price=100.0,
        )
        db = MagicMock()
        db.begin_nested.return_value = nullcontext()

        with patch("backend.broker_api.orders.order_runtime.ensure_order_runtime_schema_compatibility", AsyncMock()), patch(
            "backend.broker_api.orders.order_runtime._acquire_advisory_lock_session",
            AsyncMock(return_value=db),
        ), patch("backend.broker_api.orders.order_runtime._release_advisory_lock"), patch(
            "backend.broker_api.orders.order_runtime._close_locked_session"
        ), patch.object(runtime, "_claim_pending_events", return_value=[row]), patch.object(
            runtime, "_upsert_projection_from_event"
        ), patch("backend.broker_api.orders.order_runtime.publish_event", AsyncMock()) as publish_event:
            processed = await runtime.process_pending_events(batch_size=10)

        self.assertEqual(processed, 1)
        bracket_store.mark_projection_inconsistent_if_linked.assert_called_once()
        publish_event.assert_not_awaited()


class InstrumentsRepositoryTests(unittest.TestCase):
    def test_session_factory_is_closed_after_each_query(self):
        session = MagicMock()
        session.execute.return_value = FakeResult(scalar=15)
        repo = InstrumentsRepository(db=lambda: session)

        lot_size = repo.get_lot_size(12345)

        self.assertEqual(lot_size, 15)
        session.execute.assert_called_once()
        session.close.assert_called_once()

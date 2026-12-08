"""The daily instruments job must call the orchestrator with every required argument.

A missing ``reindex`` argument previously made the daily job raise ``TypeError``,
so the instrument catalog silently went stale.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
from unittest import mock

import psycopg2
import pytest
from fastapi import HTTPException

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

import backend.api.routers  # noqa: E402,F401 - resolves the broker_api import cycle
from backend.broker_api import broker_api  # noqa: E402


def test_daily_job_calls_the_orchestrator_with_every_required_argument():
    captured = {}
    signature = inspect.signature(broker_api.sync_and_reindex_orchestrator)

    async def fake_orchestrator(**kwargs):
        signature.bind(**kwargs)  # raises TypeError if a required argument is missing
        captured.update(kwargs)
        return {"refreshed": 1}

    with mock.patch.object(broker_api, "sync_and_reindex_orchestrator", side_effect=fake_orchestrator), \
         mock.patch.object(broker_api, "send_ntfy_notification", new=mock.AsyncMock()):
        asyncio.run(broker_api.update_all_instruments_daily())

    assert captured["refresh_from_broker"] is True
    assert captured["reindex"] is False


def test_slow_refresh_keeps_loop_responsive_and_excludes_requests_after_cancellation(monkeypatch):
    started = threading.Event()
    unblock = threading.Event()
    sessions_closed = threading.Event()
    loop_thread = threading.get_ident()
    threading_checks = []

    def log_phase(name):
        threading_checks.append((name, threading.get_ident() != loop_thread))

    class Kite:
        def instruments(self, exchange):
            log_phase("download")
            started.set()
            unblock.wait(0.5)
            return [{"exchange": exchange}]

    class Session:
        def __enter__(self):
            log_phase("session opened")
            return self

        def __exit__(self, *exc):
            log_phase("session closed")
            if any(name == "backfill" for name, _ in threading_checks):
                sessions_closed.set()

    def publish(records, failures):
        log_phase("publish")
        return mock.Mock(accepted_exchanges=list(records), generation_id="G1", status="published")

    def upsert(records, batch_size):
        log_phase("upsert")
        return len(records)

    def backfill(session, only_nulls):
        log_phase("backfill")
        return {"processed": 1, "updated": 1, "skipped": 0}

    monkeypatch.setattr(broker_api, "KITE_INSTRUMENT_IMPORT_EXCHANGES", ["NFO"])
    monkeypatch.setattr(broker_api, "CatalogRefreshPublisher", lambda: mock.Mock(publish=publish))
    monkeypatch.setattr(broker_api, "batch_upsert_instruments", upsert)
    monkeypatch.setattr(broker_api, "_parse_and_backfill_underlying", backfill)
    monkeypatch.setattr(broker_api, "SessionLocal", Session)
    monkeypatch.setattr(broker_api, "get_system_access_token", lambda session: "token")
    monkeypatch.setattr(broker_api, "build_kite_client", lambda *args, **kwargs: Kite())
    monkeypatch.setattr(broker_api.httpx, "Client", mock.MagicMock())
    monkeypatch.setattr(broker_api, "try_session_lock", lambda *args: mock.Mock())

    async def scenario():
        async def invoke():
            return await broker_api.sync_and_reindex_orchestrator(
                refresh_from_broker=True, backfill_only_nulls=True, reindex=False,
            )

        refresh = asyncio.create_task(invoke())
        try:
            deadline = time.monotonic() + 1
            while not started.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert started.is_set()
            job = broker_api._instrument_maintenance_task

            # The download is still blocked while the event loop handles a second request.
            assert not sessions_closed.is_set()
            with pytest.raises(HTTPException) as conflict:
                await invoke()
            assert conflict.value.status_code == 409
            refresh.cancel()
            with pytest.raises(asyncio.CancelledError):
                await refresh
            with pytest.raises(HTTPException) as conflict:
                await broker_api.import_all_instruments(Kite())
            assert conflict.value.status_code == 409
        finally:
            unblock.set()
        counts = await asyncio.wait_for(job, timeout=2)
        assert counts["refreshed"] == 1
        assert counts["legacy_import_errors"] == {}
        assert sessions_closed.is_set()
        assert [label for label, _ in threading_checks] == [
            "session opened", "session closed", "download", "publish", "upsert",
            "session opened", "backfill", "session closed",
        ]
        assert all(off_loop for _, off_loop in threading_checks)

    asyncio.run(scenario())


def test_legacy_upsert_accepts_sqlalchemy_connection_url(monkeypatch):
    def connect(dsn):
        assert dsn == "postgresql://host/test"
        return conn

    conn = mock.MagicMock()
    monkeypatch.setattr(broker_api, "DATABASE_URL", "postgresql+psycopg2://host/test")
    monkeypatch.setattr(psycopg2, "connect", connect)
    execute_values = mock.Mock()
    monkeypatch.setattr(broker_api, "execute_values", execute_values)
    row = {
        "instrument_token": 42, "exchange_token": 7, "tradingsymbol": "NIFTY26DECFUT",
        "exchange": "NFO", "expiry": "2026-12-29", "last_price": 0, "strike": 0,
        "tick_size": 0.05, "lot_size": 65, "instrument_type": "FUT",
    }

    assert broker_api.batch_upsert_instruments([row]) == 1
    assert execute_values.call_args.args[2][0][0] == 42
    conn.commit.assert_called_once()
    conn.close.assert_called_once()

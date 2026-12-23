"""Phase 2 UX platform routes: live settings, platform status, approvals inbox.

SQLite, no broker, no Redis, no PostgreSQL - the same bounded ASGI pattern the
hosted-strategy API suite uses (``httpx.ASGITransport`` + a minimal app built
from ``ALL_ROUTERS``, so the real route order is what is exercised).

Pinned properties:

- every route is app-session only, and the owner is server-derived;
- ``GET/PUT /api/platform/live-settings`` round-trips, writes the singleton row
  AND its audit row, reports which source answered, masks the account, and never
  lets a caller set the read-only ``live_enabled`` master switch;
- the live lane gate reads the DB row OVER the env allowlist (and still denies by
  default);
- ``GET /api/platform/status`` reports ``unknown``/``down`` where there is no
  evidence instead of guessing;
- ``GET /api/strategies/approvals/pending`` lists only ``awaiting_approval``
  requests belonging to the caller, and the literal path is registered before
  the hosted-strategy router so no ``/{strategy_id}`` pattern can shadow it.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.test_support import install_dependency_stubs  # noqa: E402

install_dependency_stubs()

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy import create_engine, delete, event, select, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.api.routers import ALL_ROUTERS, platform as platform_router_module  # noqa: E402
from backend.app.auth import AppUser  # noqa: E402
from backend.broker_api.session.kite_session import KiteSession  # noqa: E402,F401
from backend.platform import settings as platform_settings  # noqa: E402
from backend.platform import status as platform_status  # noqa: E402
from backend.platform.options_settings import AVAILABLE_OPTION_UNDERLYINGS  # noqa: E402
from backend.platform.models import (  # noqa: E402
    PlatformLiveSetting,
    PlatformLiveSettingAudit,
    PlatformOptionsSetting,
    PlatformOptionsSettingAudit,
)
from backend.strategies.attribution_models import StrategyPlan  # noqa: E402
from backend.strategies.models import (  # noqa: E402
    HostedExecutionRequest,
    HostedStrategy,
    StrategyJob,
)
from backend.workflows.repository import Base  # noqa: E402

BASE = "/api/platform"
PENDING = "/api/strategies/approvals/pending"
OWNER = "app:admin"

NOW = datetime(2026, 9, 26, 9, 30, tzinfo=timezone.utc)


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _attach_public(dbapi_connection, connection_record):
        _ = connection_record
        cursor = dbapi_connection.cursor()
        cursor.execute("ATTACH DATABASE ':memory:' AS public")
        # The reconciled broker book the account day-P&L reader sums. It lives on
        # the ``public.``-qualified Core schema, so it is created explicitly.
        cursor.execute(
            "CREATE TABLE public.account_positions ("
            " account_id TEXT, instrument_token INTEGER, product TEXT, exchange TEXT,"
            " tradingsymbol TEXT, net_quantity INTEGER DEFAULT 0, realized_pnl REAL DEFAULT 0,"
            " last_price REAL, average_price REAL, m2m REAL, last_reconciled_at TEXT)"
        )
        cursor.execute("CREATE TABLE public.setup_loss_breaches (account_id TEXT, resolved_at TEXT)")
        cursor.execute(
            "CREATE TABLE public.kite_write_claims (account_id TEXT, state TEXT,"
            " fills_accounted_quantity INTEGER, filled_quantity INTEGER)"
        )
        cursor.execute("CREATE TABLE public.reduction_operations (account_id TEXT, state TEXT, accounting_complete BOOLEAN)")
        dbapi_connection.commit()

    Base.metadata.create_all(engine)
    # The broker session store lives on a DIFFERENT declarative base
    # (``backend.app.database.Base``), so its table is created explicitly.
    KiteSession.__table__.create(engine, checkfirst=True)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture()
def app(session_factory, monkeypatch):
    from backend.app import auth as auth_module

    monkeypatch.setattr(
        auth_module,
        "get_optional_app_user",
        lambda _request: AppUser(username="admin", role="admin"),
    )
    application = FastAPI()
    for router, prefix in ALL_ROUTERS:
        application.include_router(router, prefix=prefix)
    application.dependency_overrides[platform_router_module._platform_db] = lambda: (
        session_factory
    )
    return application


@pytest_asyncio.fixture()
async def client(app):
    """One open ASGI client per test (a closed httpx client cannot be reopened)."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


@pytest.fixture(autouse=True)
def lane_env(monkeypatch):
    """A deployment whose env default opens MIS only, with live armed."""
    monkeypatch.setenv("HOSTED_LIVE_ENABLED", "true")
    monkeypatch.setenv("HOSTED_LIVE_LANES", "mis")
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:XJJ12345")


@pytest.fixture()
def gate_session(session_factory, monkeypatch):
    """Point the lane gate at the SQLite database (no real SessionLocal)."""
    monkeypatch.setattr(
        platform_settings, "_session_factory_override", lambda: session_factory
    )


def _session_row(session_factory):
    with session_factory() as session:
        return session.execute(
            select(PlatformLiveSetting).where(PlatformLiveSetting.settings_id == 1)
        ).scalar_one_or_none()


def _audit_rows(session_factory):
    with session_factory() as session:
        return list(
            session.execute(
                select(PlatformLiveSettingAudit).order_by(
                    PlatformLiveSettingAudit.audit_id
                )
            ).scalars()
        )


def _options_session_row(session_factory):
    with session_factory() as session:
        return session.execute(
            select(PlatformOptionsSetting).where(PlatformOptionsSetting.settings_id == 1)
        ).scalar_one_or_none()


def _options_audit_rows(session_factory):
    with session_factory() as session:
        return list(
            session.execute(
                select(PlatformOptionsSettingAudit).order_by(
                    PlatformOptionsSettingAudit.audit_id
                )
            ).scalars()
        )


# ---------------------------------------------------------------------------
# live settings
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_live_settings_default_to_env_and_never_expose_the_account(
    client, session_factory, gate_session
):
    response = await client.get(f"{BASE}/live-settings")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["live_enabled"] is True
    assert body["lanes_source"] == "env"
    assert body["lanes"] == {
        "cnc": False,
        "mis": True,
        "futures": False,
        "options": False,
    }
    assert body["updated_at"] is None
    assert body["updated_by"] is None
    # No broker session is recorded, so the single allowlisted scope is the
    # platform account - and it is masked, never returned verbatim.
    assert body["account"] == {"scope": "kite:XJJ***", "allowed": True}
    assert "XJJ12345" not in response.text
    assert _session_row(session_factory) is None


@pytest.mark.asyncio
async def test_put_persists_the_row_audits_it_and_overrides_the_env(
    client, session_factory, gate_session
):
    from backend.strategies.live_service import enabled_live_lanes, live_lane_enabled

    # Before: the env answer is what gates new exposure.
    assert enabled_live_lanes() == ["mis"]

    response = await client.put(
        f"{BASE}/live-settings",
        json={
            "lanes": {"cnc": True, "mis": False, "futures": False, "options": True},
            "reason": "owner opened cnc + options for the C2 rollout",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["lanes"] == {
        "cnc": True,
        "mis": False,
        "futures": False,
        "options": True,
    }
    assert body["lanes_source"] == "db"
    assert body["updated_by"] == OWNER
    assert body["updated_at"] is not None
    # The master switch is read-only and stays where the deployment put it.
    assert body["live_enabled"] is True

    # The lane gate now reads the DB row OVER the env allowlist: MIS is closed
    # even though HOSTED_LIVE_LANES names it.
    assert enabled_live_lanes() == ["cnc", "options"]
    assert live_lane_enabled("cnc") is True
    assert live_lane_enabled("mis") is False

    # A second write replaces the row and appends its own audit row.
    again = await client.put(
        f"{BASE}/live-settings",
        json={
            "lanes": {"cnc": False, "mis": False, "futures": False, "options": False}
        },
    )
    assert again.status_code == 200, again.text
    assert again.json()["lanes_source"] == "db"

    row = _session_row(session_factory)
    assert row is not None and row.updated_by == OWNER
    assert row.lanes == {"cnc": False, "mis": False, "futures": False, "options": False}

    audits = _audit_rows(session_factory)
    assert len(audits) == 2
    assert audits[0].actor_id == OWNER
    assert audits[0].reason == "owner opened cnc + options for the C2 rollout"
    assert audits[0].previous_lanes == {}
    assert audits[0].lanes == {
        "cnc": True,
        "mis": False,
        "futures": False,
        "options": True,
    }
    # The second write recorded the previous map, so the trail reads as a change.
    assert audits[1].actor_id == OWNER
    assert audits[1].previous_lanes == audits[0].lanes
    assert audits[1].lanes == row.lanes

    # Default deny survives every write: a closed row opens nothing.
    assert enabled_live_lanes() == []
    assert live_lane_enabled("cnc") is False


@pytest.mark.asyncio
async def test_the_account_daily_loss_cap_round_trips_and_is_audited(
    client, session_factory, gate_session
):
    lanes = {"cnc": False, "mis": True, "futures": False, "options": False}
    opened = await client.put(
        f"{BASE}/live-settings",
        json={
            "lanes": lanes,
            "account_daily_loss_mode": "automatic",
            "account_daily_loss_cap_inr": 5000.0,
            "reason": "owner set a 5k account-wide cap",
        },
    )
    assert opened.status_code == 200, opened.text
    assert opened.json()["account_daily_loss_cap_inr"] == 5000.0

    # GET reads the cap back, and the write is legible with its author.
    assert (await client.get(f"{BASE}/live-settings")).json()[
        "account_daily_loss_cap_inr"
    ] == 5000.0
    row = _session_row(session_factory)
    assert float(row.account_daily_loss_cap_inr) == 5000.0
    first = _audit_rows(session_factory)[0]
    assert first.previous_account_daily_loss_cap_inr is None
    assert float(first.account_daily_loss_cap_inr) == 5000.0

    # A lanes-only PUT must not silently clear a configured cap...
    preserved = await client.put(
        f"{BASE}/live-settings",
        json={"lanes": {"cnc": True, "mis": False, "futures": False, "options": False}},
    )
    assert preserved.json()["account_daily_loss_cap_inr"] == 5000.0
    second = _audit_rows(session_factory)[1]
    assert float(second.previous_account_daily_loss_cap_inr) == 5000.0
    assert float(second.account_daily_loss_cap_inr) == 5000.0

    assert first.previous_account_daily_loss_mode == "disabled"
    assert first.account_daily_loss_mode == second.account_daily_loss_mode == "automatic"

    # Stale clients must never disable enforcement by clearing the cap.
    legacy = await client.put(f"{BASE}/live-settings", json={"lanes": lanes, "account_daily_loss_cap_inr": None})
    assert legacy.status_code == 422
    cleared = await client.put(
        f"{BASE}/live-settings",
        json={
            "lanes": {"cnc": True, "mis": False, "futures": False, "options": False},
            "account_daily_loss_mode": "disabled",
            "account_daily_loss_cap_inr": None,
        },
    )
    assert cleared.json()["account_daily_loss_cap_inr"] is None
    third = _audit_rows(session_factory)[2]
    assert float(third.previous_account_daily_loss_cap_inr) == 5000.0
    assert third.account_daily_loss_cap_inr is None
    assert third.previous_account_daily_loss_mode == "automatic"
    assert third.account_daily_loss_mode == "disabled"
    stale = await client.put(f"{BASE}/live-settings", json={"lanes": lanes, "account_daily_loss_cap_inr": 5000})
    assert stale.status_code == 422
    assert (await client.get(f"{BASE}/live-settings")).json()["account_daily_loss_mode"] == "disabled"

    # A negative cap is refused before it can be stored.
    negative = await client.put(
        f"{BASE}/live-settings",
        json={"lanes": lanes, "account_daily_loss_cap_inr": -1.0},
    )
    assert negative.status_code == 422, negative.text
    assert len(_audit_rows(session_factory)) == 3


@pytest.mark.asyncio
async def test_a_lane_outside_the_contract_and_a_cross_origin_put_are_refused(
    client, session_factory, gate_session
):
    unknown_lane = await client.put(
        f"{BASE}/live-settings",
        json={"lanes": {"cnc": True, "equities_only": True}, "reason": "typo"},
    )
    cross_origin = await client.put(
        f"{BASE}/live-settings",
        json={"lanes": {"cnc": True, "mis": False, "futures": False, "options": False}},
        headers={"Origin": "https://evil.example"},
    )
    # The master switch is read-only: a body cannot carry it at all.
    switches_the_master = await client.put(
        f"{BASE}/live-settings",
        json={
            "lanes": {"cnc": True, "mis": False, "futures": False, "options": False},
            "live_enabled": False,
        },
    )

    assert unknown_lane.status_code == 422, unknown_lane.text
    assert cross_origin.status_code == 403, cross_origin.text
    assert switches_the_master.status_code == 422, switches_the_master.text
    # Neither refusal wrote anything.
    assert _session_row(session_factory) is None
    assert _audit_rows(session_factory) == []


# ---------------------------------------------------------------------------
# option-chain settings
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_options_settings_get_returns_defaults(client, session_factory, monkeypatch):
    monkeypatch.delenv("OPTIONS_AUTOSTART_UNDERLYINGS", raising=False)
    response = await client.get(f"{BASE}/options-settings")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "always_on": ["NIFTY"],
        "available_underlyings": list(AVAILABLE_OPTION_UNDERLYINGS),
        "cadence_sec": 5,
        "tick_driven": True,
        "min_interval_sec": 1.0,
        "idle_stop_minutes": 15,
        "source": "default",
        "updated_at": None,
        "updated_by": None,
        "sessions": [],
    }
    assert _options_session_row(session_factory) is None


@pytest.mark.asyncio
async def test_options_settings_reports_session_reasons(client, app, monkeypatch):
    monkeypatch.delenv("OPTIONS_AUTOSTART_UNDERLYINGS", raising=False)

    class _Manager:
        @staticmethod
        def get_session_status():
            return [
                {
                    "underlying": "NIFTY",
                    "running": True,
                    "always_on": True,
                    "last_used_age_s": 3.0,
                    "updated_age_s": 1.0,
                    "desired_tokens": 250,
                    "cadence_sec": 5,
                    "reasons": ["always_on", "position"],
                }
            ]

    app.state.options_session_manager = _Manager()

    response = await client.get(f"{BASE}/options-settings")

    assert response.status_code == 200, response.text
    assert response.json()["sessions"][0]["reasons"] == ["always_on", "position"]


@pytest.mark.asyncio
async def test_options_settings_put_round_trips_and_appends_audit(
    client, session_factory, monkeypatch
):
    monkeypatch.delenv("OPTIONS_AUTOSTART_UNDERLYINGS", raising=False)
    payload = {
        "always_on": ["NIFTY", "SENSEX"],
        "cadence_sec": 4,
        "tick_driven": False,
        "min_interval_sec": 0.5,
        "idle_stop_minutes": 20,
        "reason": "owner tuned chain load",
    }
    response = await client.put(f"{BASE}/options-settings", json=payload)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["always_on"] == ["NIFTY", "SENSEX"]
    assert body["cadence_sec"] == 4
    assert body["tick_driven"] is False
    assert body["min_interval_sec"] == 0.5
    assert body["idle_stop_minutes"] == 20
    assert body["source"] == "db"
    assert body["updated_by"] == OWNER
    assert body["updated_at"] is not None
    assert (await client.get(f"{BASE}/options-settings")).json() == body

    row = _options_session_row(session_factory)
    assert row.always_on == ["NIFTY", "SENSEX"]
    audits = _options_audit_rows(session_factory)
    assert len(audits) == 1
    assert audits[0].actor_id == OWNER
    assert audits[0].reason == "owner tuned chain load"
    assert audits[0].previous_always_on == ["NIFTY"]
    assert audits[0].always_on == ["NIFTY", "SENSEX"]
    assert audits[0].previous_cadence_sec == 5
    assert audits[0].cadence_sec == 4


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "patch",
    [
        {"always_on": ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY"]},
        {"always_on": ["NIFTY", "UNKNOWN"]},
        {"cadence_sec": 0},
        {"min_interval_sec": 0.1},
        {"cadence_sec": 1, "min_interval_sec": 2.0},
        {"idle_stop_minutes": 391},
    ],
)
async def test_options_settings_validation_returns_422(client, session_factory, patch):
    payload = {
        "always_on": ["NIFTY"],
        "cadence_sec": 5,
        "tick_driven": True,
        "min_interval_sec": 1.0,
        "idle_stop_minutes": 15,
    }
    payload.update(patch)
    response = await client.put(f"{BASE}/options-settings", json=payload)
    assert response.status_code == 422, response.text
    assert _options_session_row(session_factory) is None
    assert _options_audit_rows(session_factory) == []


@pytest.mark.asyncio
async def test_options_settings_put_enforces_same_origin(client, session_factory):
    response = await client.put(
        f"{BASE}/options-settings",
        json={
            "always_on": ["NIFTY"],
            "cadence_sec": 5,
            "tick_driven": True,
            "min_interval_sec": 1.0,
            "idle_stop_minutes": 15,
        },
        headers={"Origin": "https://evil.example"},
    )
    assert response.status_code == 403, response.text
    assert _options_session_row(session_factory) is None


@pytest.mark.asyncio
async def test_the_platform_routes_require_an_app_session(session_factory, monkeypatch):
    from backend.app import auth as auth_module

    monkeypatch.setattr(auth_module, "get_optional_app_user", lambda _request: None)
    application = FastAPI()
    application.include_router(platform_router_module.router, prefix="/api")
    application.dependency_overrides[platform_router_module._platform_db] = lambda: (
        session_factory
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    ) as anonymous:
        assert (await anonymous.get(f"{BASE}/live-settings")).status_code == 401
        assert (await anonymous.get(f"{BASE}/options-settings")).status_code == 401
        assert (await anonymous.get(f"{BASE}/status")).status_code == 401
        assert (await anonymous.get(f"{BASE}/watchdog")).status_code == 401
        assert (await anonymous.get(f"{BASE}/telemetry")).status_code == 401
        assert (await anonymous.get(PENDING)).status_code == 401
        assert (
            await anonymous.put(
                f"{BASE}/live-settings", json={"lanes": {}, "reason": "x"}
            )
        ).status_code == 401
        assert (
            await anonymous.put(
                f"{BASE}/options-settings",
                json={
                    "always_on": ["NIFTY"],
                    "cadence_sec": 5,
                    "tick_driven": True,
                    "min_interval_sec": 1.0,
                    "idle_stop_minutes": 15,
                },
            )
        ).status_code == 401


# ---------------------------------------------------------------------------
# platform status
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_watchdog_uses_imported_hours_and_scoped_exposure(client, session_factory, monkeypatch):
    from datetime import time

    from backend.app import monitor
    from backend.strategies import market_session

    def window(exchange, day):
        if exchange == "BFO":
            raise RuntimeError("unavailable")
        return (time(14), time(16)) if exchange == "MCX" else None

    monkeypatch.setattr(market_session, "verified_session_window", window)
    monkeypatch.setattr(platform_status, "platform_account_scope", lambda _: "kite:A")
    monkeypatch.setattr(platform_status, "redis_market_status", AsyncMock(return_value={"last_tick_at": NOW}))
    monkeypatch.setattr(monitor, "get_components", lambda: {"worker_protection": {
        "status": "healthy", "last_heartbeat": NOW, "detail": "private",
        "meta": {"interval_seconds": 5, "errors": 0, "evaluated": 1},
    }})
    with session_factory() as db:
        db.execute(text("INSERT INTO public.account_positions(account_id,net_quantity) VALUES ('kite:B',1)"))
        db.execute(text("INSERT INTO public.setup_loss_breaches(account_id) VALUES ('kite:B')"))
        db.commit()
    view = await platform_status.watchdog_view(session_factory, now=NOW)
    assert view["sessions"] == dict(NSE="closed", BSE="closed", NFO="closed", BFO="unverified", MCX="open")
    assert view["exposure"] == "none_recorded"
    assert view["work_pending"] is False
    assert view["protection"]["state"] == "ok"
    assert view["last_market_input_at"] == NOW
    with session_factory() as db:
        db.execute(text("INSERT INTO public.setup_loss_breaches(account_id) VALUES ('kite:A')"))
        db.commit()
    response = await client.get(f"{BASE}/watchdog")
    assert response.json()["exposure"] == "outstanding"
    assert response.json()["work_pending"] is True
    with session_factory() as db:
        db.execute(text("UPDATE public.setup_loss_breaches SET resolved_at='verified' WHERE account_id='kite:A'"))
        db.execute(text("INSERT INTO public.account_positions(account_id,net_quantity) VALUES ('kite:A',-1)"))
        db.commit()
    response = await client.get(f"{BASE}/watchdog")
    assert response.status_code == 200
    assert response.json()["exposure"] == "outstanding"
    assert response.json()["work_pending"] is False
    assert "private" not in response.text and "kite:A" not in response.text


@pytest.mark.asyncio
async def test_watchdog_only_samples_held_open_exchanges(monkeypatch):
    import json

    from backend.broker_api.core import redis_events

    redis = AsyncMock()
    monkeypatch.setattr(redis_events, "get_redis", lambda: redis)
    sessions = {"NSE": "closed", "MCX": "open"}
    held = [("NSE", 1), ("MCX", 2), ("MCX", 3)]
    assert await platform_status._held_feeds(sessions, held[:1], NOW) == {"MCX": "no_held_sample"}
    redis.mget.assert_not_called()

    def tick(token, age):
        stamp = (NOW - timedelta(seconds=age)).isoformat()
        return json.dumps({"instrument_token": token, "received_at": stamp})

    redis.mget.return_value = [tick(2, 20), tick(3, 1)]
    assert await platform_status._held_feeds(sessions, held, NOW) == {"MCX": "stale"}
    redis.mget.assert_awaited_once_with(["market:tick:2", "market:tick:3"])
    redis.mget.return_value = [tick(1, 1), tick(3, 1)]
    assert await platform_status._held_feeds(sessions, held, NOW) == {"MCX": "missing"}
    redis.mget.return_value = [tick(2, 1), tick(3, 1)]
    assert await platform_status._held_feeds(sessions, held, NOW) == {"MCX": "ok"}


@pytest.mark.asyncio
async def test_watchdog_held_quotes_require_fresh_exchange_and_receive_times(monkeypatch):
    import json

    from backend.broker_api.core import redis_events

    redis = AsyncMock()
    monkeypatch.setattr(redis_events, "get_redis", lambda: redis)
    for receipt_age, exchange, expected in (
        (1, NOW - timedelta(seconds=10), "ok"),
        (1, NOW - timedelta(seconds=11), "stale"),
        (11, NOW, "stale"),
        (1, NOW + timedelta(seconds=1), "stale"),
        (1, "invalid", "missing"),
    ):
        redis.mget.return_value = [json.dumps({
            "instrument_token": 2, "received_at": (NOW - timedelta(seconds=receipt_age)).isoformat(),
            "exchange_timestamp": exchange.isoformat() if isinstance(exchange, datetime) else exchange,
        })]
        result = await platform_status._held_feeds({"MCX": "open"}, [("MCX", 2)], NOW)
        assert result == {"MCX": expected}


@pytest.mark.asyncio
async def test_watchdog_restart_clears_previous_sweep_before_first_evaluation(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import Mock

    from backend.api.services import protection_runtime, protection_scheduler
    from backend.app import background, monitor

    monkeypatch.setattr(monitor, "_COMPONENTS", {})
    monkeypatch.setattr(monitor, "_utcnow", lambda: NOW.isoformat())
    monitor.set_component_status("worker_protection", "healthy", meta={
        "interval_seconds": 5, "evaluated": 1, "errors": 0,
    })
    observed = []

    async def first_sweep():
        observed.append(platform_status.protection_health(monitor.get_components()["worker_protection"], NOW))
        raise asyncio.CancelledError

    runtime = SimpleNamespace(evaluate_once=first_sweep)
    monkeypatch.setattr(protection_runtime, "WorkerProtectionRuntime", Mock(return_value=runtime))
    scheduler = Mock(drain=AsyncMock())
    monkeypatch.setattr(protection_scheduler, "ProtectionScheduler", Mock(return_value=scheduler))
    monkeypatch.setattr(background, "ensure_attribution_state", lambda _: None)
    app = SimpleNamespace(state=SimpleNamespace(algo_worker_repository=object()))
    await asyncio.wait_for(background._worker_protection_loop(app), timeout=1)
    scheduler.drain.assert_awaited_once_with()
    assert observed[0]["state"] == "unknown"
    assert observed[0]["evaluated"] is None and observed[0]["errors"] is None


def test_watchdog_requires_completed_recent_error_free_sweep():
    health = platform_status.protection_health
    record = {"status": "healthy", "last_heartbeat": NOW}
    assert health(record, NOW)["state"] == "unknown"
    record["meta"] = {"interval_seconds": 5, "errors": 1, "evaluated": 1}
    assert health(record, NOW)["state"] == "degraded"
    record["meta"]["errors"] = 0
    assert health(record, NOW + timedelta(seconds=16))["state"] == "stale"
    assert health(record, NOW)["state"] == "ok"


@pytest.mark.asyncio
async def test_telemetry_scopes_are_server_derived(client, session_factory, monkeypatch):
    from backend.platform import telemetry

    def view(factory, *, owner_id, account_id, now):
        assert factory is session_factory
        assert owner_id == OWNER and account_id == "kite:A"
        return {"observed_at": now.isoformat()}

    monkeypatch.setattr(telemetry, "telemetry_view", view)
    monkeypatch.setattr(platform_router_module, "platform_account_scope", lambda _: "kite:A")
    response = await client.get(f"{BASE}/telemetry?owner_id=other&account_id=kite:B")
    assert response.status_code == 200
    monkeypatch.setattr(platform_router_module, "platform_account_scope", lambda _: "")
    assert (await client.get(f"{BASE}/telemetry")).status_code == 503


@pytest.mark.asyncio
async def test_trading_readiness_exposes_cached_evidence_to_owner_only(client, monkeypatch):
    from backend.app import auth as auth_module
    from backend.platform import trading_readiness

    readers = trading_readiness.Readers(
        redis_ping=AsyncMock(return_value=True),
        ingest_states=AsyncMock(return_value=[{
            "account_id": "kite:A", "status": "idle", "last_complete_ingest_at": NOW,
        }]),
        nse_session=AsyncMock(return_value={"open": False, "reason": "after_close"}),
        unknown_outcomes=AsyncMock(return_value={}),
        backup_last_success=AsyncMock(return_value=None),
        components=AsyncMock(return_value={}),
        oldest_unresolved=AsyncMock(return_value=None),
    )
    evaluate = trading_readiness.evaluate
    monkeypatch.setattr(trading_readiness, "evaluate", lambda: evaluate(now=NOW, readers=readers))
    monkeypatch.setattr(trading_readiness, "_broker_probe", None)
    monkeypatch.setattr(trading_readiness, "_cache", None)
    monkeypatch.setattr(trading_readiness, "_last_entry_open", None)
    response = await client.get(f"{BASE}/readiness")

    assert response.status_code == 200
    body = response.json()
    assert datetime.fromisoformat(body["checked_at"]) == NOW
    assert body["entry_open"] is False
    assert body["failing"] == ["broker"]
    assert body["checks"]["broker"] == {
        "status": "down", "age_s": None,
        "detail": "Broker profile probe has not run", "gates_entries": True,
    }
    assert body["checks"]["ticks"]["status"] == "skipped"
    assert body["checks"]["backups"]["status"] == "degraded"

    monkeypatch.setattr(auth_module, "get_optional_app_user", lambda _request: None)
    assert (await client.get(f"{BASE}/readiness")).status_code == 401


@pytest.mark.asyncio
async def test_status_says_unknown_rather_than_guessing(
    client, monkeypatch, gate_session
):
    """No broker record, no published runtime status, no leased job: say so."""
    monkeypatch.delenv("HOSTED_LIVE_LANES", raising=False)

    async def _no_runtime_status():
        return None

    monkeypatch.setattr(platform_status, "redis_market_status", _no_runtime_status)

    # The broker session store and the job table are unreadable, so neither
    # component can be observed at all.
    def _unreadable(session_factory=None):
        raise RuntimeError("no store here")

    monkeypatch.setattr(platform_status, "platform_session_factory", _unreadable)

    response = await client.get(f"{BASE}/status")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "paper"
    assert body["broker"] == {
        "state": "unknown",
        "detail": "broker session store unavailable",
    }
    assert body["market_data"] == {
        "state": "down",
        "last_tick_age_s": None,
        "exchange_lag_s": None,
        "lag_p95_s": None,
        "lag_state": "unknown",
    }
    assert body["strategy_runner"] == {"state": "unknown", "last_seen_age_s": None}
    assert body["live"] == {"enabled": True, "lanes_open": []}
    # The settings store is readable and has no cap.
    assert body["risk"] == {
        "day_pnl_inr": None, "cap_inr": None, "cap_reached": False,
        "mode": "disabled", "state": "disabled", "effect": "none", "pnl_fresh": False,
    }
    assert body["runtime"] == {"loop_lag_ms": {"p50": 0.0, "p99": 0.0}}


@pytest.mark.asyncio
async def test_status_exposes_app_loop_lag(client, monkeypatch, gate_session):
    from backend.app.monitor import set_component_status

    async def _no_runtime_status():
        return None

    monkeypatch.setattr(platform_status, "redis_market_status", _no_runtime_status)
    set_component_status(
        "app",
        "healthy",
        meta={"loop_lag_ms": {"p50": 12.5, "p99": 275.0}},
    )

    response = await client.get(f"{BASE}/status")

    assert response.status_code == 200, response.text
    assert response.json()["runtime"]["loop_lag_ms"] == {
        "p50": 12.5,
        "p99": 275.0,
    }


def _leased_job(session, *, lease_until, updated_at) -> None:
    session.add(
        StrategyJob(
            id="job-1",
            strategy_id="strat-1",
            version_id="ver-1",
            owner_id=OWNER,
            account_scope="kite:XJJ12345",
            job_kind="continuous",
            execution_mode="live",
            status="running",
            max_duration_s=21600,
            progress_deadline_s=600,
            lease_owner="supervisor-1",
            lease_epoch=1,
            lease_until=lease_until,
            updated_at=updated_at,
        )
    )


@pytest.mark.asyncio
async def test_status_reports_the_evidence_it_actually_has(
    client, session_factory, monkeypatch, gate_session
):
    from backend.broker_api.session.kite_session import KiteSession

    moment = datetime.now(timezone.utc)
    with session_factory() as session:
        session.add(
            KiteSession(
                session_id="system",
                access_token="system-token",
                broker_user_id="XJJ12345",
                created_at=moment,
            )
        )
        _leased_job(
            session,
            lease_until=moment + timedelta(seconds=120),
            updated_at=moment - timedelta(seconds=12),
        )
        session.commit()

    async def _runtime_status():
        return {
            "status": "healthy",
            "last_tick_at": (moment - timedelta(seconds=1.2)).isoformat(),
        }

    monkeypatch.setattr(platform_status, "redis_market_status", _runtime_status)

    response = await client.get(f"{BASE}/status")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "live"
    assert body["broker"]["state"] == "connected"
    assert "XJJ12345" not in response.text
    assert body["market_data"]["state"] == "ok"
    assert 1.0 <= body["market_data"]["last_tick_age_s"] <= 5.0
    assert body["strategy_runner"]["state"] == "ok"
    assert 10 <= body["strategy_runner"]["last_seen_age_s"] <= 20
    assert body["live"] == {"enabled": True, "lanes_open": ["mis"]}
    assert body["risk"] == {
        "day_pnl_inr": None, "cap_inr": None, "cap_reached": False,
        "mode": "disabled", "state": "disabled", "effect": "none", "pnl_fresh": False,
    }

    # With the session gone the broker is EXPIRED (a fresh login is required),
    # which is a different answer from "unknown".
    with session_factory() as session:
        session.execute(delete(KiteSession))
        session.commit()
    expired = (await client.get(f"{BASE}/status")).json()
    assert expired["broker"]["state"] == "expired"
    assert expired["broker"]["detail"] is not None


@pytest.mark.asyncio
async def test_status_reports_the_account_day_pnl_and_the_cap_it_is_tested_against(
    client, session_factory, gate_session, monkeypatch
):
    # Day P&L is evidence only when reconciled inside the current IST session,
    # so pin the clock to a trading-day morning and reconcile just before it.
    from backend.strategies import daily_loss

    trading_now = datetime(2026, 9, 28, 5, 0, tzinfo=timezone.utc)  # 10:30 IST Monday
    monkeypatch.setattr(daily_loss, "_utcnow", lambda: trading_now)
    platform_settings.update_live_settings(
        {"cnc": False, "mis": True, "futures": False, "options": False},
        actor_id=OWNER,
        account_daily_loss_cap_inr=5000.0,
        session_factory=session_factory,
    )
    with session_factory() as session:
        session.execute(
            text(
                "INSERT INTO public.account_positions "
                "(account_id, instrument_token, product, exchange, tradingsymbol, "
                " net_quantity, realized_pnl, last_price, average_price, m2m, last_reconciled_at) "
                "VALUES ('kite:XJJ12345', 100, 'CNC', 'NSE', 'RELIANCE', 0, -4500.0, 0, 0, -4500.0, :at)"
            ),
            {"at": (trading_now - timedelta(seconds=10)).isoformat()},
        )
        session.commit()

    body = (await client.get(f"{BASE}/status")).json()
    assert body["risk"] == {
        "mode": "automatic", "state": "ok", "effect": "none", "pnl_fresh": True,
        "day_pnl_inr": -4500.0,
        "cap_inr": 5000.0,
        "cap_reached": False,
    }

    # The day's loss reaching the cap flips it, without any flatten.
    with session_factory() as session:
        session.execute(
            text("UPDATE public.account_positions SET realized_pnl = -5000.0, m2m = -5000.0")
        )
        session.commit()
    reached = (await client.get(f"{BASE}/status")).json()
    assert reached["risk"]["cap_reached"] is True
    assert reached["risk"]["day_pnl_inr"] == -5000.0


@pytest.mark.asyncio
async def test_status_reports_stale_and_unhealthy_components(
    client, session_factory, monkeypatch, gate_session
):
    moment = datetime.now(timezone.utc)
    with session_factory() as session:
        # The lease lapsed: the supervisor stopped renewing it.
        _leased_job(
            session,
            lease_until=moment - timedelta(seconds=30),
            updated_at=moment - timedelta(seconds=300),
        )
        session.commit()

    async def _runtime_status():
        return {"status": "degraded", "last_tick_at": moment.isoformat()}

    monkeypatch.setattr(platform_status, "redis_market_status", _runtime_status)

    response = await client.get(f"{BASE}/status")

    assert response.status_code == 200, response.text
    body = response.json()
    # The runtime's own word is not translated into an "ok" of ours.
    assert body["market_data"]["state"] == "down"
    assert body["strategy_runner"] == {"state": "stale", "last_seen_age_s": 300}


@pytest.mark.asyncio
async def test_status_survives_an_unreachable_runtime(
    client, monkeypatch, gate_session
):
    async def _explodes():
        raise ConnectionError("redis is down")

    monkeypatch.setattr(platform_status, "redis_market_status", _explodes)

    response = await client.get(f"{BASE}/status")

    assert response.status_code == 200, response.text
    assert response.json()["market_data"] == {
        "state": "down",
        "last_tick_age_s": None,
        "exchange_lag_s": None,
        "lag_p95_s": None,
        "lag_state": "unknown",
    }


# ---------------------------------------------------------------------------
# approvals inbox
# ---------------------------------------------------------------------------


def _strategy(session, *, strategy_id: str, owner: str, name: str) -> None:
    session.add(
        HostedStrategy(
            id=strategy_id,
            owner_id=owner,
            name=name,
            template_id=f"hosted:{strategy_id}",
            default_execution_mode="live",
            default_job_kind="finite",
            default_account_scope="kite:XJJ12345",
            max_duration_s=21600,
            progress_deadline_s=600,
            stale_exit_policy="exit_on_worker_stale",
        )
    )


def _plan(session, *, plan_id: str, strategy_id: str) -> None:
    session.add(
        StrategyPlan(
            plan_id=plan_id,
            proposal_id=f"proposal-{plan_id}",
            strategy_id=strategy_id,
            account_id="kite:XJJ12345",
            evaluation_id=f"eval-{plan_id}",
            evaluation_kind="run_now",
            strategy_run_id="run-1",
            target_kind="single_instrument",
            payload={},
            payload_sha256="payload-sha",
            proposal_status="validated",
            plan_kind="single_instrument",
            plan_hash=f"hash-{plan_id}",
            logical_plan={"legs": [{"instrument_id": "NSE:INFY"}]},
            resolved_plan={"legs": [{"instrument_id": "NSE:INFY"}]},
            pinned_catalog_generation="00000000-0000-0000-0000-000000000001",
        )
    )


def _request(
    session,
    *,
    request_id: str,
    owner: str,
    strategy_id: str,
    plan_id: str,
    created_at: datetime,
    status: str = "awaiting_approval",
) -> None:
    session.add(
        HostedExecutionRequest(
            request_id=request_id,
            owner_id=owner,
            strategy_id=strategy_id,
            canonical_strategy_id=f"canonical-{strategy_id}",
            account_id="kite:XJJ12345",
            execution_environment="live",
            strategy_run_id=f"run-{request_id}",
            version_id="ver-1",
            source_sha256="source-hash",
            policy_hash="policy-hash",
            plan_id=plan_id,
            plan_hash=f"hash-{plan_id}",
            authorization_mode="approval_based",
            status=status,
            idempotency_key=f"key-{request_id}",
            request_hash=f"request-hash-{request_id}",
            created_at=created_at,
        )
    )


@pytest.mark.asyncio
async def test_pending_approvals_are_owner_scoped_and_only_awaiting(
    client, session_factory
):
    with session_factory() as session:
        _strategy(session, strategy_id="strat-1", owner=OWNER, name="Intraday CNC")
        _strategy(session, strategy_id="strat-2", owner="app:other", name="Other owner")
        _plan(session, plan_id="plan-old", strategy_id="strat-1")
        _plan(session, plan_id="plan-new", strategy_id="strat-1")
        _plan(session, plan_id="plan-decided", strategy_id="strat-1")
        _plan(session, plan_id="plan-foreign", strategy_id="strat-2")
        _request(
            session,
            request_id="req-old",
            owner=OWNER,
            strategy_id="strat-1",
            plan_id="plan-old",
            created_at=NOW - timedelta(minutes=10),
        )
        _request(
            session,
            request_id="req-new",
            owner=OWNER,
            strategy_id="strat-1",
            plan_id="plan-new",
            created_at=NOW,
        )
        # Already decided: not pending, whatever its outcome.
        _request(
            session,
            request_id="req-decided",
            owner=OWNER,
            strategy_id="strat-1",
            plan_id="plan-decided",
            status="queued",
            created_at=NOW - timedelta(minutes=5),
        )
        # Another owner's pending request is not this owner's inbox.
        _request(
            session,
            request_id="req-foreign",
            owner="app:other",
            strategy_id="strat-2",
            plan_id="plan-foreign",
            created_at=NOW - timedelta(minutes=1),
        )
        session.commit()

    response = await client.get(PENDING)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == 2
    assert [item["request_id"] for item in body["items"]] == ["req-new", "req-old"]
    newest = body["items"][0]
    assert newest["strategy_id"] == "strat-1"
    assert newest["strategy_name"] == "Intraday CNC"
    assert newest["plan_id"] == "plan-new"
    assert newest["environment"] == "live"
    assert newest["summary"] == "single_instrument (1 leg)"
    assert newest["created_at"] is not None
    # No reservation exists yet, so the expiry is unknown rather than invented.
    assert newest["expires_at"] is None


def test_the_pending_route_is_registered_before_the_strategy_id_pattern():
    """The literal path must win over ``/strategies/{strategy_id}`` routes."""
    from backend.api.routers import strategies as strategies_module

    routers = [router for router, _prefix in ALL_ROUTERS]
    assert routers.index(platform_router_module.router) < routers.index(
        strategies_module.router
    )
    # The router is mounted under ``/api``, so its own declared path is relative.
    relative = PENDING.removeprefix("/api")
    pending = [
        route.path
        for route in platform_router_module.router.routes
        if getattr(route, "path", "") == relative
    ]
    assert pending == [relative]


@pytest.mark.asyncio
async def test_write_claim_resolution_requires_owner_and_same_origin(client, monkeypatch):
    from backend.app import auth as auth_module
    from backend.broker_api.orders import admission

    monkeypatch.setattr(admission, "list_open_claims", lambda db: [{"claim_id": "kwc_test", "state": "unknown"}])
    response = await client.get(BASE + "/write-claims")
    assert response.json() == {"claims": [{"claim_id": "kwc_test", "state": "unknown"}]}

    route = BASE + "/write-claims/kwc_test/resolve"
    payload = {"outcome": "never_created", "reason": "verified", "evidence": "Kite history"}
    response = await client.post(route, json=payload, headers={"Origin": "https://different.example"})
    assert response.status_code == 403
    monkeypatch.setattr(auth_module, "get_optional_app_user", lambda _: None)
    response = await client.post(route, json=payload)
    assert response.status_code in (401, 403)


@pytest.mark.asyncio
async def test_account_close_owner_preview_confirm_and_status(app, client, monkeypatch):
    from types import SimpleNamespace

    service = SimpleNamespace(
        preview=AsyncMock(return_value={"confirm_token": "test"}),
        submit=AsyncMock(return_value={"operation_id": "ac_test", "state": "working"}),
        active=AsyncMock(return_value={"operation_id": "ac_test", "state": "working"}),
        status=AsyncMock(return_value={"operation_id": "ac_test", "state": "working"}),
    )
    app.state.account_close_service = service
    path = f"{BASE}/account-close"
    assert (await client.get(f"{path}/preview")).json() == {"confirm_token": "test"}
    service.preview.assert_awaited_once_with(OWNER)
    body = {"confirm_token": "test", "reason": "reviewed"}
    assert (await client.post(path, json=body, headers={"Origin": "https://invalid.test"})).status_code == 403
    service.submit.assert_not_awaited()
    monkeypatch.setattr("backend.api.services.csrf.get_allowed_cors_origins", lambda: [str(client.base_url)])
    result = await client.post(path, json=body, headers={"Origin": str(client.base_url)})
    assert result.status_code == 202
    service.submit.assert_awaited_once_with(OWNER, "test", "reviewed")
    assert (await client.get(f"{path}/ac_test")).json() == result.json()
    service.status.assert_awaited_once_with("ac_test")
    assert (await client.get(f"{path}/active")).json() == result.json()
    service.active.assert_awaited_once()
    monkeypatch.setattr("backend.app.auth.get_optional_app_user", lambda _: None)
    assert (await client.get(f"{path}/preview")).status_code in (401, 403)
    assert (await client.get(f"{path}/ac_test")).status_code in (401, 403)
    assert (await client.post(path, json=body)).status_code in (401, 403)


@pytest.mark.asyncio
async def test_account_mode_legacy_updates_and_alert_only_increases(client, session_factory, gate_session, monkeypatch):
    from backend.strategies import daily_loss

    url = f"{BASE}/live-settings"
    lanes = {"cnc": False, "mis": True, "futures": False, "options": False}
    legacy = {"lanes": lanes, "account_daily_loss_cap_inr": 500}
    assert (await client.put(url, json=legacy)).status_code == 422
    for invalid in (None, True, 0.001):
        payload = {**legacy, "account_daily_loss_mode": "automatic", "account_daily_loss_cap_inr": invalid}
        assert (await client.put(url, json=payload)).status_code == 422
    auto = await client.put(url, json={**legacy, "account_daily_loss_mode": "automatic"})
    assert auto.status_code == 200
    edited = await client.put(url, json={**legacy, "account_daily_loss_cap_inr": 200})
    assert edited.json()["account_daily_loss_mode"] == "automatic"
    assert edited.json()["account_daily_loss_cap_inr"] == 200
    monkeypatch.setattr(daily_loss, "strategy_daily_realized_loss_inr", lambda **kw: 0)

    def evidence():
        return daily_loss.admission_daily_loss_evidence(
            plan={"account_id": "kite:XJJ12345"}, environment="live", session_factory=session_factory
        )

    assert evidence()["account_daily_loss_cap_inr"] == 200
    assert evidence()["account_day_pnl_inr"] is None
    alert = await client.put(url, json={**legacy, "account_daily_loss_mode": "alert_only"})
    assert alert.json()["account_daily_loss_mode"] == "alert_only"
    assert (await client.put(url, json={**legacy, "account_daily_loss_cap_inr": 200})).status_code == 422
    assert (await client.put(url, json={"lanes": lanes})).json()["account_daily_loss_mode"] == "alert_only"
    assert evidence()["account_daily_loss_cap_inr"] is None
    monkeypatch.setattr(daily_loss, "account_day_pnl_inr", lambda **kw: -500)
    risk = platform_status.account_risk_view(session_factory)
    assert risk["state"] == "breached" and risk["effect"] == "notify" and not risk["cap_reached"]
    assert evidence()["account_daily_loss_cap_inr"] is None
    disabled = await client.put(url, json={
        "lanes": lanes, "account_daily_loss_mode": "disabled", "account_daily_loss_cap_inr": None,
    })
    assert disabled.status_code == 200
    assert platform_status.account_risk_view(session_factory)["day_pnl_inr"] == -500
    assert evidence()["account_daily_loss_cap_inr"] is None


@pytest.mark.asyncio
async def test_account_loss_alert_transition_retry_and_restart(session_factory, monkeypatch):
    from backend.platform import account_loss_alerts as alerts

    pnl = [100]
    monkeypatch.setattr(alerts, "account_day_pnl_inr", lambda **kw: pnl[0])
    send = AsyncMock()
    monkeypatch.setattr(alerts.owner_alerts, "_send", send)
    platform_settings.update_live_settings(
        {}, actor_id=OWNER, session_factory=session_factory,
        account_daily_loss_mode="alert_only", account_daily_loss_cap_inr=500,
    )

    async def observe(value):
        pnl[0] = value
        await alerts.monitor_account_loss(session_factory)

    await observe(0)
    send.assert_not_awaited()
    await observe(-500)
    platform_settings.update_live_settings({"mis": True}, actor_id=OWNER, session_factory=session_factory)
    await observe(-600)
    assert send.await_count == 1
    assert _session_row(session_factory).loss_alert_state == "breached"
    send.side_effect = RuntimeError("transport unavailable")
    with pytest.raises(RuntimeError):
        await observe(None)
    await observe(None)
    assert send.await_count == 2
    with session_factory.begin() as session:
        session.get(PlatformLiveSetting, 1).loss_alert_claimed_at = NOW - timedelta(days=3650)
    send.side_effect = None
    await observe(None)
    assert _session_row(session_factory).loss_alert_state == "pnl_unavailable"
    await observe(-100)
    await observe(-10)
    assert send.await_count == 4
    assert "recovered" in send.await_args.kwargs["title"]
    assert _session_row(session_factory).loss_alert_state == "ok"


def test_unreadable_settings_are_never_an_absent_cap(monkeypatch):
    from backend.strategies import daily_loss

    def unavailable():
        raise RuntimeError("no store")

    monkeypatch.setattr(daily_loss, "strategy_daily_realized_loss_inr", lambda **kw: 0)
    monkeypatch.setattr(platform_status, "platform_account_scope", lambda factory: "")
    risk = platform_status.account_risk_view(unavailable)
    assert risk["mode"] == "unknown" and risk["effect"] == "block_increases"
    assert risk["cap_reached"] and risk["state"] == "settings_unavailable"
    evidence = daily_loss.admission_daily_loss_evidence(
        plan={"account_id": "kite:A"}, environment="live", session_factory=unavailable
    )
    assert evidence["account_loss_settings_unavailable"] is True


@pytest.mark.asyncio
async def test_stale_settings_cannot_undo_a_kill(client, session_factory, gate_session):
    url = f"{BASE}/live-settings"
    lanes = {"cnc": False, "mis": False, "futures": False, "options": True}
    old = await client.put(url, json={"lanes": lanes, "expected_updated_at": None})
    closed = {key: False for key in lanes}
    platform_settings.update_live_settings(closed, actor_id="kill", session_factory=session_factory)
    stale = {"lanes": lanes, "account_daily_loss_mode": "alert_only", "account_daily_loss_cap_inr": 500}
    assert (await client.put(url, json=stale)).status_code == 409
    version = old.json()["updated_at"]
    assert (await client.put(url, json={"lanes": lanes, "expected_updated_at": version})).status_code == 409
    assert (await client.put(url, json={**stale, "expected_updated_at": version})).status_code == 409
    current = (await client.get(url)).json()
    assert current["lanes"] == closed
    updated = await client.put(url, json={**stale, "lanes": closed, "expected_updated_at": current["updated_at"]})
    assert updated.status_code == 200
    assert updated.json()["lanes"] == closed
    assert len(_audit_rows(session_factory)) == 3

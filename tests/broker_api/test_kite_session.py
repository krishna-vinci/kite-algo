import asyncio
from datetime import datetime, timezone
from threading import Event
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import sessionmaker

from backend.broker_api.session import kite_auth, kite_session, token_recovery
from backend.platform import trading_readiness


OLD_TOKEN = "fake-expired-token"
NEW_TOKEN = "fake-replacement-token"


def test_callback_is_blank_and_loopback_only():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.app.middleware import setup_middleware

    app = FastAPI()
    setup_middleware(app)
    path = "/broker/callback?status=success&request_token=synthetic"
    client = TestClient(app, base_url="http://127.0.0.1:8777")
    response = client.get(path)
    assert response.status_code == 200 and response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert client.post(path).status_code == 404
    assert TestClient(app).get(path, headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 404


def test_approval_stops_before_backend_even_during_startup(monkeypatch):
    # Exercise Requests' redirect handling without a running API or any network.
    requests = kite_auth.requests
    session = requests.Session()
    session.trust_env = False
    start = "https://kite.zerodha.com/connect/authorize"
    finish = "https://kite.zerodha.com/connect/finish"
    callback = "http://127.0.0.1:8777/broker/callback?status=success&request_token=synthetic"
    calls = []

    def send(self, request, **kwargs):
        calls.append(request.url)
        response = requests.Response()
        response.status_code = 302
        response.url = request.url
        response.request = request
        response._content = b""
        response.headers["Location"] = {start: finish, finish: callback}[request.url]
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    response = session.get(start, allow_redirects=False)
    assert kite_auth._approval_url(session, response, 1) == callback
    assert calls == [start, finish]


@pytest.mark.parametrize("status,origin,query", [
    (403, "https://kite.zerodha.com", "status=success&request_token=synthetic"),
    (302, "https://other.invalid", "status=success&request_token=synthetic"),
    (302, "https://kite.zerodha.com", "status=error&request_token=synthetic"),
    (302, "https://kite.zerodha.com", "status=success&request_token=synthetic&request_token=second"),
])
def test_local_callback_rejects_invalid_responses_without_logging_secrets(status, origin, query):
    session = Mock()
    target = Mock(method="GET", url=f"{kite_auth.CALLBACK_URL}?{query}")
    with pytest.raises(ValueError) as exc:
        kite_auth._approval_url(session, Mock(status_code=status, url=origin, next=target), 1)
    assert "synthetic" not in str(exc.value)
    session.send.assert_not_called()


@pytest.mark.parametrize("loopback", [False, True])
def test_headless_login_keeps_access_token_out_of_logs(monkeypatch, caplog, broker, loopback):
    monkeypatch.setattr(kite_auth, "API_KEY", "fake-key")
    monkeypatch.setattr(kite_auth, "API_SECRET", "fake-secret")
    monkeypatch.setattr(kite_auth, "USER_ID", "fake-user")
    monkeypatch.setattr(kite_auth, "PASSWORD", "fake-password")
    monkeypatch.setattr(kite_auth, "TOTP_KEY", "fake-totp-key")
    monkeypatch.setattr(kite_auth.pyotp, "TOTP", Mock(return_value=Mock(now=lambda: "123456")))
    session = Mock(headers={})
    approval = "https://kite.zerodha.com/connect/authorize?test=1"
    target = Mock(method="GET", url=kite_auth.CALLBACK_URL + "?status=success&request_token=fake-request-token")
    final = (Mock(url=approval, status_code=302, next=target) if loopback
             else Mock(url="https://app.example/callback?request_token=fake-request-token", status_code=200))
    session.get.side_effect = [Mock(url=approval), final]
    session.post.side_effect = [
        Mock(status_code=200, json=lambda: {"data": {"request_id": "fake-request-id"}}),
        Mock(status_code=200),
    ]
    monkeypatch.setattr(kite_auth.requests, "Session", Mock(return_value=session))
    access_token = "fake-access-token-z8t96q"
    kite = Mock()
    kite.generate_session.return_value = {"access_token": access_token}
    kite.profile.return_value = {"user_id": "A"}
    monkeypatch.setattr(kite_auth, "KiteConnect", Mock(return_value=kite))

    with caplog.at_level("INFO", logger=kite_auth.__name__):
        if loopback:
            from backend.broker_api.broker_api import run_headless_login_and_persist_system_token

            factory, _, _ = broker
            with factory() as db:
                run_headless_login_and_persist_system_token(db)
                db.commit()
            with factory() as db:
                assert kite_session.get_system_access_token(db) == access_token
                assert kite_session.get_kite(Mock(headers={"x-session-id": "same-user"}), db).access_token == access_token
                assert db.get(kite_session.KiteSession, "other-user").access_token == "other"
            session.send.assert_not_called()
        else:
            assert kite_auth.login_headless() == (kite, access_token)

    kite.generate_session.assert_called_once_with("fake-request-token", api_secret="fake-secret")
    kite.set_access_token.assert_called_once_with(access_token)
    assert "Headless Kite login succeeded" in caplog.text
    assert access_token[-6:] not in caplog.text


def test_expiry_log_keeps_browser_session_id_out_of_structured_fields(monkeypatch, caplog):
    monkeypatch.setattr(kite_session, "_last_expiry_log", float("-inf"))
    session_id = "fake-browser-session-credential"

    kite_session._handle_session_expiry(session_id, OLD_TOKEN)

    record, = caplog.records
    assert record.getMessage() == "Kite session expiry hook triggered"
    assert record.system_session is False
    assert session_id not in repr(vars(record))


def test_session_sync_log_keeps_sql_parameters_out_of_exception_details(broker, monkeypatch, caplog):
    factory, _, _ = broker
    request = Mock(headers={"x-session-id": "same-user"})
    with factory() as db:
        kite_session.upsert_kite_session(db, "system", NEW_TOKEN, broker_user_id="A")
        db.commit()
        error = StatementError("Sync failed", "UPDATE kite_sessions", {"access_token": NEW_TOKEN}, None)
        monkeypatch.setattr(db, "commit", Mock(side_effect=error))

        client = kite_session.get_kite(request, db)

    assert client.access_token == NEW_TOKEN
    assert "Failed to sync session token from system token (StatementError)" in caplog.text
    assert NEW_TOKEN not in caplog.text


class FakeKite:
    def __init__(self, **kwargs):
        pass

    def set_access_token(self, token):
        self.access_token = token

    def set_session_expiry_hook(self, hook):
        self.session_expiry_hook = hook

    def profile(self):
        if self.access_token == OLD_TOKEN:
            self.session_expiry_hook()
            raise token_recovery.TokenException("fake secret omitted from recovery logs")
        return {"user_id": "A"}


@pytest.fixture
def broker(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'sessions.db'}")
    kite_session.KiteSession.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        for session_id, token, user in (
            ("system", OLD_TOKEN, "A"), ("same-user", OLD_TOKEN, "A"), ("other-user", "other", "B"),
        ):
            kite_session.upsert_kite_session(db, session_id, token, broker_user_id=user)
        db.commit()

    clock = Mock(return_value=1000.0)
    monkeypatch.setattr(kite_session, "API_KEY", "fake-key")
    monkeypatch.setattr(kite_session, "KiteConnect", FakeKite)
    monkeypatch.setattr(kite_session, "_system_expiry_handler", None)
    monkeypatch.setattr(kite_session, "_last_expiry_log", float("-inf"))
    monkeypatch.setattr(kite_session, "monotonic", clock)
    monkeypatch.setattr(token_recovery, "SessionLocal", factory)
    monkeypatch.setattr(token_recovery, "monotonic", clock)
    monkeypatch.setattr(token_recovery, "set_component_status", Mock())
    metadata = {}
    monkeypatch.setattr(token_recovery, "get_meta", lambda: metadata.copy())
    monkeypatch.setattr(token_recovery, "set_meta", metadata.__setitem__)
    monkeypatch.setattr(trading_readiness, "_broker_probe", None)
    monkeypatch.setattr(trading_readiness, "_cache", None)
    monkeypatch.setattr(trading_readiness, "alert_owner_nowait", Mock())
    trading_readiness.record_broker_probe(
        ok=True, user_id="A", detail="Broker profile verified", at=datetime.now(timezone.utc),
    )
    try:
        yield factory, clock, metadata
    finally:
        engine.dispose()


async def fire_expiry(client, count=1):
    def fire():
        for _ in range(count):
            with pytest.raises(token_recovery.TokenException):
                client.profile()

    await asyncio.to_thread(fire)


async def broker_status():
    inputs = trading_readiness.Readers(system_user_id=AsyncMock(return_value="A"))
    return (await trading_readiness._broker(datetime.now(timezone.utc), inputs))[0]


@pytest.mark.asyncio
async def test_system_expiry_closes_broker_until_verified_rotation(broker, monkeypatch):
    factory, _, metadata = broker
    login_started, finish_login = Event(), Event()

    def login():
        login_started.set()
        assert finish_login.wait(3)
        return kite_session.build_kite_client(NEW_TOKEN), NEW_TOKEN

    login_headless = Mock(side_effect=login)
    monkeypatch.setattr(token_recovery, "login_headless", login_headless)
    wake_order_runtime = Mock()
    recovery = token_recovery.TokenRecovery(daily_login_ready=lambda: True, on_rotation=wake_order_runtime)
    recovery.start(OLD_TOKEN)
    old_client = kite_session.build_kite_client(OLD_TOKEN, session_id="system")
    try:
        await fire_expiry(kite_session.build_kite_client(OLD_TOKEN, session_id="other-user"))
        assert await broker_status() == "ok"
        await fire_expiry(old_client, 50)
        assert await asyncio.to_thread(login_started.wait, 2)
        assert await broker_status() == "down"
        await fire_expiry(old_client, 50)
        finish_login.set()
        await recovery._task
        await fire_expiry(old_client)
        assert await broker_status() == "ok"
    finally:
        finish_login.set()
        await recovery.stop()

    login_headless.assert_called_once()
    wake_order_runtime.assert_called_once()
    with factory() as db:
        assert kite_session.get_system_access_token(db) == NEW_TOKEN
        assert {
            row.session_id: row.access_token for row in db.query(kite_session.KiteSession)
        } == {"system": NEW_TOKEN, "same-user": NEW_TOKEN, "other-user": "other"}
    assert metadata["daily_broker_login"]["mode"] == "token_recovery"
    assert metadata["daily_broker_login"]["token_suffix"] == NEW_TOKEN[-6:]
    assert await broker_status() == "ok"


@pytest.mark.asyncio
async def test_recovery_cooldown_and_three_failures_pause_until_daily_login(broker, monkeypatch, caplog):
    _, clock, metadata = broker
    login_headless = Mock(side_effect=RuntimeError("do-not-log-this-secret"))
    monkeypatch.setattr(token_recovery, "login_headless", login_headless)
    recovery = token_recovery.TokenRecovery(daily_login_ready=lambda: True, on_rotation=Mock())
    recovery.start(OLD_TOKEN)
    client = kite_session.build_kite_client(OLD_TOKEN, session_id="system")
    try:
        await fire_expiry(client, 50)
        await recovery._task
        assert login_headless.call_count == 1
        assert caplog.text.count("Kite session expiry hook triggered") == 1
        for seconds in (29, 30, 119, 120, 239, 240, 360):
            clock.return_value = 1000 + seconds
            await fire_expiry(client)
            await recovery._task
            assert login_headless.call_count == min(3, 1 + seconds // 120)
            if seconds <= 30:
                assert caplog.text.count("Kite session expiry hook triggered") == 1 + seconds // 30

        token_recovery.set_component_status.assert_called_with("broker_bootstrap", "degraded", detail=(
            "Kite token recovery failed (RuntimeError), attempt 3 of 3. "
            "Automatic recovery paused until the next daily login"
        ))
        assert "do-not-log-this-secret" not in caplog.text
        assert await broker_status() == "down"

        metadata["daily_broker_login"] = {
            "mode": "daily_scheduler", "status": "healthy", "last_success_at": "daily-login",
        }
        recovery.observe_system_token(OLD_TOKEN)
        await fire_expiry(client)
        await recovery._task
        assert login_headless.call_count == 4
    finally:
        await recovery.stop()


@pytest.mark.parametrize("scenario", ["unconfirmed_expiry", "wrong_account", "concurrent_rotation"])
@pytest.mark.asyncio
async def test_recovery_preserves_session_when_refresh_preconditions_fail(broker, monkeypatch, scenario):
    factory, _, _ = broker
    replacement = Mock()
    replacement.profile.return_value = {"user_id": "B" if scenario == "wrong_account" else "A"}
    login_headless = Mock(return_value=(replacement, NEW_TOKEN))
    monkeypatch.setattr(token_recovery, "login_headless", login_headless)
    expected_token = OLD_TOKEN
    if scenario == "unconfirmed_expiry":
        probe = Mock()
        probe.profile.side_effect = ConnectionError("fake transport failure")
        monkeypatch.setattr(token_recovery, "build_kite_client", Mock(return_value=probe))
    elif scenario == "concurrent_rotation":
        expected_token = "fake-intervening-token"

        def rotate_during_login():
            with factory() as db:
                kite_session.rotate_broker_access_token(db, expected_token, broker_user_id="A")
                db.commit()
            return replacement, NEW_TOKEN

        login_headless.side_effect = rotate_during_login

    recovery = token_recovery.TokenRecovery(daily_login_ready=lambda: True, on_rotation=Mock())
    recovery.start(OLD_TOKEN)
    try:
        await fire_expiry(kite_session.build_kite_client(OLD_TOKEN, session_id="system"))
        await recovery._task
    finally:
        await recovery.stop()

    assert login_headless.call_count == (0 if scenario == "unconfirmed_expiry" else 1)
    with factory() as db:
        assert kite_session.get_system_access_token(db) == expected_token
    assert await broker_status() == "down"


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_user", ["A", "B"])
async def test_verified_external_rotation_wakes_once_during_login_pause(broker, monkeypatch, stored_user):
    factory, _, _ = broker
    wake = Mock()
    login = Mock(side_effect=AssertionError("external rotation must never log in"))
    monkeypatch.setattr(token_recovery, "login_headless", login)
    recovery = token_recovery.TokenRecovery(daily_login_ready=lambda: True, on_rotation=wake)
    recovery.start(OLD_TOKEN, broker_user_id="A")
    recovery._failures = token_recovery.MAX_FAILURES
    trading_readiness.record_broker_token_expired()
    try:
        with factory() as db:
            kite_session.upsert_kite_session(db, "system", NEW_TOKEN, broker_user_id=stored_user)
            db.commit()
        recovery.observe_system_token(NEW_TOKEN)
        first = recovery._task
        recovery.observe_system_token(NEW_TOKEN)
        await first
        recovery.observe_system_token(NEW_TOKEN)
        assert recovery._task is first
        assert await broker_status() == ("ok" if stored_user == "A" else "down")
        assert wake.call_count == int(stored_user == "A")
        login.assert_not_called()
    finally:
        await recovery.stop()


@pytest.mark.asyncio
async def test_changed_credential_retries_transient_probe_without_login(broker, monkeypatch):
    factory, clock, _ = broker
    with factory() as db:
        kite_session.upsert_kite_session(db, "system", NEW_TOKEN, broker_user_id="A")
        db.commit()
    client = Mock()
    client.profile.side_effect = [ConnectionError(), {"user_id": "A"}]
    monkeypatch.setattr(token_recovery, "build_kite_client", lambda _: client)
    monkeypatch.setattr(token_recovery, "login_headless", Mock(side_effect=AssertionError()))
    wake = Mock()
    recovery = token_recovery.TokenRecovery(daily_login_ready=lambda: True, on_rotation=wake)
    recovery.start(OLD_TOKEN, broker_user_id="A")
    try:
        recovery.observe_system_token(NEW_TOKEN)
        await recovery._task
        recovery.observe_system_token(NEW_TOKEN)
        assert client.profile.call_count == 1 and not wake.called
        clock.return_value += 5
        recovery.observe_system_token(NEW_TOKEN)
        await recovery._task
        wake.assert_called_once_with()
        token_recovery.login_headless.assert_not_called()
    finally:
        await recovery.stop()


@pytest.mark.asyncio
async def test_live_restart_needs_matching_session_stream_and_unexpired_evidence(monkeypatch):
    from backend.broker_api.session import restart_probe as probe

    account = "kite:A"
    clock = Mock(return_value=20)
    now = datetime.now(timezone.utc).isoformat()
    status = dict(updated_at=now, last_tick_at=now, status="healthy", token_store_available=True,
                  session_version="old", system_session_id="system",
                  shards=[dict(last_connect_at=now, status="connected", connected=True, tokens=1,
                               feed_epoch="a", sequence=1, last_published_tick_at=now)])
    row = ["A", NEW_TOKEN, "new"]
    monkeypatch.setattr(probe, "monotonic", clock)
    monkeypatch.setattr(probe, "redis_market_status", AsyncMock(return_value=status))
    monkeypatch.setattr(probe, "_session", lambda db: row)
    monkeypatch.setattr(probe, "_refresh", lambda acct: row[2])
    monkeypatch.setattr(trading_readiness, "entry_gate", AsyncMock(return_value=(True, {})))
    monkeypatch.setattr(trading_readiness, "entry_gate_cached", lambda: (True, {}))
    assert not await probe.prepare_session_restart(account)
    status["session_version"] = "new"
    status["shards"].append(dict(status["shards"][0], feed_epoch="b", sequence=0, last_published_tick_at=None))
    assert not await probe.prepare_session_restart(account)
    status["shards"][1].update(sequence=1, last_published_tick_at=now)
    assert await probe.prepare_session_restart(account)
    assert probe.session_restart_ready(account, db=None)
    assert not probe.session_restart_ready("kite:B", db=None)
    row[2] = "changed"
    assert not probe.session_restart_ready(account, db=None)
    row[2] = "new"
    clock.return_value += 15
    assert not probe.session_restart_ready(account, db=None)
    assert await probe.prepare_session_restart(account)
    probe.invalidate()
    assert not probe.session_restart_ready(account, db=None)


def test_restart_refresh_checks_profile_and_held_marks(broker, monkeypatch):
    from backend.broker_api.session import restart_probe as probe

    client = Mock()
    client.profile.return_value = dict(user_id="A")
    client.orders.return_value = client.holdings.return_value = []
    client.margins.return_value = {"equity": {"enabled": True, "net": 250.0}}
    client.positions.return_value = {"net": [{"quantity": -2, "last_price": 0}]}
    monkeypatch.setattr(probe, "_session", lambda db: ("A", NEW_TOKEN, "62"))
    monkeypatch.setattr(probe, "SessionLocal", broker[0])
    monkeypatch.setattr(probe, "build_kite_client", lambda *a, **kw: client)
    assert probe._refresh("kite:A") is None
    client.positions.return_value["net"][0]["last_price"] = 15
    assert probe._refresh("kite:A") == "62"
    client.profile.return_value = dict(user_id="B")
    assert probe._refresh("kite:A") is None


@pytest.mark.asyncio
async def test_enabled_live_restart_wakes_ingest_without_delivery_holdings(monkeypatch):
    from types import SimpleNamespace

    from backend.app import background
    from backend.broker_api.orders import admission
    from backend.strategies import corporate_actions

    monkeypatch.setenv("ACCOUNT_INGEST_ACCOUNT_SCOPES", "")
    monkeypatch.setenv("HOSTED_LIVE_SESSION_RESTART", "1")
    monkeypatch.setenv("HOSTED_LIVE_SESSION_RESTART_STRATEGIES", "one")
    monkeypatch.setattr(admission, "system_account", lambda _: "kite:A")
    monkeypatch.setattr(corporate_actions, "watches_holdings", lambda *_: False)
    from contextlib import nullcontext

    wake = asyncio.Event()
    wake.set()
    ingest = AsyncMock(side_effect=[{}, asyncio.CancelledError()])
    app = SimpleNamespace(state=SimpleNamespace(
        account_ingest_wakeup=wake, account_truth_store=SimpleNamespace(session_factory=nullcontext),
        account_truth_service=SimpleNamespace(ingest_accounts=ingest)))
    monkeypatch.setattr(background, "set_component_status", Mock())
    monkeypatch.setattr(background, "heartbeat", Mock())
    await asyncio.wait_for(background._account_ingest_loop(app), timeout=2)
    assert [call.args for call in ingest.await_args_list] == [(["kite:A"],), (["kite:A"],)]


def test_api_image_defers_only_ticker_import(tmp_path):
    import importlib.metadata
    import shutil
    import subprocess
    import sys

    from scripts.lazy_kite_ticker import defer_ticker

    sdk = importlib.metadata.distribution("kiteconnect")
    package = shutil.copytree(sdk.locate_file("kiteconnect"), tmp_path / "kiteconnect", ignore=shutil.ignore_patterns("__pycache__"))
    defer_ticker(package / "__init__.py", sdk.version)
    # A fresh interpreter is required: the test runner already imported the SDK.
    subprocess.run([sys.executable, "-I", "-B", "-c", """
import sys
from unittest.mock import Mock
sys.path.insert(0, sys.argv[1])
from kiteconnect import KiteConnect, exceptions
assert 'kiteconnect.ticker' not in sys.modules
assert 'twisted' not in sys.modules and 'autobahn' not in sys.modules
client = KiteConnect(api_key='synthetic')
expired = Mock()
client.set_session_expiry_hook(expired)
response = Mock(status_code=403, headers={'content-type': 'application/json'})
response.json.return_value = {'error_type': 'TokenException', 'message': 'expired'}
client.reqsession.request = Mock(return_value=response)
try:
    client.profile()
except exceptions.TokenException:
    expired.assert_called_once_with()
else:
    raise AssertionError('expected the SDK session exception')
assert 'kiteconnect.ticker' not in sys.modules
from kiteconnect import KiteTicker
from kiteconnect.ticker import KiteTicker as Original
assert KiteTicker is Original
""", str(tmp_path)], check=True)


def test_unrecognized_sdk_initializer_is_untouched(tmp_path):
    from scripts.lazy_kite_ticker import defer_ticker

    init = tmp_path / "__init__.py"
    source = "from kiteconnect.ticker import KiteTicker\n"
    init.write_text(source)
    with pytest.warns(UserWarning, match="Keeping upstream imports"):
        defer_ticker(init, "5.2.2")
    assert init.read_text() == source

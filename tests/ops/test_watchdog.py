import asyncio
import io
import json
import os
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock

import pytest

from backend.platform import owner_alerts
from scripts.ops import watchdog


NOW = datetime(2026, 12, 17, 15, tzinfo=timezone.utc)


@pytest.fixture
def ntfy_receiver(monkeypatch):
    if os.getenv("KITE_TEST_NTFY_LOOPBACK") != "1":
        pytest.skip("set KITE_TEST_NTFY_LOOPBACK=1 to exercise local HTTP delivery")

    requests = []
    statuses = deque()

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, self.headers, body))
            self.send_response(statuses.popleft() if statuses else 204)
            self.end_headers()

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/synthetic-topic", requests, statuses
        finally:
            server.shutdown()
            thread.join(timeout=2)


@pytest.mark.asyncio
async def test_owner_alert_posts_to_loopback_receiver(ntfy_receiver, monkeypatch, caplog):
    url, requests, statuses = ntfy_receiver
    monkeypatch.setenv("SCHEDULER_NTFY_URL", url)
    monkeypatch.setattr(owner_alerts, "_dedupe", {})
    owner_alerts.alert_owner_nowait(
        key="fixture-protection", title="Synthetic protection exit",
        message="Check the simulated spread", tags=("warning", "shield"),
    )
    await asyncio.to_thread(owner_alerts.join_background_for_tests, timeout=3)
    (path, headers, body), = requests
    assert path == "/synthetic-topic"
    assert headers["Title"] == "Synthetic protection exit"
    assert headers["Tags"] == "warning,shield"
    assert body == b"Check the simulated spread"

    statuses.append(503)
    assert not await owner_alerts.alert_owner(
        key="fixture-unavailable", title="Synthetic unavailable", message="Check transport",
    )
    assert requests[-1][1]["Title"] == "Synthetic unavailable"
    assert "Owner alert transport failed for title Synthetic unavailable" in caplog.text

    monkeypatch.delenv("SCHEDULER_NTFY_URL")
    assert not await owner_alerts.alert_owner(
        key="fixture-unconfigured", title="Synthetic unconfigured", message="Check configuration",
    )
    assert len(requests) == 2
    assert "SCHEDULER_NTFY_URL is unset" in caplog.text


def test_watchdog_retries_failed_delivery_and_posts_recovery(ntfy_receiver, tmp_path, monkeypatch, capsys):
    url, requests, statuses = ntfy_receiver
    statuses.append(503)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(watchdog, "boot_id", lambda: "fixture-boot")
    alarm = "Simulated protection impaired"
    monkeypatch.setattr(watchdog, "sample", lambda: ({"protection": alarm}, "outstanding"))
    path = tmp_path / "kite-algo-watchdog" / "incidents.json"

    def run():
        monkeypatch.setattr(watchdog.sys, "stdin", io.StringIO(url))
        watchdog.main()
        return json.loads(path.read_text())["incidents"]

    assert run()["protection"]["count"] == 1
    assert requests == []
    assert run()["protection"]["sent"] is False
    assert "ntfy delivery failed for protection" in capsys.readouterr().err
    assert run()["protection"]["sent"] is True
    alarm = None
    assert run() == {}
    assert [(route, headers["Title"], headers["Priority"], headers["Tags"], body)
            for route, headers, body in requests] == [
        ("/synthetic-topic", "kite-algo: protection", "urgent", "kite-algo", b"Simulated protection impaired"),
        ("/synthetic-topic", "kite-algo: protection", "urgent", "kite-algo", b"Simulated protection impaired"),
        ("/synthetic-topic", "kite-algo: protection recovered", "default", "kite-algo", b"protection check passed."),
    ]


def test_verified_evening_session_and_exposure_after_close():
    sessions = dict.fromkeys(watchdog.EXCHANGES, "closed")
    sessions["MCX"] = "open"
    health = dict(checked_at=NOW.isoformat(), exposure="none_recorded", sessions=sessions)
    result = watchdog.checks(health, {}, NOW)
    assert "MCX" in result["feed-MCX"]
    assert result["protection"] and result["readiness"]
    sessions["MCX"] = "closed"
    assert "protection" not in watchdog.checks(health, {}, NOW)
    health["exposure"] = "outstanding"
    result = watchdog.checks(health, {}, NOW)
    assert result["protection"] and result["readiness"] and "feed-MCX" not in result


def test_shortened_expiry_session_and_missing_mcx_evidence(monkeypatch):
    from types import SimpleNamespace

    from backend.options.protection.expiry_policy import one_off_expiry_due
    from backend.platform import status
    from backend.strategies import market_session
    from backend.strategies.scheduling import SessionCalendarUnavailable, _session_occurrence

    # Synthetic session, independent of the machine's imported calendar.
    expiry = NOW.date()
    row = dict(verified=True, session_type="SPECIAL", opens_at="10:00", closes_at="11:30", calendar_version=7)

    def sessions(source, day):
        return [row] if source == market_session.CALENDAR_SOURCE and day == expiry else []

    monkeypatch.setattr(market_session, "_calendar_days", sessions)
    monkeypatch.setattr(status, "platform_account_scope", lambda _: None)
    run = SimpleNamespace(product="NRML", protection={"expiry_policy": "exit_before_cutoff"},
                          legs=[{"exchange": "NFO", "expiry_key": expiry.isoformat()}])
    occ = _session_occurrence({"id": "fixture", "exchange": "NSE"}, expiry)
    assert occ.calendar_version == 7 and occ.closes_at == NOW.replace(hour=6)
    with pytest.raises(SessionCalendarUnavailable, match="calendar_unavailable:MCX"):
        _session_occurrence({"id": "fixture", "exchange": "MCX"}, expiry)
    for now, opened in [(occ.closes_at - timedelta(seconds=1), True), (occ.closes_at, False)]:
        windows, exposure, _, _ = status._watch_scope(None, now)
        assert windows["NFO"] == ("open" if opened else "closed")
        assert one_off_expiry_due(run, {}, now=now) is opened
        assert windows["MCX"] == "unverified"
        checks = watchdog.checks(dict(checked_at=now.isoformat(), sessions=windows, exposure=exposure), {}, now)
        assert "MCX" in checks["calendar"] and checks["protection"]


def test_stale_green_cannot_clear_incidents():
    health = dict(checked_at=NOW.isoformat(), exposure="outstanding",
                  sessions=dict.fromkeys(watchdog.EXCHANGES, "closed"))
    old = (NOW - timedelta(minutes=2)).isoformat()
    assert watchdog.checks(health, dict(checked_at=old, entry_open=True), NOW)["readiness"]
    health["checked_at"] = old
    assert list(watchdog.checks(health, {}, NOW)) == ["watchdog"]


def test_after_hours_unknown_order_pages_even_when_protection_is_healthy():
    health = dict(checked_at=NOW.isoformat(), exposure="outstanding", work_pending=True,
                  sessions=dict.fromkeys(watchdog.EXCHANGES, "closed"), protection={"state": "ok"})
    readiness = dict(checked_at=NOW.isoformat(), entry_open=True)
    checks = watchdog.checks(health, readiness, NOW)
    assert checks["protection"] is None and checks["readiness"] is None
    assert "Unreconciled trading work" in checks["execution"]
    state = {}
    send = Mock(return_value=True)
    watchdog.advance(state, checks, 60, send)
    watchdog.advance(state, checks, 120, send)
    health["work_pending"] = False
    watchdog.advance(state, watchdog.checks(health, readiness, NOW), 180, send)
    assert [call.args[0] for call in send.call_args_list] == ["execution", "execution recovered"]


def test_incident_retries_delivery_escalates_once_and_resolves_once():
    state = {}
    send = Mock(side_effect=[False, True, True, False, True])
    for t in range(0, 780, 60):
        watchdog.advance(state, {"protection": "check"}, t, send)
    for t in range(780, 960, 60):
        watchdog.advance(state, {"protection": None}, t, send)
    assert [call.args[0] for call in send.call_args_list] == [
        "protection", "protection", "protection persists", "protection recovered", "protection recovered",
    ]
    assert state["incidents"] == {}


def test_host_monitoring_gap_survives_notification_outage_and_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(watchdog, "sample", lambda: ({}, "outstanding"))
    monkeypatch.setattr(watchdog, "boot_id", lambda: "test-host")
    path = tmp_path / "kite-algo-watchdog" / "incidents.json"
    path.parent.mkdir()
    path.write_text('{"last_seen": 1}')
    success = Mock()
    success.__enter__ = Mock(return_value=Mock(status=200))
    success.__exit__ = Mock(return_value=False)
    post = Mock(side_effect=[OSError(), success])
    monkeypatch.setattr(watchdog, "urlopen", post)
    for _ in range(3):
        monkeypatch.setattr(watchdog.sys, "stdin", io.StringIO("https://example.invalid/private"))
        watchdog.main()
    assert post.call_count == 2
    assert b"monitoring resumed" in post.call_args.args[0].data
    assert "private" not in path.read_text()
    assert b"outstanding" in post.call_args.args[0].data


def test_fast_reboot_with_login_loss_and_recovery(monkeypatch):
    monkeypatch.setattr(watchdog, "command", lambda *args: "running healthy" if args[0] == "docker" else None)
    state = {"boot": "before", "last_seen": 5}
    send = Mock(return_value=True)
    results, exposure = watchdog.sample()
    assert exposure == "unknown"
    for t in (65, 125):
        watchdog.advance(state, results, t, send, boot="after", exposure=exposure)
    watchdog.advance(state, {"watchdog": None}, 185, send, boot="after")
    assert [call.args[0] for call in send.call_args_list] == [
        "monitor resumed", "watchdog", "watchdog recovered",
    ]
    assert "rebooted" in send.call_args_list[0].args[1]


def test_nse_tick_failure_outside_session_does_not_imply_stale_mcx_or_cnc():
    sessions = dict.fromkeys(watchdog.EXCHANGES, "closed")
    health = dict(checked_at=NOW.isoformat(), sessions=sessions, exposure="outstanding",
                  held_feeds={"MCX": "no_held_sample"})
    gate = dict(checked_at=NOW.isoformat(), entry_open=False, failing=["ticks"])
    assert watchdog.checks(health, gate, NOW)["readiness"] is None
    sessions["MCX"] = "open"
    result = watchdog.checks(health, gate, NOW)
    assert result["readiness"] is None and "feed-MCX" not in result
    health["held_feeds"]["MCX"] = "stale"
    assert "stale" in watchdog.checks(health, gate, NOW)["feed-MCX"]
    gate["failing"].append("redis")
    assert watchdog.checks(health, gate, NOW)["readiness"]


def test_timer_reuses_cookie_and_refreshes_once_on_login_loss(monkeypatch):
    calls = []
    stamp = datetime.now(timezone.utc).isoformat()

    def fake_command(*args):
        calls.append(args)
        if args[0] == "docker":
            return "running healthy"
        if args[0] == "curl":
            assert "-b" in args and args[-1].startswith("http://127.0.0.1:13000/api/platform/")
            if args[-1].endswith("/watchdog"):
                if len(calls) == len(watchdog.CONTAINERS) + 1:
                    return '{"detail":"App authentication required"}\n401'
                return json.dumps(dict(checked_at=stamp, exposure="none_recorded",
                                       sessions=dict.fromkeys(watchdog.EXCHANGES, "closed"))) + "\n200"
            return json.dumps(dict(checked_at=stamp, entry_open=True)) + "\n200"
        assert args[1].endswith("/.kite-login.py")
        return ""

    monkeypatch.setattr(watchdog, "command", fake_command)
    for _ in range(2):
        assert watchdog.sample()[1] == "none_recorded"
    assert sum(args[0] == watchdog.sys.executable for args in calls) == 1


@pytest.mark.parametrize(("response", "diagnostic"), [
    ('{"detail":"Not Found"}\n404', "Check app and watchdog versions"),
    ('{"detail":"Unavailable"}\n503', "Health unavailable"),
    (None, "Health unavailable"),
])
def test_unavailable_watchdog_keeps_incidents_open_without_login(monkeypatch, response, diagnostic):
    calls = []

    def fake_command(*args):
        if args[0] == "docker":
            return "running healthy"
        calls.append(args)
        assert args[0] == "curl" and args[-1].endswith("/watchdog")
        return response

    monkeypatch.setattr(watchdog, "command", fake_command)
    state = {"incidents": {"protection": {"count": 2, "since": 0, "sent": True}}}
    send = Mock(return_value=True)
    for now in (60, 120):
        results, exposure = watchdog.sample()
        assert exposure == "unknown" and diagnostic in results["watchdog"]
        watchdog.advance(state, results, now, send)
    assert len(calls) == 2
    assert "protection" in state["incidents"]
    send.assert_called_once_with("watchdog", results["watchdog"], "urgent")


def test_damaged_checkpoint_restarts_checks_and_retries_incident(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(watchdog, "sample", lambda: ({"protection": "check positions"}, "unknown"))
    monkeypatch.setattr(watchdog, "boot_id", lambda: "test-host")
    path = tmp_path / "kite-algo-watchdog" / "incidents.json"
    path.parent.mkdir()
    success = MagicMock()
    success.__enter__.return_value.status = 200
    for malformed in ('{"', '[]', '{"last_seen":1,"incidents":{"protection":{"count":"broken"}}}'):
        path.write_text(malformed)
        post = Mock(side_effect=[OSError(), success, success])
        monkeypatch.setattr(watchdog, "urlopen", post)
        for _ in range(3):
            monkeypatch.setattr(watchdog.sys, "stdin", io.StringIO("https://example.invalid/private"))
            watchdog.main()
        assert [entry.args[0].get_header("Title") for entry in post.call_args_list] == [
            "kite-algo: monitor state reset", "kite-algo: monitor state reset", "kite-algo: protection",
        ]
        checkpoint = json.loads(path.read_text())
        assert "state_reset" not in checkpoint
        assert checkpoint["incidents"]["protection"]["count"] == 3

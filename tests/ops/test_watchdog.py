from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from scripts.ops import watchdog


NOW = datetime(2026, 12, 17, 15, tzinfo=timezone.utc)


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
    import io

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
    import json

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
                    return None
                return json.dumps(dict(checked_at=stamp, exposure="none_recorded",
                                       sessions=dict.fromkeys(watchdog.EXCHANGES, "closed")))
            return json.dumps(dict(checked_at=stamp, entry_open=True))
        assert args[1].endswith("/.kite-login.py")
        return ""

    monkeypatch.setattr(watchdog, "command", fake_command)
    for _ in range(2):
        assert watchdog.sample()[1] == "none_recorded"
    assert sum(args[0] == watchdog.sys.executable for args in calls) == 1


def test_damaged_checkpoint_restarts_checks_and_retries_incident(tmp_path, monkeypatch):
    import io
    import json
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

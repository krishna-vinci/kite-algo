import asyncio
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from backend.platform import trading_readiness as readiness


NOW = datetime(2026, 12, 7, 5, 0, tzinfo=timezone.utc)


def ago(seconds):
    return NOW - timedelta(seconds=seconds)


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch):
    monkeypatch.setattr(readiness, "_cache", None)
    monkeypatch.setattr(readiness, "_broker_probe", None)
    monkeypatch.setattr(readiness, "_last_entry_open", None)
    monkeypatch.setattr(readiness, "alert_owner_nowait", lambda **kwargs: None)


@pytest.fixture
def readers():
    readiness.record_broker_probe(ok=True, user_id="A", detail="profile verified", at=ago(180))
    return readiness.Readers(
        redis_ping=AsyncMock(return_value=True),
        system_user_id=AsyncMock(return_value="A"),
        ingest_states=AsyncMock(return_value=[{
            "account_id": "kite:A", "status": "idle", "last_complete_ingest_at": ago(180),
        }]),
        nse_session=AsyncMock(return_value={"open": True, "reason": "open"}),
        market_status=AsyncMock(return_value={"last_tick_at": ago(15).isoformat()}),
        unknown_outcomes=AsyncMock(return_value={}),
        backup_last_success=AsyncMock(return_value=ago(26 * 3600)),
        components=AsyncMock(return_value={"account_ingest": {
            "last_heartbeat": ago(180).isoformat(), "meta": {"interval_seconds": 60},
        }}),
        oldest_unresolved=AsyncMock(return_value=ago(600)),
        calendar_end=AsyncMock(return_value=date(2027, 12, 31)),
    )


@pytest.mark.asyncio
async def test_all_checks_are_ok_at_their_freshness_limits(readers):
    result = await readiness.evaluate(now=NOW, readers=readers)

    assert result.checked_at == NOW
    assert result.entry_open
    assert not result.failing
    assert {name: check.status for name, check in result.checks.items()} == dict.fromkeys(
        ("redis", "broker", "ingest", "ticks", "unknown_outcomes", "backups", "heartbeats", "stuck_work", "calendar"),
        "ok",
    )


@pytest.mark.parametrize(
    "check, reader, value",
    [
        ("redis", "redis_ping", False),
        ("broker", "system_user_id", "B"),
        ("ingest", "ingest_states", [
            {"account_id": "kite:A", "status": "idle", "last_complete_ingest_at": NOW},
            {"account_id": "kite:B", "status": "idle", "last_complete_ingest_at": ago(181)},
        ]),
        ("ingest", "ingest_states", [{"account_id": "kite:A"}]),
        ("ingest", "ingest_states", [{
            "account_id": "kite:A", "status": "stale", "last_complete_ingest_at": NOW,
        }]),
        ("ticks", "market_status", {"last_tick_at": ago(16).isoformat()}),
        ("ticks", "market_status", None),
        ("ticks", "nse_session", {"open": False, "reason": "calendar_unavailable"}),
        ("unknown_outcomes", "unknown_outcomes", {"kite:A": ["submission-1", "request-1"]}),
    ],
)
@pytest.mark.asyncio
async def test_each_gating_failure_closes_entries(readers, check, reader, value):
    inputs = replace(readers, **{reader: AsyncMock(return_value=value)})
    result = await readiness.evaluate(now=NOW, readers=inputs)

    assert result.failing == [check]
    assert not result.entry_open
    assert result.checks[check].gates_entries
    assert result.checks[check].status == "down"
    if check == "unknown_outcomes":
        assert "submission-1" in result.checks[check].detail
        assert "request-1" in result.checks[check].detail


@pytest.mark.parametrize("probe", [None, (True, ago(601)), (False, NOW)])
@pytest.mark.asyncio
async def test_broker_requires_a_successful_fresh_probe(readers, monkeypatch, probe):
    monkeypatch.setattr(readiness, "_broker_probe", None)
    if probe is not None:
        ok, at = probe
        readiness.record_broker_probe(ok=ok, user_id="A", detail="profile probe", at=at)

    result = await readiness.evaluate(now=NOW, readers=readers)

    assert result.failing == ["broker"]


@pytest.mark.asyncio
async def test_redis_ping_has_a_half_second_timeout(readers):
    async def slow_ping():
        await asyncio.sleep(1)

    result = await readiness.evaluate(now=NOW, readers=replace(readers, redis_ping=slow_ping))

    assert result.failing == ["redis"]
    assert "TimeoutError" in result.checks["redis"].detail


@pytest.mark.asyncio
async def test_advisory_checks_degrade_without_closing_entries(readers):
    readers.backup_last_success.return_value = None
    readers.components.return_value["account_ingest"]["last_heartbeat"] = ago(181).isoformat()
    readers.oldest_unresolved.return_value = ago(601)

    result = await readiness.evaluate(now=NOW, readers=readers)

    assert result.entry_open
    for name in ("backups", "heartbeats", "stuck_work"):
        assert result.checks[name].status == "degraded"
        assert not result.checks[name].gates_entries

    readers.backup_last_success.return_value = ago(26 * 3600 + 1)
    result = await readiness.evaluate(now=NOW, readers=readers)
    assert result.checks["backups"].status == "degraded"


@pytest.mark.parametrize(
    "end, status", [(date(2026, 12, 28), "ok"), (date(2026, 12, 27), "warn"),
                    (date(2026, 12, 7), "warn"), (date(2026, 12, 6), "down"), (None, "down")],
)
@pytest.mark.asyncio
async def test_calendar_warns_inside_twenty_days_and_never_gates(readers, end, status):
    readers.calendar_end.return_value = end

    result = await readiness.evaluate(now=NOW, readers=readers)

    assert result.checks["calendar"].status == status
    assert not result.checks["calendar"].gates_entries
    assert result.entry_open


@pytest.mark.asyncio
async def test_closed_nse_session_skips_ticks(readers):
    readiness.record_broker_probe(ok=True, user_id="A", detail="profile verified", at=NOW)
    readers.nse_session.return_value = {"open": False, "reason": "after_close"}
    readers.market_status.return_value = None

    result = await readiness.evaluate(now=NOW, readers=readers)

    assert result.entry_open
    assert result.checks["ticks"].status == "skipped"
    readers.market_status.assert_not_awaited()


@pytest.mark.parametrize("age, session_open, expected", [(200, True, "down"), (600, False, "ok"), (601, False, "down")])
@pytest.mark.asyncio
async def test_broker_profile_freshness_depends_on_nse_session(readers, monkeypatch, age, session_open, expected):
    monkeypatch.setattr(readiness, "_broker_probe", None)
    readiness.record_broker_probe(ok=True, user_id="A", detail="profile verified", at=ago(age))
    readers.nse_session.return_value = {"open": session_open, "reason": "open" if session_open else "after_close"}

    result = await readiness.evaluate(now=NOW, readers=readers)

    assert result.checks["broker"].status == expected
    assert readiness.BROKER_PROBE_INTERVAL_S == 60


@pytest.mark.asyncio
async def test_reader_exception_only_marks_its_check_down(readers):
    readers.backup_last_success.side_effect = OSError("private details")
    readers.unknown_outcomes.side_effect = RuntimeError("private details")

    result = await readiness.evaluate(now=NOW, readers=readers)

    assert result.failing == ["unknown_outcomes"]
    for name, error in (("backups", "OSError"), ("unknown_outcomes", "RuntimeError")):
        assert result.checks[name].status == "down"
        assert error in result.checks[name].detail
        assert "private details" not in result.checks[name].detail


@pytest.mark.asyncio
async def test_entry_gate_closes_when_evaluation_raises(monkeypatch):
    monkeypatch.setattr(readiness, "evaluate", AsyncMock(side_effect=RuntimeError("unreadable")))

    opened, detail = await readiness.entry_gate()

    assert not opened
    assert detail["failing"] == ["readiness"]
    assert detail["checks"]["readiness"]["status"] == "down"
    assert not readiness.entry_gate_cached()[0]


@pytest.mark.asyncio
async def test_cached_gate_expires_after_two_minutes(readers, monkeypatch):
    result = await readiness.evaluate(now=NOW, readers=readers)
    evaluate = AsyncMock(return_value=result)
    monkeypatch.setattr(readiness, "evaluate", evaluate)
    monkeypatch.setattr(readiness, "monotonic", lambda: 100.0)

    assert not readiness.entry_gate_cached()[0]
    assert await readiness.current() == result
    assert await readiness.current() == result
    evaluate.assert_awaited_once()
    monkeypatch.setattr(readiness, "monotonic", lambda: 111.0)
    assert await readiness.current() == result
    assert evaluate.await_count == 2
    monkeypatch.setattr(readiness, "monotonic", lambda: 231.0)
    assert readiness.entry_gate_cached()[0]
    monkeypatch.setattr(readiness, "monotonic", lambda: 231.1)
    assert not readiness.entry_gate_cached()[0]


@pytest.mark.asyncio
async def test_broker_and_gate_alert_once_on_closing(readers, monkeypatch):
    alerts = []
    monkeypatch.setattr(readiness, "alert_owner_nowait", lambda **alert: alerts.append(alert))
    monkeypatch.setattr(readiness, "Readers", lambda: readers)
    original = readiness.evaluate
    monkeypatch.setattr(readiness, "evaluate", lambda: original(now=NOW))

    assert (await readiness.entry_gate())[0]
    await asyncio.to_thread(readiness.record_broker_token_expired)
    assert not readiness.entry_gate_cached()[0]
    opened, evidence = await readiness.entry_gate()
    assert not opened
    assert evidence["checks"]["broker"]["status"] == "down"
    assert "TokenException" in evidence["checks"]["broker"]["detail"]
    assert not (await readiness.entry_gate())[0]
    assert [alert["key"] for alert in alerts] == [
        "readiness:broker:" + datetime.now(readiness.IST).date().isoformat(),
        "readiness:gate:broker:2026-12-07-10",
    ]


@pytest.mark.asyncio
async def test_default_backup_reader_handles_absent_directory_and_reads_marker(tmp_path, monkeypatch):
    marker = tmp_path / "backup-status" / "LAST_SUCCESS"
    monkeypatch.setattr(readiness, "BACKUP_MARKER", marker)
    read_backup = readiness.Readers().backup_last_success

    assert await read_backup() is None
    marker.parent.mkdir()
    marker.write_text("2026-12-07T05:00:00Z kite.dump\n", encoding="utf-8")
    assert await read_backup() == NOW


def test_system_broker_probe_uses_the_system_token_and_profile_identity(monkeypatch):
    from backend.app import background, database
    from backend.broker_api.session import kite_session

    db = object()
    get_token = Mock(return_value="fake-token")
    profile = Mock(return_value={"user_id": "A"})
    build_client = Mock(return_value=SimpleNamespace(profile=profile))
    monkeypatch.setattr(database, "SessionLocal", lambda: nullcontext(db))
    monkeypatch.setattr(kite_session, "get_system_access_token", get_token)
    monkeypatch.setattr(kite_session, "build_kite_client", build_client)

    assert background._probe_system_broker() == (True, "A", "Broker profile verified")
    get_token.assert_called_once_with(db)
    build_client.assert_called_once_with("fake-token", session_id="system")
    profile.assert_called_once_with()

    profile.side_effect = ConnectionError("redacted")
    assert background._probe_system_broker() == (
        False, None, "Broker profile probe failed (ConnectionError)",
    )


def test_ingest_accounts_exclude_the_paper_only_hosted_allowlist(monkeypatch):
    monkeypatch.setenv("ACCOUNT_INGEST_ACCOUNT_SCOPES", "kite:A")
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:paper-a,kite:A")
    db = Mock()
    db.execute.return_value.mappings.return_value = []
    monkeypatch.setattr(readiness, "platform_session_factory", lambda: lambda: nullcontext(db))
    monkeypatch.setattr(readiness, "_system_user_id", lambda _db: "B")

    assert [row["account_id"] for row in readiness._read_ingest_states()] == ["kite:A", "kite:B"]


@pytest.mark.asyncio
async def test_lost_kite_writer_lock_is_visible_and_alert_only(readers):
    readers.components.return_value = {
        "kite_writer": {
            "status": "degraded",
            "last_heartbeat": NOW.isoformat(),
            "meta": {"interval_seconds": 10},
        }
    }
    result = await readiness.evaluate(now=NOW, readers=readers)
    assert result.entry_open
    assert result.checks["heartbeats"].status == "degraded"
    assert "kite_writer" in result.checks["heartbeats"].detail

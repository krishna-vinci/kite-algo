"""Confirmed strategy monitoring: what is understood, what is noticed, and what is never repeated."""

import asyncio
from contextlib import nullcontext
from datetime import datetime, timedelta
import json
from types import SimpleNamespace as Row

from fastapi import HTTPException
import pytest

from backend.assistant import store, strategy_context, strategy_monitor as monitor, watches

NOW = datetime.fromisoformat("2026-01-06T11:00:00+05:30")
SINCE = NOW - timedelta(hours=2)
CTX = dict(scope=dict(strategy_id="s", mode="paper", version_id="v2"))


@pytest.mark.parametrize("question, action", [
    ("Notify me about failed runs", "start:failed"),
    ("Alert me when a decision is refused or skipped", "start:refused"),
    ("Let me know if a run fails", "start:failed"),
    ("Warn me about daily exceptions", "start:exceptions"),
    ("Notify me if runs are unusually slow", "start:performance"),
    ("Alert me about unusual refusals", "start:performance"),
    ("Monitor this strategy", "start:exceptions,performance"),
    ("Stop monitoring", "stop"),
    ("Don't notify me", "stop"),
])
def test_requests_become_an_exact_action(question, action):
    result = monitor.preview(question)
    assert result["kind"] == "monitor" and result["action"] == action and result["label"]


@pytest.mark.parametrize("question", [
    "Why did the last run fail?", "What alerts are on?", "Tell me when the last run failed",
    "Show today's exceptions", "Why did you not notify me about the failed run?",
])
def test_other_questions_are_left_alone(question):
    assert monitor.preview(question) is None


@pytest.mark.parametrize("question", [
    "Notify me if profit falls", "Alert me when it enters a trade", "Email me and alert me on failed runs",
    "Alert me if a run fails and stop the strategy", "Notify me if 3 runs fail", "Notify me when Mars is up",
    "Stop notifications about failed runs", "Notify me about failed orders",
])
def test_unsupported_requests_are_refused(question):
    with pytest.raises(ValueError):
        monitor.preview(question)


def runs(*newest, prior=8, seconds=60.0, refusals=0):
    old = [Row(id=f"p{i}", attempt=1, ended=SINCE - timedelta(days=i + 1), seconds=seconds, refusals=refusals)
           for i in range(prior)]
    return [*newest, *old]


def run(seconds=60.0, refusals=0):
    return Row(id="new", attempt=1, ended=NOW, seconds=seconds, refusals=refusals)


@pytest.mark.parametrize("history, kinds", [
    (runs(run(seconds=180.0)), ["slow"]),
    (runs(run(seconds=110.0)), []),  # not twice the usual time
    (runs(run(seconds=180.0), prior=7), []),  # too little history
    (runs(run(seconds=None)), []),
    (runs(run(refusals=3)), ["refusals"]),
    (runs(run(refusals=2)), []),
    (runs(run(refusals=3), refusals=3), []),
    (runs(), []),  # nothing finished since monitoring began
])
def test_only_clear_departures_from_enough_history_are_unusual(history, kinds):
    assert [kind for kind, *_ in monitor._unusual(history, SINCE)] == kinds


class Db:
    """Answers each query from the first matching fragment, and keeps what was sent."""

    def __init__(self, **answers):
        self.answers, self.sent = answers, []

    def execute(self, query, params=None):
        sql = str(query)
        self.sent.append((sql, params))
        found = next((v for k, v in self.answers.items() if k in sql), [])
        return Row(first=lambda: found[0] if found else None, all=lambda: found, rowcount=len(found))


class Factory:
    def __init__(self, db):
        self.db = db

    def __call__(self):
        return nullcontext(self.db)

    begin = __call__


SCHEDULED = [Row(version_id="v2", version=2)]


@pytest.fixture
def platform(monkeypatch):
    daily = dict(exceptions=[], truncated=False)
    monkeypatch.setattr(watches, "enabled", lambda: True)
    monkeypatch.setattr(store, "now", lambda: NOW)
    monkeypatch.setattr(strategy_context, "read_only", lambda db: None)
    monkeypatch.setattr(strategy_context, "setup", lambda *_: Row(id="s", name="Trend", account="kite:paper"))
    monkeypatch.setattr(strategy_context, "_job", lambda *_: None)
    monkeypatch.setattr(strategy_context, "_daily", lambda *_: daily)
    return daily


def job(*checks, last=NOW - timedelta(minutes=5), **rule):
    return dict(owner="o", id="w", last_check=last, next_check=NOW, rule=dict(
        dict(skill="strategy", strategy_id="s", version_id="v2", mode="paper", account="kite:paper",
             checks=list(checks), since={c: SINCE.isoformat() for c in checks}), **rule))


def issue(code, at, evaluation=None):
    return dict(code=code, message=code, at=at, job_id=None, evaluation_id=evaluation)


def test_each_check_notices_only_its_own_new_events(platform):
    platform["exceptions"] = [
        issue("refused", NOW - timedelta(minutes=30), "e1"),
        issue("refused", SINCE - timedelta(minutes=1), "e0"),  # before monitoring began
        issue("fill_failed", NOW - timedelta(minutes=30), "e2"),
        issue("fill_pending", NOW - timedelta(minutes=2), "e3"),  # still normal
        issue("job_problem", NOW, None),  # reported once, by the failed-run check
    ]
    db = Db(hosted_strategy_schedules=SCHEDULED)
    status, notices = monitor.check(Factory(db), job("refused"), NOW)
    assert status == "Checked" and [n["summary"] for _, n in notices] == ["Trend · Practice · v2: refused"]
    _, all_of_them = monitor.check(Factory(db), job("exceptions"), NOW)
    assert [n["summary"].split(": ")[1] for _, n in all_of_them] == ["refused", "fill_failed"]
    # The same event always has the same key, so the saved notice is never repeated.
    assert all_of_them[0][0] == notices[0][0]
    assert not any(word in sql for sql, _ in db.sent for word in ("INSERT", "UPDATE", "DELETE"))


def test_failed_runs_are_reread_with_an_overlap_but_never_before_the_start(platform):
    failed = [Row(id="j", attempt=1, status="failed", completion_state="exited", ended=NOW)]
    db = Db(hosted_strategy_schedules=SCHEDULED, recovery_required=failed)
    _, notices = monitor.check(Factory(db), job("failed"), NOW)
    assert len(notices) == 1 and "did not finish normally" in notices[0][1]["summary"]
    assert db.sent[-1][1]["start"] == NOW - timedelta(minutes=65)
    resumed = NOW - timedelta(minutes=10)
    monitor.check(Factory(db), job("failed", resumed=resumed.isoformat()), NOW)
    assert db.sent[-1][1]["start"] == resumed
    monitor.check(Factory(db), job("failed", last=None), NOW)
    assert db.sent[-1][1]["start"] == SINCE


def test_too_little_history_is_stated(platform):
    db = Db(hosted_strategy_schedules=SCHEDULED, handoff_at=runs(prior=3))
    status, notices = monitor.check(Factory(db), job("performance"), NOW)
    assert "needs 8 earlier finished runs; 3 recorded" in status and notices == []


def test_monitoring_stops_reporting_without_access_or_an_active_schedule(platform, monkeypatch):
    assert monitor.check(Factory(Db()), job("failed"), NOW) == (
        "Not monitoring: this version has no active schedule", [])
    moved = monitor.check(Factory(Db(hosted_strategy_schedules=SCHEDULED)), job("failed", account="other"), NOW)
    assert "account changed" in moved[0] and moved[1] == []

    def denied(*_):
        raise HTTPException(403, "No access")

    monkeypatch.setattr(strategy_context, "setup", denied)
    assert "access is unavailable" in monitor.check(Factory(Db()), job("failed"), NOW)[0]


def saved_rule(db):
    return next(json.loads(params["rule"]) for sql, params in db.sent if "INSERT INTO assistant_watches" in sql)


@pytest.mark.parametrize("version", ["v2", None])  # no run yet, so the scheduled version is used
def test_confirm_saves_one_watch_from_now(platform, version):
    db = Db(hosted_strategy_schedules=SCHEDULED)
    ctx = dict(scope=dict(CTX["scope"], version_id=version))
    message = monitor.confirm(Factory(db), "o", ctx, "start:failed")
    rule = saved_rule(db)
    assert rule["version_id"] == "v2" and rule["since"] == {"failed": NOW.isoformat()}
    assert "Trend · Practice · v2: failed runs" in message and "only in this app" in message
    assert db.sent[-1][1]["id"] == monitor._id("s", "v2", "paper")


def test_a_second_request_adds_a_check_without_restarting_the_first(platform):
    old = Row(rule=job("failed")["rule"], paused=False)
    db = Db(hosted_strategy_schedules=SCHEDULED, **{"FOR UPDATE": [old]})
    monitor.confirm(Factory(db), "o", CTX, "start:performance")
    assert saved_rule(db)["since"] == {"failed": SINCE.isoformat(), "performance": NOW.isoformat()}


def test_confirm_refuses_when_off_unscheduled_or_malformed(platform, monkeypatch):
    db = Db()
    with pytest.raises(ValueError, match="no active Practice schedule"):
        monitor.confirm(Factory(db), "o", CTX, "start:failed")
    for action in ("start:", "start:profit", "buy"):
        with pytest.raises(ValueError, match="not valid"):
            monitor.confirm(Factory(db), "o", CTX, action)
    monkeypatch.setattr(watches, "enabled", lambda: False)
    with pytest.raises(ValueError, match="turned off"):
        monitor.confirm(Factory(db), "o", CTX, "start:failed")
    assert monitor.current(Factory(db), "o", CTX) is None
    assert not any("INSERT" in sql for sql, _ in db.sent)


def test_current_and_stop(platform):
    watch = Row(rule=dict(label="Trend · Practice · v2: failed runs"), paused=False, status="Checked")
    db = Db(assistant_watches=[watch])
    assert monitor.current(Factory(db), "o", CTX) == "Trend · Practice · v2: failed runs. Checked."
    assert monitor.confirm(Factory(db), "o", CTX, "stop").startswith("Stopped")
    assert monitor.confirm(Factory(Db()), "o", CTX, "stop").startswith("This strategy was not")


@pytest.mark.parametrize("status, retry", [("Checked", False), (store.UNAVAILABLE, True)])
def test_a_failed_check_is_retried_and_notices_stay_in_the_app(platform, monkeypatch, status, retry):
    from backend.assistant import delivery

    def sent(*_):
        raise AssertionError("Strategy notices must not leave the app")

    monkeypatch.setattr(delivery, "record_watch", sent)
    db = Db(**{"UPDATE assistant_watches": [1], "INSERT INTO assistant_notices": [1]})
    store.record(Factory(db), job("failed"), status, [("k", dict(summary="x"))])
    assert db.sent[0][1]["retry"] is retry
    assert any("INSERT INTO assistant_notices" in sql for sql, _ in db.sent)


def test_the_loop_runs_a_strategy_watch(platform, monkeypatch):
    on, recorded = iter([True, True, False]), []
    monkeypatch.setattr(watches, "enabled", lambda: next(on))
    monkeypatch.setattr(store, "claim", lambda factory: job("failed"))
    monkeypatch.setattr(monitor, "check", lambda factory, claimed, now: ("Checked", []))
    monkeypatch.setattr(store, "record", lambda factory, claimed, *result: recorded.append(result))
    asyncio.run(watches.run(None, None))
    assert recorded == [("Checked", [])]

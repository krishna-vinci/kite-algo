"""Which fact a strategy's status shows first, and when a waiting trade can still be approved."""

import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from backend.api.services.strategy_ideas import _missed_run, _setup_attention, _setup_state  # noqa: E402
from backend.platform.strategy_overview import _action_code, _status, approval_block, paused_text  # noqa: E402

NOW = datetime(2026, 12, 16, 5, tzinfo=timezone.utc)


def _job(**values):
    return SimpleNamespace(**{
        "id": "j", "status": "running", "desired_state": "started", "stop_requested_at": None, "run_id": "r",
        "token_id": "t", "lease_epoch": 1, "attempt": 1, "lease_until": NOW + timedelta(minutes=5), "identity_json": {},
        "completion_state": None, "completion_at": None, "exit_code": None, "process_cleanup_state": None,
        "reconciled_at": None, "recovery_required_at": None, "execution_mode": "paper", "created_at": NOW, **values,
    })


REQUEST = SimpleNamespace(strategy_run_id="r", token_id="t", lease_epoch=1, attempt=1)
CLEAN = {
    "status": "stopped", "lease_until": None, "completion_state": "exited", "completion_at": NOW, "exit_code": 0,
    "process_cleanup_state": "confirmed", "reconciled_at": NOW,
}


@pytest.mark.parametrize("change", [{}, CLEAN])
def test_a_live_or_cleanly_finished_run_can_still_be_approved(change):
    assert approval_block(REQUEST, _job(**change), "j", NOW) is None


@pytest.mark.parametrize("change", [
    {"status": "failed"}, {"status": "hung"}, {"status": "recovery_required"}, {"lease_until": NOW},
    {"stop_requested_at": NOW}, {"attempt": 2}, {**CLEAN, "completion_state": "timeout"}, {**CLEAN, "exit_code": 1},
])
def test_a_dead_or_replaced_run_makes_its_approval_stale(change):
    assert approval_block(REQUEST, _job(**change), "j", NOW)[0] is True


def test_a_missing_or_superseded_run_fails_closed_and_a_closing_one_waits():
    assert approval_block(REQUEST, None, "j", NOW)[0] is True
    assert approval_block(REQUEST, _job(), "newer", NOW)[0] is True
    stale, reason = approval_block(REQUEST, _job(**{**CLEAN, "reconciled_at": None}), "j", NOW)
    assert stale is False and "not confirmed yet" in reason


def test_an_approval_never_hides_a_more_dangerous_fact():
    facts = {"unknown": False, "stuck": False, "unaccounted": False, "failed_open": False, "pending": True, "stale": False}
    assert _action_code(**facts) == "APPROVAL_WAITING"
    assert _action_code(**{**facts, "stale": True}) == "APPROVAL_STALE"
    for fact, code in (
        ("failed_open", "FAILED_WITH_OPEN_POSITION"), ("unaccounted", "POSITION_UNACCOUNTED"),
        ("stuck", "EXIT_STUCK"), ("unknown", "ORDER_OUTCOME_UNKNOWN"),
    ):
        facts[fact] = True
        assert _action_code(**facts) == code
    assert _action_code(**dict.fromkeys(facts, False)) is None


def test_positions_and_exits_stay_visible_while_an_approval_waits():
    strategy = SimpleNamespace(archived_at=None, status="active")

    def state(option_status=None, holdings=(), active=False, action="APPROVAL_WAITING"):
        return _status(strategy, None, option_status, holdings, active, action, False, False, False)[1]

    assert state() == "waiting_approval"
    assert state(holdings=["leg"]) == "holding"
    assert state("exiting", ["leg"]) == "exiting"
    assert state(holdings=["leg"], action="ORDER_OUTCOME_UNKNOWN") == "error"
    assert state(action="APPROVAL_STALE") == "error"
    assert state(holdings=["leg"], action="APPROVAL_STALE") == "holding"
    assert state(active=True, action="APPROVAL_STALE") == "running"


def test_setup_state_keeps_busy_waiting_open_and_paused_apart():
    strategy = SimpleNamespace(status="active")
    on = SimpleNamespace(status="active", archived_at=None)
    off = SimpleNamespace(status="disabled", archived_at=None)

    def state(hosted=on, schedule=None, **facts):
        return _setup_state(strategy, hosted, schedule, **{"opened": [], "waiting": False, "busy": False, **facts})

    assert state(busy=True) == "running"
    assert state(busy=True, waiting=True) == "waiting"
    assert state(opened=["run"], waiting=True) == "open"
    assert state(off) == "paused"
    assert state(schedule=SimpleNamespace(enabled=True, manual_paused_at=NOW)) == "paused"
    assert "Resume" in paused_text(True) and "Switch it on" in paused_text(False)


def test_setup_attention_orders_causes_and_stays_in_its_book():
    def code(**facts):
        found = _setup_attention(**{
            "switched_on": True, "opened": [], "unknown": False, "block": None, "job": None, "mode": "paper",
            "missed": None, **facts,
        })
        return found and found["code"]

    failed, stale = _job(status="failed"), (True, "Reject it.")
    assert code(unknown=True, job=failed, block=stale, opened=["run"]) == "ORDER_OUTCOME_UNKNOWN"
    assert code(job=failed, block=stale, opened=["run"]) == "FAILED_WITH_OPEN_POSITION"
    assert code(job=failed, block=stale) == "APPROVAL_STALE"
    assert code(job=failed, missed="Late.") == "RUN_FAILED"
    assert code(job=failed, mode="live") is None
    assert code(missed="Late.") == "RUN_MISSED"
    assert code(missed="Late.", switched_on=False) is None
    assert code(block=(False, "Wait.")) is None


def test_missed_run_ignores_holidays_other_books_and_later_runs():
    schedule = SimpleNamespace(execution_mode="paper", schedule_kind="daily", enabled=True, manual_paused_at=None)
    missed = SimpleNamespace(status="skipped", skip_reason="misfire_beyond_grace", due_at=NOW)
    earlier = _job(created_at=NOW - timedelta(days=1))
    assert _missed_run(schedule, earlier, missed, "paper")
    assert _missed_run(schedule, earlier, missed, "live") is None
    assert _missed_run(schedule, _job(created_at=NOW + timedelta(minutes=1)), missed, "paper") is None
    holiday = SimpleNamespace(status="skipped", skip_reason="market_holiday", due_at=NOW)
    assert _missed_run(schedule, earlier, holiday, "paper") is None

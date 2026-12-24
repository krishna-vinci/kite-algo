from datetime import datetime, time, timedelta

import pytest

from backend.assistant import workflows
from backend.market.market_hours import IST


def test_calendar_uses_verified_special_hours_and_skips_friday_holidays(monkeypatch):
    friday = datetime(2026, 12, 25, 10, tzinfo=IST)

    def hours(exchange, day):
        assert exchange == "NSE"
        if day == friday.date():
            return None
        return time(18), time(19)

    monkeypatch.setattr(workflows, "verified_session_window", hours)
    assert workflows.next_run({"schedule": "manual"}, friday) is None
    assert workflows.next_run({"schedule": "weekly"}, friday) == datetime(
        2027, 1, 1, 19, 15, tzinfo=IST
    )
    assert workflows.next_run({"schedule": "morning"}, friday) == datetime(
        2026, 12, 26, 17, 45, tzinfo=IST
    )
    assert workflows.next_run({"schedule": "close"}, friday) == datetime(
        2026, 12, 26, 19, 15, tzinfo=IST
    )
    rule = {"schedule": "interval", "minutes": 5}
    assert workflows.next_run(rule, friday) == datetime(2026, 12, 26, 18, 5, tzinfo=IST)


def test_recovery_only_returns_latest_usable_slot(monkeypatch):
    monkeypatch.setattr(
        workflows, "verified_session_window", lambda *_: (time(9, 15), time(15, 30))
    )
    stamp = datetime(2026, 12, 21, 10, 17, tzinfo=IST)
    old_due = stamp - timedelta(days=3)
    assert workflows.latest({"schedule": "morning"}, old_due, stamp) is None
    assert workflows.latest(
        {"schedule": "morning"}, old_due, stamp.replace(hour=9, minute=2)
    ) == stamp.replace(hour=9, minute=0)
    assert workflows.latest(
        {"schedule": "interval", "minutes": 5}, old_due, stamp
    ) == stamp.replace(minute=15)
    assert workflows.latest(
        {"schedule": "close"}, old_due, stamp.replace(hour=21)
    ) == stamp.replace(hour=15, minute=45)
    assert (
        workflows.latest(
            {"schedule": "interval", "minutes": 5}, old_due, stamp.replace(hour=16)
        )
        is None
    )
    monkeypatch.setattr(
        workflows,
        "verified_session_window",
        lambda *_: (_ for _ in ()).throw(RuntimeError("unverified")),
    )
    with pytest.raises(workflows.NoCalendar):
        workflows.next_run({"schedule": "close"}, stamp)

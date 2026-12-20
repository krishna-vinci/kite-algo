from datetime import datetime

import pytest

from backend.assistant.candles import IST, expected_slots, hourly, missing_ranges


def session(day="2026-12-18", kind="REGULAR", start="09:15", end="15:30"):
    return dict(
        session_date=day,
        session_type=kind,
        opens_at=start,
        closes_at=end,
        verified=True,
    )


def test_calendar_and_hours_keep_short_bars_and_skip_incomplete_groups():
    days = [
        session(),
        session("2026-12-19", "HOLIDAY", None, None),
        session("2026-12-20", "SPECIAL", "18:05", "19:15"),
    ]
    slots = expected_slots(days, "5minute", datetime(2026, 12, 21, tzinfo=IST))
    assert len(slots) == 75 + 14
    rows = [
        dict(ts=t, open=n, low=n - 1, high=n + 2, close=n + 1, volume=2)
        for n, t in enumerate(slots)
        if n != 13
    ]
    bars = hourly(slots, rows)
    assert len(bars) == 8
    assert bars[0] == dict(ts=slots[0], open=0, high=13, low=-1, close=12, volume=24)
    assert bars[1]["ts"] == slots[24]
    assert bars[5]["volume"] == 6
    assert bars[6]["ts"] == slots[75]
    assert bars[7]["volume"] == 4


def test_not_yet_final_and_unverified():
    with pytest.raises(ValueError):
        expected_slots([session()], "day", datetime(2026, 12, 18, 15, 32, tzinfo=IST))
    with pytest.raises(ValueError):
        expected_slots(
            [{**session(), "verified": False}],
            "day",
            datetime(2026, 12, 19, tzinfo=IST),
        )


def test_gaps_are_newest_first_and_skip_existing_data():
    slots = expected_slots([session()], "5minute", datetime(2026, 12, 19, tzinfo=IST))
    assert missing_ranges(slots, set(slots[1:70])) == [slots[70:], slots[:1]]

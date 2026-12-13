from __future__ import annotations

import asyncio

import pytest

from backend.market.calendar import get_calendar, normalize_event
from backend.market.envelope import MarketInputError, MarketSourceUnavailable

RAW_EXACT = {
    "id": "a:329588", "eventId": "a:356040005", "time": "2026-12-12T10:30:00Z", "period": "2026-11-01T00:00:00Z",
    "countryCode": "IN", "currency": "INR", "name": "CPI m/m", "importance": "low", "type": "indicator",
    "sector": "prices", "unit": "percent", "multiplier": "none", "digits": 2, "actual": None, "forecast": None,
    "previous": 0.51, "revisedPrevious": None, "revision": 0, "timeMode": "exact",
    "sourceUrl": "https://mospi.gov.in/", "source": "biquote",
}
RAW_DAY = {**RAW_EXACT, "id": "a:2", "time": "2026-12-14T09:00:00Z", "timeMode": "day", "importance": "medium",
           "name": "GDP", "forecast": 0, "countryCode": "US"}


def test_biquote_fields_map_exactly_and_nulls_stay_null() -> None:
    event = normalize_event(RAW_EXACT)
    assert event == {
        "id": "a:329588", "time": "2026-12-12T10:30:00Z", "time_exact": True, "period": "2026-11-01T00:00:00Z",
        "country": "IN", "currency": "INR", "name": "CPI m/m", "importance": "low", "type": "indicator",
        "sector": "prices", "unit": "percent", "multiplier": "none", "digits": 2, "actual": None,
        "forecast": None, "previous": 0.51, "revised_previous": None, "source_url": "https://mospi.gov.in/",
    }
    assert normalize_event(RAW_DAY)["forecast"] == 0  # a real zero is data, not a gap


def test_time_is_date_only_unless_exact() -> None:
    assert normalize_event(RAW_EXACT)["time"] == "2026-12-12T10:30:00Z"
    day = normalize_event(RAW_DAY)
    assert day["time"] == "2026-12-14" and day["time_exact"] is False


def test_get_calendar_filters_and_passes_query(deps, fake_biquote) -> None:
    fake_biquote.events_payload = [
        {**RAW_EXACT, "id": "e1", "importance": "high"}, RAW_DAY,
        {**RAW_DAY, "id": "e3", "importance": "low"}, {**RAW_DAY, "id": "e4", "countryCode": "JP"},
    ]
    result = asyncio.run(get_calendar(deps, "2026-12-12", "2026-12-18"))
    assert [e["id"] for e in result.data] == ["e1", "a:2"]  # low importance and JP dropped, sorted by time
    assert fake_biquote.params[0] == {"from": "2026-12-12", "to": "2026-12-18", "countries": "IN,US"}  # no importance: biquote rejects lists
    assert result.source == "biquote"


def test_calendar_validates_input_and_reports_outage(deps, fake_biquote) -> None:
    with pytest.raises(MarketInputError):
        asyncio.run(get_calendar(deps, "2026-12-20", "2026-12-12"))
    with pytest.raises(MarketInputError):
        asyncio.run(get_calendar(deps, "2026-09-01", "2026-12-12"))  # 102 days > 90
    with pytest.raises(MarketInputError):
        asyncio.run(get_calendar(deps, "2026-12-12", "2026-12-13", importance="urgent"))
    fake_biquote.fail = True
    with pytest.raises(MarketSourceUnavailable):
        asyncio.run(get_calendar(deps, "2026-12-12", "2026-12-13"))


def test_default_range_is_yesterday_to_a_week_ahead_in_ist(deps, fake_biquote) -> None:
    from datetime import datetime, timedelta, timezone

    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    asyncio.run(get_calendar(deps, None, None))
    params = fake_biquote.params[0]
    assert params["from"] == (today - timedelta(days=1)).isoformat()
    assert params["to"] == (today + timedelta(days=7)).isoformat()
    assert "importance" not in params
    asyncio.run(get_calendar(deps, "2026-09-01", "2026-11-30"))  # exactly 90 days is allowed


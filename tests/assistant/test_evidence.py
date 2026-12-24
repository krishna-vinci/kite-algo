from datetime import datetime, timezone

import pytest

from backend.assistant.evidence import breadth_card, events_card


def _env(data, source, *, as_of="2026-12-20T04:42:00Z", stale=False, warnings=()):
    return {
        "data": data,
        "as_of": as_of,
        "source": source,
        "stale": stale,
        "warnings": list(warnings),
    }


def _movers(stocks, index="NIFTY 50", period="1D"):
    return {"index": index, "period": period, "stocks": stocks}


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _assert_card_shape(card):
    assert set(card) == {"title", "as_of", "source", "warnings", "rows", "summary"}
    assert isinstance(card["title"], str)
    assert isinstance(card["as_of"], str)
    assert isinstance(card["source"], str)
    assert isinstance(card["summary"], str)
    assert isinstance(card["warnings"], list)
    assert all(isinstance(warning, str) for warning in card["warnings"])
    assert all(
        isinstance(row, dict)
        and set(row) == {"label", "value"}
        and isinstance(row["label"], str)
        and isinstance(row["value"], str)
        for row in card["rows"]
    )


def test_breadth_nifty_counts_priced_partial_and_ist_summary():
    stocks = [{"symbol": f"U{i}", "change_pct": 1.0} for i in range(32)]
    stocks += [{"symbol": f"D{i}", "change_pct": -1.0} for i in range(15)]
    stocks += [
        {"symbol": "F0", "change_pct": 0.0},
        {"symbol": "M0", "change_pct": None},
        {"symbol": "M1", "change_pct": float("nan")},
    ]
    envelope = _env(_movers(stocks), "derived", warnings=["upstream note"])
    card = breadth_card("NIFTY", envelope)

    _assert_card_shape(card)
    assert card["title"] == "NIFTY 50 breadth"
    assert card["as_of"] == "2026-12-20T04:42:00Z"
    assert card["source"] == "derived"
    rows = _rows(card)
    assert rows["Period"] == "1D"
    assert rows["Baseline"] == "Previous close"
    assert rows["Advancing"] == "32"
    assert rows["Declining"] == "15"
    assert rows["Unchanged"] == "1"
    assert rows["Priced"] == "48/50"
    assert rows["Unpriced"] == "2"
    assert "upstream note" in card["warnings"]
    assert any("lack a usable price change" in warning for warning in card["warnings"])
    assert not any("Expected 50" in warning for warning in card["warnings"])
    assert (
        "32 of 48 priced NIFTY 50 constituents advanced from the previous close"
        in card["summary"]
    )
    assert "15 declined, 1 unchanged, 2 unpriced" in card["summary"]
    assert "2026-12-20 10:12 IST" in card["summary"]
    assert envelope["warnings"] == ["upstream note"]


def test_breadth_banknifty_changed_count_stale_and_stored_fallback():
    stocks = [
        {"symbol": "HDFCBANK", "change_pct": 1.2},
        {"symbol": "ICICIBANK", "change_pct": -0.4},
        {"symbol": "SBIN", "change_pct": 0.0},
    ]
    envelope = _env(
        _movers(stocks, index="NIFTY BANK", period="1W"),
        "derived",
        stale=True,
        warnings=["live stock quotes unavailable; using last stored prices"],
    )
    card = breadth_card("BANKNIFTY", envelope)

    _assert_card_shape(card)
    assert card["title"] == "BANKNIFTY breadth"
    rows = _rows(card)
    assert rows["Baseline"] == "1W start close"
    assert rows["Prices"] == "Stored fallback"
    assert rows["Priced"] == "3/3"
    warnings = " ".join(card["warnings"]).lower()
    assert "stale" in warnings
    assert "expected 14 constituents for banknifty; received 3" in warnings
    assert "last stored prices" in warnings
    assert "1W start close" in card["summary"]
    assert "Stored fallback prices used." in card["summary"]
    assert "Source is stale." in card["summary"]


def test_breadth_rejects_bad_scope_or_mismatched_index():
    envelope = _env(_movers([], index="NIFTY BANK"), "derived")
    with pytest.raises(ValueError, match="unsupported breadth scope"):
        breadth_card("FINNIFTY", envelope)
    with pytest.raises(ValueError, match="does not match envelope index"):
        breadth_card("NIFTY", envelope)
    with pytest.raises(ValueError, match="missing data.stocks"):
        breadth_card("NIFTY", _env({}, "derived"))


def test_events_filters_india_upcoming_exact_and_date_only_in_ist():
    data = [
        {
            "id": "e1",
            "name": "RBI policy",
            "country": "IN",
            "time_exact": True,
            "time": "2026-12-20T18:45:00Z",
        },
        {
            "id": "e1",
            "name": "RBI duplicate",
            "country": "IN",
            "time_exact": True,
            "time": "2026-12-21T01:00:00+05:30",
        },
        {
            "id": "e2",
            "name": "Past event",
            "country": "IN",
            "time_exact": True,
            "time": "2026-12-20T18:00:00Z",
        },
        {
            "id": "e3",
            "name": "US event",
            "country": "US",
            "time_exact": True,
            "time": "2026-12-20T19:00:00Z",
        },
        {
            "id": "e4",
            "name": "Result date",
            "country": "IN",
            "time_exact": False,
            "time": "2026-12-21",
        },
        {
            "id": "e5",
            "name": "Yesterday date",
            "country": "IN",
            "time_exact": False,
            "time": "2026-12-20",
        },
        {
            "id": "e6",
            "name": "GDP release",
            "country": "IN",
            "time_exact": False,
            "time": "2026-12-22",
        },
        {
            "id": "e7",
            "name": "Market open",
            "country": "IN",
            "time_exact": True,
            "time": "2026-12-21T05:00:00+05:30",
        },
        {
            "id": "e8",
            "name": "Bad exact",
            "country": "IN",
            "time_exact": True,
            "time": "2026-12-21",
        },
        {
            "id": "e9",
            "name": "Bad date",
            "country": "IN",
            "time_exact": False,
            "time": "bad",
        },
    ]
    envelope = _env(
        data,
        "biquote",
        as_of="2026-12-20T18:29:00Z",
        warnings=["calendar upstream"],
    )
    now = datetime(2026, 12, 20, 18, 30, tzinfo=timezone.utc)  # 00:00 IST on 21 Dec
    card = events_card(envelope, now)

    _assert_card_shape(card)
    assert card["title"] == "India economic events (IST)"
    assert card["as_of"] == "2026-12-20T18:29:00Z"
    assert card["source"] == "biquote"
    assert card["rows"] == [
        {"label": "RBI policy", "value": "2026-12-21 00:15 IST"},
        {"label": "Market open", "value": "2026-12-21 05:00 IST"},
        {"label": "Result date", "value": "2026-12-21 - Time unavailable"},
        {"label": "GDP release", "value": "2026-12-22 - Time unavailable"},
    ]
    warnings = " ".join(card["warnings"])
    assert "calendar upstream" in warnings
    assert "Ignored 2 invalid calendar entries." in warnings
    assert "Ignored 1 duplicate calendar event." in warnings
    assert card["summary"] == (
        "2 exact upcoming India events; 2 date-only India events (time unavailable). "
        "Next: RBI policy at 2026-12-21 00:15 IST."
    )


def test_events_empty_stale_and_naive_now_is_ist():
    card = events_card(_env([], "biquote", stale=True), datetime(2026, 12, 21, 0, 0))

    _assert_card_shape(card)
    assert card["rows"] == []
    assert any("stale" in warning.lower() for warning in card["warnings"])
    assert card["summary"].startswith(
        "No exact upcoming or date-only India economic events."
    )
    assert card["summary"].endswith("Calendar source is stale.")

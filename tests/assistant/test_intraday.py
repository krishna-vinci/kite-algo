import json
from datetime import datetime, timedelta

import pytest

from backend.assistant import intraday
from backend.market.market_hours import IST

OPEN = datetime(2026, 1, 6, 9, 15, tzinfo=IST)
CLOSE = datetime(2026, 1, 6, 15, 30, tzinfo=IST)


@pytest.fixture
def data(monkeypatch):
    """A rises, B falls and C is flat, one point a minute from 1000."""
    slopes = {intraday.INDEX: 1, "A": 1, "B": -1, "C": 0}
    value = dict(
        opens=OPEN,
        closes=CLOSE,
        members=[
            dict(symbol="A", sector="BANK", weight_pct=50),
            dict(symbol="B", sector="IT", weight_pct=30),
            dict(symbol="C", sector="BANK", weight_pct=20),
        ],
        previous={intraday.INDEX: 1000, "A": 1000, "B": 1000, "C": 1000},
        prices={
            name: {m: 1000 + slope * m for m in range(1, 376)}
            for name, slope in slopes.items()
        },
    )
    monkeypatch.setattr(intraday, "_load", lambda db, now: value)
    return value


def run(now=CLOSE, **recipe):
    return intraday.run(None, {"windows": [60], **recipe}, now)


def values(result):
    return {r["label"]: r["value"] for r in result["card"]["rows"]}


def column(result, name):
    table = result["card"]["table"]
    i = table["columns"].index(name)
    return {r[0]: r[i] for r in table["rows"]}


def test_motion_separates_travel_from_net_and_uses_the_preceding_window():
    move = intraday.motion({0: 100, 1: 110, 2: 100, 3: 110, 4: 100}, 4, [2])[0]
    assert move["return_pct"] == move["prior_pct"] == 0
    assert move["travel_pct"] == 20
    gap = intraday.motion({0: 100, 2: 100, 4: 101}, 4, [2])[0]
    assert gap["return_pct"] == 1 and gap["travel_pct"] is None


def test_closed_session_breadth_and_cohort(data):
    result = run(CLOSE + timedelta(hours=3))
    card = result["card"]
    assert card["as_of"] == "2026-01-06T15:30:00+05:30"
    assert "14:30 to 15:30 IST" in result["summary"]
    assert "1 of 3 NIFTY 50 stocks rose, 1 fell and 1 were unchanged" in result["summary"]
    assert "not live" in card["warnings"][0]
    assert [m["symbol"] for m in result["cohort"]] == ["A", "C", "B"]
    assert result["cohort"][0]["return_pct"] == pytest.approx(60 / 1315 * 100)
    assert result["cohort"][0]["day_pct"] == pytest.approx(37.5)
    assert all(len(r) == len(card["table"]["columns"]) for r in card["table"]["rows"])
    json.dumps(result, allow_nan=False)


def test_contributions_use_window_start_weights(data):
    result = run()
    # Weights drift with price from the previous close to minute 315.
    basket = 50 * 1.315 + 30 * 0.685 + 20
    points = column(result, "Est. points")
    up, down = 1315 * 50 * 0.06 / basket, -1315 * 30 * 0.06 / basket
    assert points["A"] == pytest.approx(up, abs=0.01)
    assert points["C"] == 0
    assert column(result, "Weight %")["A"] == pytest.approx(6575 / basket, abs=0.01)
    assert column(result, "Sector") == {"A": "BANK", "B": "IT", "C": "BANK"}
    assert values(result)["Estimated points, 60m"] == (
        f"{up:+.2f} positive, {down:+.2f} negative, {up + down:+.2f} net from 3 of 3 stocks, "
        f"100.0% of index weight; NIFTY 50 actual +60.00, residual {60 - up - down:+.2f}"
    )

    for member in data["members"]:
        member["weight_pct"] = None
    result = run()
    assert set(column(result, "Est. points").values()) == {None}
    assert "Estimated points, 60m" not in values(result)
    assert any("omitted" in w for w in result["card"]["warnings"])


def test_sector_points_show_cancellation_and_bound_the_list():
    points = {"A": 5, "B": -5, "C": 1, **{f"X{i}": 0.1 for i in range(6)}}
    sectors = {"A": "BANK", "B": "BANK", "C": None, **{f"X{i}": f"S{i}" for i in range(6)}}
    line = intraday._sector_points(sectors, points)
    assert line.startswith(
        "BANK +0.00 (+5.00 / -5.00); Unclassified +1.00 (+1.00 / +0.00); "
    )
    assert line.endswith("; 2 others +0.20")


def test_partial_basket_is_explicit_and_has_no_residual(data):
    for minute in range(360, 376):
        del data["prices"]["C"][minute]
    result = run()
    assert "1 of 2 priced NIFTY 50 stocks rose, 1 fell" in result["summary"]
    assert "1 of 3 could not be priced" in result["summary"]
    assert [m["symbol"] for m in result["cohort"]] == ["A", "B"]
    assert any("Partial" in w and "C" in w for w in result["card"]["warnings"])
    assert "2 of 3 priced" in values(result)["Breadth, 60m"]
    estimate = values(result)["Estimated points, 60m"]
    assert "2 of 3 stocks" in estimate and "residual" not in estimate
    assert not any(label.startswith("Sector") for label in values(result))


def test_incomplete_weights_use_index_growth_as_denominator(data):
    del data["prices"]["C"][315]
    # One member's start price is missing at the primary endpoint, so minute 374 is used.
    assert run()["card"]["as_of"] == "2026-01-06T15:29:00+05:30"
    weights = intraday._weights(data["members"], data["previous"], data["prices"], 315)
    assert weights == {
        "A": pytest.approx(50 * 1.315 / 1.315),
        "B": pytest.approx(30 * 0.685 / 1.315),
    }


def test_split_like_gap_drops_the_daily_basis_only(data):
    data["previous"]["A"] = 2000
    result = run()
    first = result["cohort"][0]
    assert first["symbol"] == "A" and first["day_pct"] is None
    assert first["return_pct"] == pytest.approx(60 / 1315 * 100)
    assert column(result, "Est. points")["A"] is None
    assert "residual" not in values(result)["Estimated points, 60m"]
    assert any("corporate action" in w for w in result["card"]["warnings"])


def test_sector_and_direction_only_narrow_the_cohort(data):
    result = run(sector="BANK", direction="gainers")
    assert [m["symbol"] for m in result["cohort"]] == ["A"]
    assert "1 of 2" in result["summary"]
    assert run(sector="BANK", direction="losers")["cohort"] == []


def test_open_session_uses_the_newest_synchronized_minute(data):
    del data["prices"]["B"][105]
    result = run(OPEN + timedelta(minutes=105, seconds=20), windows=[60, 15, 120])
    assert result["card"]["as_of"] == "2026-01-06T10:59:00+05:30"
    assert not any("closed" in w for w in result["card"]["warnings"])
    assert any("120m" in w for w in result["card"]["warnings"])
    assert result["card"]["table"]["columns"][-1] == "15m %"


def test_gaps_fail_instead_of_falling_back(data):
    with pytest.raises(ValueError, match="too few for a 60-minute"):
        run(OPEN + timedelta(minutes=60))
    data["previous"].pop("A")
    assert run()["cohort"][0]["day_pct"] is None
    for minute in range(360, 376):
        del data["prices"]["B"][minute]
        del data["prices"]["C"][minute]
    with pytest.raises(ValueError, match="2 of 3 stocks: B, C"):
        run()
    with pytest.raises(ValueError, match="1 of 2 stocks: C"):
        run(sector="BANK")
    data["prices"][intraday.INDEX].clear()
    with pytest.raises(ValueError, match="Current NIFTY 50 minute prices"):
        run()


@pytest.mark.parametrize(
    "recipe", [{"windows": []}, {"windows": [0]}, {"windows": ["60"]}, {"direction": "up"}]
)
def test_invalid_recipe(data, recipe):
    with pytest.raises(ValueError):
        run(**recipe)

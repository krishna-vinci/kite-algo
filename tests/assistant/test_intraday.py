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


def test_question_fills_missing_minutes_once_without_recording(data, monkeypatch):
    import asyncio
    from contextlib import nullcontext
    from copy import deepcopy

    from uuid import uuid4

    from backend.assistant import analysis, minute_history, service, store
    from backend.assistant.analysis_parser import parse_question
    from backend.assistant.router import Message

    data["tokens"] = {s: i for i, s in enumerate(data["prices"], 1)}
    data["prices"] = {s: {} for s in data["prices"]}
    monkeypatch.setattr(intraday, "_load", lambda db, now: deepcopy(data))
    monkeypatch.setattr(minute_history, "_cache", {})
    calls = []
    now = OPEN + timedelta(minutes=65, seconds=20)
    message = Message(message_id=uuid4(), thread_id=uuid4(), scope="NIFTY",
                      text="In last one hour how much stocks gained in nifty 50?")
    recipe = analysis.validate(parse_question(message.text))
    monkeypatch.setattr(store, "now", lambda: now)
    monkeypatch.setattr(minute_history, "monotonic", lambda: 0)

    class Reader:
        async def fetch_raw_records(self, token, interval, start, end):
            calls.append((token, interval, start, end))
            await asyncio.sleep(0)
            # Up in the last hour despite trading below yesterday's close.
            slope = {1: 1, 2: 1, 3: -1, 4: 0}[token]
            return [
                dict(date=OPEN + timedelta(minutes=m), close=900 + m * slope)
                for m in range(66)
            ]

    monkeypatch.setattr(minute_history, "_reader", lambda factory: Reader())

    async def ask():
        return await service.answer(message, [], None, nullcontext, "app:test")

    async def check():
        stored = await analysis.evaluate(nullcontext, recipe, now)
        assert stored["matched"] is None and not calls
        a, b = await asyncio.gather(ask(), ask())
        assert a == b and "1 of 3 NIFTY 50 stocks rose" in a["answer"]
        assert a["card"]["as_of"] == "2026-01-06T10:20:00+05:30"
        assert "Kite" in a["card"]["source"]
        assert column(a, "60m %")["A"] == round(60 / 904 * 100, 2)
        assert column(a, "Day %")["A"] < 0
        assert len(calls) == 4
        assert all(item[1:] == ("minute", OPEN, OPEN + timedelta(minutes=65, seconds=-1)) for item in calls)
        assert not any(data["prices"].values())
        assert (await analysis.evaluate(nullcontext, recipe, now))["matched"] is None
        monkeypatch.setattr(minute_history, "monotonic", lambda: 91)
        assert await ask() == a and len(calls) == 8

    asyncio.run(check())


def test_interactive_respects_local_closes_and_reports_outages(data, monkeypatch):
    import asyncio
    from contextlib import nullcontext
    from backend.assistant import analysis, minute_history

    data["tokens"] = {s: i for i, s in enumerate(data["prices"], 1)}
    monkeypatch.setattr(minute_history, "_cache", {})
    calls = []

    class Reader:
        async def fetch_raw_records(self, token, interval, start, end):
            calls.append(token)
            raise RuntimeError("private upstream failure")

    monkeypatch.setattr(minute_history, "_reader", lambda factory: Reader())

    def ask():
        return asyncio.run(analysis.evaluate(
            nullcontext, dict(analysis="movement", windows=[60]), CLOSE, interactive=True
        ))

    assert ask()["card"]["source"] == "Stored NSE minute candles"
    assert not calls
    data["prices"]["A"].clear()
    partial = ask()
    assert calls == [2] and "1 of 3 could not be priced" in partial["summary"]
    data["prices"][intraday.INDEX].clear()
    blocked = ask()
    assert blocked["matched"] is None
    assert "missing" in blocked["summary"] and "private" not in blocked["summary"]


def test_history_excludes_unfinished_invalid_and_conflicting_bars():
    from backend.assistant.minute_history import _closes

    rows = [
        dict(date=OPEN.replace(tzinfo=None), close=101),
        dict(date=OPEN + timedelta(minutes=1), close=102),
        dict(date=OPEN + timedelta(minutes=1), close=103),
        dict(date=OPEN + timedelta(minutes=2), close=float("nan")),
        dict(date=OPEN + timedelta(minutes=2, seconds=5), close=104),
        dict(date=OPEN + timedelta(minutes=3), close=999),
    ]
    assert _closes(rows, OPEN, {1, 2, 3}) == {1: 101}


def test_lagged_kite_bars_use_an_exact_hour_and_disclose_cutoff(data, monkeypatch):
    import asyncio
    from contextlib import nullcontext
    from backend.assistant import minute_history

    data["tokens"] = {s: i for i, s in enumerate(data["prices"], 1)}
    data["prices"] = {s: {} for s in data["prices"]}
    monkeypatch.setattr(minute_history, "_cache", {})

    class Reader:
        async def fetch_raw_records(self, token, interval, start, end):
            # The last available bar starts at 10:18 and closes at 10:19.
            return [
                dict(date=OPEN + timedelta(minutes=m), close=1000 + m)
                for m in range(64) if OPEN + timedelta(minutes=m) >= start
            ]

    monkeypatch.setattr(minute_history, "_reader", lambda factory: Reader())
    result = asyncio.run(intraday.interactive(
        nullcontext, {"windows": [60]}, OPEN + timedelta(minutes=65)
    ))
    assert "09:19 to 10:19 IST" in result["summary"]
    assert any("Newer prices were incomplete" in w for w in result["card"]["warnings"])
    assert column(result, "60m %")["A"] == round(60 / 1003 * 100, 2)

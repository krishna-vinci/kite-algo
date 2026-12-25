import json
from datetime import datetime, timedelta
from math import hypot, log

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


def test_motion_agrees_with_the_moves_shown_beside_it(data):
    # Exact moves differ (0.12485% after 0.12%), but both show as 0.12.
    tie = {1: 1000, 2: 1000.60, 3: 1001.20, 4: 1001.80, 5: 1002.45}
    move = intraday.motion(tie, 5, [2])[0]
    assert move["return_pct"] > move["prior_pct"]
    data["prices"]["A"] = tie
    data["prices"]["B"] = {1: 1000, 2: 999.40, 3: 998.80, 4: 998.20, 5: 997.60}
    result = run(OPEN + timedelta(minutes=5), windows=[2])
    shown, before = column(result, "2m %"), column(result, "Preceding 2m %")
    assert (shown["A"], shown["B"]) == (before["A"], before["B"]) == (0.12, -0.12)
    motions = column(result, "Motion")
    assert (motions["A"], motions["B"]) == ("rising steadily", "falling steadily")


@pytest.mark.parametrize(
    "now, prior, state",
    [
        # One hundredth apart is visible, so it still counts.
        (0.13, 0.12, "rising faster"),
        (0.12, 0.13, "slowing up"),
        (-0.13, -0.12, "falling faster"),
        (-0.12, -0.13, "slowing down"),
        # Moves that show as 0.0 keep their exact direction.
        (0.002, -0.001, "reversed up"),
        (-0.002, 0.001, "reversed down"),
        (0.002, 0, "started rising"),
        (0.002, 0.001, "rising steadily"),
        (0, 0.001, "unchanged"),
    ],
)
def test_only_speed_is_compared_at_the_shown_precision(now, prior, state):
    assert intraday._state(now, prior) == state


def test_efficiency_separates_a_trend_from_noise_with_the_same_net_move():
    def pace(*closes):
        prices = dict(enumerate(closes, 1))
        end, window = len(closes), (len(closes) - 1) // 2
        return intraday._pace(prices, end, intraday.motion(prices, end, [window])[0])

    # Flat, then +2 directly; and +2 after wandering 6.
    assert pace(100, 100, 100, 101, 102) == (0, 2, 100)
    assert pace(100, 100, 100, 104, 102) == (0, 6, 33.33)
    # Direction does not matter, and a quieter window is negative.
    assert pace(100, 104, 100, 99, 98) == (8, -6, 100)
    # A round trip travelled; a still price did not.
    assert pace(100, 100, 100, 101, 100) == (0, 2, 0)
    assert pace(100, 101, 100, 100, 100) == (2, -2, None)
    # Each window is measured from its own first price.
    assert pace(100, 150, 200, 250, 300) == (100, -50, 100)


def test_travel_columns_are_appended_and_counted(data):
    result = run(windows=[60, 15])
    columns = result["card"]["table"]["columns"]
    assert columns[2:7] == ["60m %", "Day %", "Preceding 60m %", "Travel %", "Motion"]
    assert columns[9:13] == ["15m %", "Prior travel %", "Travel change pp", "Efficiency %"]
    # A and B move one point a minute, from a higher and a lower price than before.
    assert column(result, "Prior travel %") == {
        "A": round(60 / 1255 * 100, 2), "B": round(60 / 745 * 100, 2), "C": 0,
    }
    assert column(result, "Travel change pp") == {
        "A": round((60 / 1315 - 60 / 1255) * 100, 2),
        "B": round((60 / 685 - 60 / 745) * 100, 2),
        "C": 0,
    }
    assert column(result, "Efficiency %") == {"A": 100, "B": 100, "C": None}
    row = "1 rose, 1 fell, 1 unchanged to 2 decimals (3 of 3 stocks comparable)"
    assert values(result)["Travel vs preceding 60m"] == row
    # The row describes every selected stock, not only the listed direction.
    assert values(run(direction="gainers"))["Travel vs preceding 60m"] == row
    assert "past prices only" in values(result)["Travel and efficiency"]
    json.dumps(result, allow_nan=False)


def test_travel_never_bridges_a_missing_minute(data):
    del data["prices"]["A"][280]  # inside the preceding window only
    del data["prices"]["B"][340]  # inside the latest window only
    result = run()
    assert column(result, "Prior travel %") == {"A": None, "B": round(60 / 745 * 100, 2), "C": 0}
    assert column(result, "Travel change pp") == {"A": None, "B": None, "C": 0}
    assert column(result, "Efficiency %") == {"A": 100, "B": None, "C": None}
    # Returns need only the two ends, so they are unaffected.
    assert None not in column(result, "Preceding 60m %").values()
    assert values(result)["Travel vs preceding 60m"] == (
        "0 rose, 0 fell, 1 unchanged to 2 decimals (1 of 3 stocks comparable, 2 missing minutes)"
    )
    del data["prices"]["C"][280]
    assert values(run())["Travel vs preceding 60m"] == (
        "unavailable, 0 of 3 stocks have every minute of both windows"
    )


def test_travel_comparison_needs_two_windows_of_the_same_session(data):
    # The first close is one minute after the open, so two hours need 121 minutes.
    early = run(OPEN + timedelta(minutes=120))
    assert column(early, "Efficiency %")["A"] == 100
    for name in ("Prior travel %", "Travel change pp"):
        assert set(column(early, name).values()) == {None}
    assert values(early)["Travel vs preceding 60m"] == (
        "unavailable, two 60m windows need 121 minutes of this session"
    )
    ready = run(OPEN + timedelta(minutes=121))
    assert column(ready, "Prior travel %")["A"] == round(60 / 1001 * 100, 2)
    assert "3 of 3 stocks comparable" in values(ready)["Travel vs preceding 60m"]


def test_volatility_measures_size_and_weighs_large_minutes_more():
    def volatility(*closes):
        return intraday._volatility(dict(enumerate(closes, 1)), len(closes), len(closes) - 1)

    up = 100 * log(1.1)
    assert volatility(100, 110) == volatility(110, 100) == pytest.approx(up)
    assert volatility(100, 110, 100) == pytest.approx(up * 2**0.5)
    assert volatility(100, 100, 100) == 0
    # The same travel in one jump is more volatile than in two steps.
    steps, jump = {1: 100, 2: 101, 3: 102}, {1: 100, 2: 100, 3: 102}
    assert intraday._travel(steps, 3, 2) == intraday._travel(jump, 3, 2)
    assert intraday._volatility(jump, 3, 2) > intraday._volatility(steps, 3, 2)


@pytest.mark.parametrize("bad", [None, 0, -1, float("nan"), float("inf")])
def test_volatility_is_blank_for_an_invalid_or_missing_price(bad):
    assert intraday._volatility({1: 100, 2: bad, 3: 101}, 3, 2) is None
    assert intraday._volatility({1: 100, 3: 101}, 3, 2) is None
    assert intraday._volatility({1: 100, 2: 101}, 2, 2) is None  # before the first close


def test_volatility_columns_match_the_cohort_and_the_count(data):
    result = run(windows=[60, 15])
    assert result["card"]["table"]["columns"][-2:] == ["Volatility %", "Prior volatility %"]

    def expected(slope, start):
        path = [1000 + slope * m for m in range(start, start + 61)]
        return round(100 * hypot(*(log(b / a) for a, b in zip(path, path[1:]))), 2)

    assert column(result, "Volatility %") == {"A": expected(1, 315), "B": expected(-1, 315), "C": 0}
    assert column(result, "Prior volatility %") == {"A": expected(1, 255), "B": expected(-1, 255), "C": 0}
    for name, key in (("Volatility %", "volatility_pct"), ("Prior volatility %", "prior_volatility_pct")):
        assert {m["symbol"]: m[key] for m in result["cohort"]} == column(result, name)
    # B falls and expands; A rises and contracts. The row covers every selected stock.
    row = "1 expanded, 1 contracted, 1 unchanged to 2 decimals (3 of 3 stocks comparable)"
    assert values(result)["Volatility vs preceding 60m"] == row
    assert values(run(direction="gainers"))["Volatility vs preceding 60m"] == row
    meaning = values(result)["Volatility"]
    assert "not annualised" in meaning and "not their direction" in meaning
    json.dumps(result, allow_nan=False)


def test_volatility_needs_every_minute_and_never_looks_ahead(data):
    early = run(OPEN + timedelta(minutes=120))
    assert None not in column(early, "Volatility %").values()
    assert set(column(early, "Prior volatility %").values()) == {None}
    assert values(early)["Volatility vs preceding 60m"] == (
        "unavailable, two 60m windows need 121 minutes of this session"
    )
    ready = run(OPEN + timedelta(minutes=121))
    assert None not in column(ready, "Prior volatility %").values()
    for minute in range(122, 376):
        data["prices"]["A"][minute] = 5000 + minute % 2 * 1000
    assert run(OPEN + timedelta(minutes=121)) == ready

    del data["prices"]["B"][30], data["prices"]["C"][90]
    gaps = run(OPEN + timedelta(minutes=121))
    assert [name for name, v in column(gaps, "Prior volatility %").items() if v is None] == ["B"]
    assert [name for name, v in column(gaps, "Volatility %").items() if v is None] == ["C"]
    assert values(gaps)["Volatility vs preceding 60m"].endswith(
        "(1 of 3 stocks comparable, 2 missing minutes)"
    )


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
        member["factor_date"] = "2026-01-02"
    assert any(
        "previous-close" in w and "Free-float factors dated 2026-01-02." in w
        for w in run()["card"]["warnings"]
    )

    for member in data["members"]:
        member["weight_pct"] = None
    result = run()
    assert not any("factors dated" in w for w in result["card"]["warnings"])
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
    assert result["card"]["table"]["columns"][9:] == [
        "15m %", "Prior travel %", "Travel change pp", "Efficiency %",
        "Volatility %", "Prior volatility %",
    ]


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


def test_interactive_recovers_prior_path_from_history_and_cache(data, monkeypatch):
    import asyncio
    from contextlib import nullcontext
    from copy import deepcopy
    from backend.assistant import minute_history

    expected = run(windows=[15])
    data["tokens"] = {s: i for i, s in enumerate(data["prices"], 1)}
    # The prior interval has both endpoints, but lacks the path between them.
    for minute in range(346, 360):
        del data["prices"]["A"][minute]
    monkeypatch.setattr(intraday, "_load", lambda db, now: deepcopy(data))
    monkeypatch.setattr(minute_history, "_cache", {})
    calls = []

    class Reader:
        async def fetch_raw_records(self, token, interval, start, end):
            calls.append(token)
            return [
                dict(date=OPEN + timedelta(minutes=m - 1), close=1000 + m)
                for m in range(346, 360)
            ]

    monkeypatch.setattr(minute_history, "_reader", lambda factory: Reader())
    for _ in range(2):
        result = asyncio.run(intraday.interactive(nullcontext, {"windows": [15]}, CLOSE))
        for name in ("Prior travel %", "Prior volatility %"):
            assert column(result, name) == column(expected, name)
    assert calls == [data["tokens"]["A"]]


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


@pytest.mark.parametrize("failure,expected", [
    ("session", "No Kite session"),
    ("empty", "returned no bars"),
    ("error", "history request failed"),
    ("timeout", "timed out"),
])
def test_missing_history_has_a_specific_cause(data, monkeypatch, failure, expected):
    import asyncio
    from contextlib import nullcontext
    from unittest.mock import AsyncMock

    from backend.assistant import analysis, minute_history

    data["tokens"] = {s: i for i, s in enumerate(data["prices"], 1)}
    data["prices"][intraday.INDEX].clear()
    monkeypatch.setattr(minute_history, "_cache", {})
    reader = AsyncMock()
    reader.fetch_raw_records.return_value = []
    reader.fetch_raw_records.side_effect = {"error": RuntimeError("private"), "timeout": TimeoutError()}.get(failure)
    monkeypatch.setattr(minute_history, "_reader", lambda _: None if failure == "session" else reader)
    sample = asyncio.run(analysis.evaluate(nullcontext, dict(analysis="movement", windows=[60]), CLOSE, interactive=True))
    assert expected in sample["summary"] and "private" not in sample["summary"]
    assert "Last session checked: 6 Jan 2026 IST" in sample["summary"]

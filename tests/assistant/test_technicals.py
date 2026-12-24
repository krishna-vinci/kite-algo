import copy
import json
import sys
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.assistant import technicals

DAYS = [date(2026, 1, 1) + timedelta(days=i) for i in range(90)]
TODAY = DAYS[-1]
NOW = datetime.combine(TODAY, time(12), timezone.utc)
CLOSED = datetime.combine(TODAY, time(10), timezone.utc)


@pytest.fixture
def market(monkeypatch):
    rows = [
        dict(
            symbol=f"S{i:02d}",
            sector="Banks" if i < 5 else "Other",
            weight_pct=8 if i == 0 else 92 / 49,
            confirmed_at=(NOW - timedelta(days=1)).isoformat(),
        )
        for i in range(50)
    ]
    candles = {
        name: {day: dict(close=price, low=price) for day in DAYS}
        for name, price in [("NIFTY 50", 25000), *((r["symbol"], 100) for r in rows)]
    }
    for name, bars in candles.items():
        bars[TODAY]["close"] = {"NIFTY 50": 25030, "S00": 102}.get(name, 99.95)
    data = dict(sessions=DAYS, members={day: rows for day in DAYS}, candles=candles)
    coverage = SimpleNamespace(days=1, closed=CLOSED)
    db = SimpleNamespace(execute=lambda *args: SimpleNamespace(one=lambda: coverage))
    monkeypatch.setattr(technicals.market_history, "last_completed", lambda db, now: TODAY)
    monkeypatch.setattr(technicals.market_history, "load_history", lambda db, **kwargs: data)
    monkeypatch.setitem(
        sys.modules,
        "backend.assistant.analysis",
        SimpleNamespace(
            select_members=lambda members, sector: [
                m for m in members if sector in (None, m["sector"])
            ]
        ),
    )
    return SimpleNamespace(db=db, data=data, candles=candles, coverage=coverage)


def _table(result):
    table = result["card"]["table"]
    return {row[0]: dict(zip(table["columns"], row)) for row in table["rows"]}


def _rows(result):
    return {row["label"]: row["value"] for row in result["card"]["rows"]}


def test_sector_close_table_points_and_formulas(market):
    formulas = {"twice": "edge * 2", "edge": "close / ema8 - 1", "hot": "rsi14 > 70"}
    result = technicals.run(market.db, dict(sector="Banks", formulas=formulas), NOW)
    json.dumps(result, allow_nan=False)
    card = result["card"]
    assert card["as_of"] == f"{TODAY}T15:30:00+05:30"
    assert card["table"]["columns"] == [
        "Symbol", "Close", "EMA 8", "EMA 16", "EMA 50", "RSI 14",
        "Return % (30)", "Weight %", "Points (30)", "twice", "edge", "hot",
        "EMA alignment",
    ]
    assert [row[0] for row in card["table"]["rows"]] == ["S00", "S01", "S02", "S03", "S04"]
    first = _table(result)["S00"]
    assert first["EMA 8"] == pytest.approx(100 + 4 / 9, abs=1e-4)
    assert (first["Return % (30)"], first["Points (30)"]) == (2, 40)
    assert (first["twice"], first["edge"], first["hot"]) == (0.031, 0.0155, "Yes")
    assert _table(result)["S01"]["hot"] == "No"
    rows = _rows(result)
    assert rows["Stocks"] == "5 of 50"
    assert rows["Return basis"] == f"{DAYS[-31]} to {TODAY} closes"
    assert rows["Above EMA 8"] == rows["Advancing, latest session"] == "1 of 5 known"
    assert rows["NIFTY 50 return, 30 sessions"] == "+0.12%"
    assert rows["Estimated points, 30 sessions"] == "+39.06"
    assert len(card["warnings"]) == 1


def test_factor_dates_cover_only_the_sessions_used(market):
    def warning(**recipe):
        return technicals.run(market.db, recipe, NOW)["card"]["warnings"][0]

    assert "factors" not in warning()  # no date is known
    dates = {day: "2026-01-02" if day < DAYS[-5] else "2026-03-01" for day in DAYS}
    for day, stamp in dates.items():
        market.data["members"][day] = [
            dict(m, factor_date=stamp) for m in market.data["members"][day]
        ]
    assert "Free-float factors dated from 2026-01-02 to 2026-03-01." in warning()
    assert "Free-float factors dated 2026-03-01." in warning(lookback=3)


def test_missing_close_stays_unavailable(market):
    del market.candles["S01"][DAYS[-4]]
    result = technicals.run(market.db, {}, NOW)
    row = _table(result)["S01"]
    assert row["EMA 8"] is row["RSI 14"] is row["Points (30)"] is None
    assert row["Return % (30)"] == -0.05  # both exact endpoints exist
    rows = _rows(result)
    assert rows["Estimated points, 30 sessions"] == "unavailable"
    assert rows["Estimated points, latest session"] != "unavailable"
    assert rows["Above EMA 8"] == "1 of 49 known"
    warnings = " ".join(result["card"]["warnings"])
    assert "28 of 30 sessions" in warnings and "1 of 50 stocks" in warnings


def test_alignment_and_contributors_cover_only_the_selected_stocks(market):
    result = technicals.run(market.db, dict(sector="Banks"), NOW)
    rows = _rows(result)
    assert rows["EMA alignment"] == (
        "1 up (close > EMA 8 > EMA 16 > EMA 50), 4 down (reverse order), 0 mixed; "
        "5 of 5 stocks known"
    )
    assert rows["Positive estimated points, 30 sessions"] == "1 of 5 known: S00 +40.00"
    assert rows["Negative estimated points, 30 sessions"] == (
        "4 of 5 known: S01 -0.23, S02 -0.23, S03 -0.23, S04 -0.23"
    )
    table = _table(result)
    assert (table["S00"]["EMA alignment"], table["S01"]["EMA alignment"]) == ("Up", "Down")


def test_alignment_and_contributors_use_only_known_values(market):
    del market.candles["S01"][DAYS[-4]]
    result = technicals.run(market.db, {}, NOW)
    rows = _rows(result)
    assert rows["EMA alignment"].endswith("48 down (reverse order), 0 mixed; 49 of 50 stocks known")
    assert _table(result)["S01"]["EMA alignment"] is None
    # The total stays unavailable, but known stocks are still named and the list is bounded.
    assert rows["Estimated points, 30 sessions"] == "unavailable"
    negative = rows["Negative estimated points, 30 sessions"]
    assert negative.startswith("48 of 49 known: S02 -0.23, ") and negative.endswith("S06 -0.23, 43 more")

    for day in DAYS[-31:]:
        market.data["members"][day] = [dict(m, weight_pct=None) for m in market.data["members"][day]]
    rows = _rows(technicals.run(market.db, {}, NOW))
    assert rows["Positive estimated points, 30 sessions"] == "unavailable"
    assert rows["Negative estimated points, 30 sessions"] == "unavailable"


def test_contributors_follow_the_requested_lookback(market):
    for day in DAYS[:-5]:
        market.candles["S01"][day]["close"] = 90
    label = "Positive estimated points, {} sessions"
    recipe = dict(sector="Banks")
    longer = _rows(technicals.run(market.db, recipe, NOW))
    assert longer[label.format(30)] == "2 of 5 known: S01 +51.92, S00 +40.00"
    shorter = _rows(technicals.run(market.db, dict(recipe, lookback=3), NOW))
    assert shorter[label.format(3)] == "1 of 5 known: S00 +40.00"


def test_alignment_orders_the_selected_emas_by_period(market):
    def state(close, short, long):
        return technicals._alignment(dict(close=close, ema8=short, ema50=long), [50, 8])

    assert (state(12, 11, 10), state(9, 10, 11)) == ("Up", "Down")
    # Any other order, or a tie at the decimals shown, is mixed.
    assert state(12, 10, 11) == state(10, 11, 9) == state(12, 11, 11.00001) == "Mixed"
    assert state(None, 11, 10) is state(12, 11, None) is None

    chosen = _rows(technicals.run(market.db, dict(emas=[21, 5]), NOW))
    assert "1 up (close > EMA 5 > EMA 21)" in chosen["EMA alignment"]
    # One EMA is already covered by its own row.
    single = technicals.run(market.db, dict(emas=[8]), NOW)
    assert "EMA alignment" not in _rows(single)
    assert "EMA alignment" not in single["card"]["table"]["columns"]


def test_unexplained_jump_never_enters_indicators(market):
    for day in DAYS[:-1]:
        market.candles["S00"][day]["close"] = 204
    del market.candles["S00"][DAYS[-2]]  # a gap must not hide the jump
    row = _table(technicals.run(market.db, {}, NOW))["S00"]
    assert row["Close"] == 102
    assert row["EMA 8"] is row["Return % (30)"] is row["Points (30)"] is None


def test_unverified_membership_calendar_or_sector_is_refused(market):
    with pytest.raises(ValueError, match="No current NIFTY 50 stocks"):
        technicals.run(market.db, dict(sector="Nowhere"), NOW)
    rows = market.data["members"][TODAY]
    for bad in ([], rows[:-1], [dict(rows[0], confirmed_at=None), *rows[1:]]):
        market.data["members"][TODAY] = bad
        with pytest.raises(ValueError, match="membership is not verified"):
            technicals.run(market.db, {}, NOW)
    market.coverage.days = 0
    with pytest.raises(ValueError, match="calendar is incomplete"):
        technicals.run(market.db, {}, NOW)


@pytest.mark.parametrize(
    "recipe",
    [
        None,
        dict(symbol="INFY"),
        dict(sector=5),
        dict(sector=" "),
        dict(emas="8"),
        dict(emas=[8, 8]),
        dict(emas=[True]),
        dict(emas=[201]),
        dict(rsi=1),
        dict(rsi="14"),
        dict(lookback=0),
        dict(lookback=51),
        dict(formulas=[]),
        dict(formulas={"x": "ema20 + 1"}),  # not a requested EMA
        dict(formulas={"x": "volume"}),
        dict(formulas={"x": "close.real"}),
        dict(formulas={"x": "abs(close)"}),
        dict(formulas={"close": "points"}),
        dict(formulas={"a": "b", "b": "a"}),
    ],
)
def test_invalid_recipe_is_refused_before_reading(market, recipe):
    with pytest.raises(ValueError):
        technicals.run(None, recipe, NOW)


ADDED = [
    "Close", "EMA 8", "EMA 16", "EMA 50", "RSI 14", "EMA alignment", "Return % (30)", "Points (30)",
]


def movement(*symbols, as_of=f"{TODAY}T15:30:00+05:30"):
    """The parts of an intraday result this module reads, already filtered and ordered."""
    return dict(
        summary="In the 60 minutes to 15:30 IST, 2 of 50 stocks rose.",
        card=dict(
            title="NIFTY 50 gainers, 60 minutes",
            source="Stored NSE minute candles",
            as_of=as_of,
            rows=[dict(label="Breadth, 60m", value="2 up")],
            warnings=["Intraday note."],
            table=dict(
                columns=["Stock", "60m %", "Day %", "Weight %", "Est. points"],
                rows=[[s, 1.5 - i, 0.2, 2.0, 3.0] for i, s in enumerate(symbols)],
            ),
        ),
        cohort=[dict(symbol=s, return_pct=1.5 - i, day_pct=0.2) for i, s in enumerate(symbols)],
    )


def test_daily_values_join_the_same_stocks_and_keep_the_movement(market):
    moves, daily = movement("S01", "S00"), technicals.run(market.db, {}, NOW)
    before = copy.deepcopy((moves, daily))
    result = technicals.with_daily(moves, daily)
    json.dumps(result, allow_nan=False)
    assert (moves, daily) == before  # inputs are never changed
    card, table = result["card"], result["card"]["table"]
    assert table["columns"] == [*moves["card"]["table"]["columns"], *ADDED]
    assert [row[:5] for row in table["rows"]] == moves["card"]["table"]["rows"]
    assert result["cohort"] == moves["cohort"] and card["as_of"] == moves["card"]["as_of"]
    source = _table(daily)
    for row in table["rows"]:
        assert row[5:] == [source[row[0]][name] for name in ADDED]
    assert table["rows"][1][-3:] == ["Up", 2, 40]
    when = "15:30 IST on 31 Mar 2026"
    assert result["summary"].startswith(moves["summary"])
    assert when in result["summary"] and when in card["source"]
    rows = _rows(result)
    assert "not the intraday move" in rows["Daily columns"]
    assert rows["Daily coverage"] == "2 of 2 listed stocks have that close"
    # Counts for all 50 stocks do not describe the two listed here.
    assert "Advancing, latest session" not in rows and "Stocks" not in rows
    assert card["warnings"][0] == "Intraday note." and len(card["warnings"]) == 2


def test_missing_daily_records_and_values_stay_blank(market):
    del market.candles["S01"][DAYS[-4]]
    daily = technicals.run(market.db, {}, NOW)
    result = technicals.with_daily(movement("NEW", "S01", "S00"), daily)
    new, partial, _ = result["card"]["table"]["rows"]
    assert new[5:] == [None] * len(ADDED)
    assert partial[5] == 99.95 and partial[6] is None
    assert _rows(result)["Daily coverage"] == "2 of 3 listed stocks have that close"
    warnings = " ".join(result["card"]["warnings"])
    assert "No daily record for NEW." in warnings
    assert "Some daily values are unavailable for S01." in warnings
    assert "of 50 stocks" not in warnings
    with pytest.raises(ValueError, match="No daily close is available"):
        technicals.with_daily(movement("NEW"), daily)
    assert technicals.with_daily(movement(), daily)["card"]["table"]["rows"] == []


def test_daily_columns_follow_the_chosen_periods(market):
    recipe = dict(emas=[21], rsi=9, lookback=5)
    result = technicals.with_daily(movement("S00"), technicals.run(market.db, recipe, NOW))
    assert result["card"]["table"]["columns"][5:] == [
        "Close", "EMA 21", "RSI 9", "Return % (5)", "Points (5)",
    ]
    with pytest.raises(ValueError, match="without formulas"):
        daily = technicals.run(market.db, dict(formulas={"x": "close * 2"}), NOW)
        technicals.with_daily(movement("S00"), daily)


@pytest.mark.parametrize(
    "as_of", [f"{TODAY}T15:29:00+05:30", f"{TODAY}T15:30:00", "", None]
)
def test_daily_close_after_the_moves_or_without_a_time_is_refused(market, as_of):
    daily = technicals.run(market.db, {}, NOW)
    with pytest.raises(ValueError, match="at or before|malformed"):
        technicals.with_daily(movement("S00", as_of=as_of), daily)


def test_an_earlier_daily_close_is_used_and_dated(market):
    daily = technicals.run(market.db, {}, NOW)
    later = movement("S00", as_of=f"{TODAY + timedelta(days=1)}T11:00:00+05:30")
    result = technicals.with_daily(later, daily)
    assert result["card"]["as_of"] == later["card"]["as_of"]
    assert "15:30 IST on 31 Mar 2026" in result["summary"]


@pytest.mark.parametrize(
    "damage",
    [
        lambda m, d: d.pop("card"),
        lambda m, d: m.pop("cohort"),
        lambda m, d: m["cohort"].reverse(),
        lambda m, d: m["card"]["table"]["rows"][1].__setitem__(0, "S00"),
        lambda m, d: d["card"]["table"]["rows"].append(d["card"]["table"]["rows"][0]),
        lambda m, d: d["card"]["table"]["rows"][0].pop(),
        lambda m, d: d["card"]["table"]["rows"].append([]),
        lambda m, d: d["card"]["table"]["columns"].__setitem__(2, "Close"),
        lambda m, d: d["card"]["table"]["columns"].__setitem__(1, "Price"),
        lambda m, d: d["card"]["table"]["rows"][0].__setitem__(1, "102"),
        lambda m, d: d["card"]["table"]["rows"][0].__setitem__(1, float("nan")),
        lambda m, d: d["card"]["table"]["rows"][0].__setitem__(-1, "Rising"),
    ],
)
def test_unavailable_or_malformed_results_are_refused(market, damage):
    moves, daily = movement("S00", "S01"), technicals.run(market.db, {}, NOW)
    damage(moves, daily)
    with pytest.raises(ValueError):
        technicals.with_daily(moves, daily)


def test_indicators_and_formulas_handle_missing_numbers():
    values = technicals.indicators([1.0, 2.0, 3.0, 4.0], [2, 5], 2, 3)
    assert values["ema2"] == pytest.approx(3.5)
    assert (values["ema5"], values["rsi2"], values["return_pct"]) == (None, 100, 300)
    assert technicals.indicators([None, 2.0], [], 2, 1)["return_pct"] is None
    formulas = {"ratio": "close / gap", "zero": "close / 0", "up": "close > 1"}
    assert technicals.calculate(formulas, dict(close=2.0, gap=None)) == dict(
        ratio=None, zero=None, up=True
    )

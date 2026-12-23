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


def test_indicators_and_formulas_handle_missing_numbers():
    values = technicals.indicators([1.0, 2.0, 3.0, 4.0], [2, 5], 2, 3)
    assert values["ema2"] == pytest.approx(3.5)
    assert (values["ema5"], values["rsi2"], values["return_pct"]) == (None, 100, 300)
    assert technicals.indicators([None, 2.0], [], 2, 1)["return_pct"] is None
    formulas = {"ratio": "close / gap", "zero": "close / 0", "up": "close > 1"}
    assert technicals.calculate(formulas, dict(close=2.0, gap=None)) == dict(
        ratio=None, zero=None, up=True
    )

from __future__ import annotations

import asyncio

import pytest

from backend.market.movers import compute_movers, get_movers
from backend.market.envelope import MarketInputError

ROWS = [
    {"tradingsymbol": "AAA", "sector": "IT", "index_weight": 50.0, "ltp": 1.0, "close": 1.0, "change_1d": 0.0},
    {"tradingsymbol": "BBB", "sector": "IT", "index_weight": 30.0, "ltp": 1.0, "close": 1.0, "change_1d": 0.0},
    {"tradingsymbol": "CCC", "sector": "Banks", "index_weight": 20.0, "ltp": 50.0, "close": 50.0, "change_1d": 0.0},
]
QUOTES = {
    "AAA": {"ltp": 102.0, "prev_close": 100.0},
    "BBB": {"ltp": 198.0, "prev_close": 200.0},
    "CCC": {"ltp": 50.0, "prev_close": 50.0},
}


def test_points_formula_sectors_breadth_and_residual() -> None:
    data = compute_movers(ROWS, QUOTES, index_prev_close=20000.0, index_ltp=20100.0)
    by = {s["symbol"]: s for s in data["stocks"]}
    assert by["AAA"]["change_pct"] == pytest.approx(2.0)
    assert by["AAA"]["points"] == pytest.approx(20000 * 0.5 * 0.02)  # 200
    assert by["BBB"]["points"] == pytest.approx(-60.0)
    assert by["CCC"]["points"] == pytest.approx(0.0)
    sectors = {s["sector"]: s for s in data["sectors"]}
    assert sectors["IT"]["weight_pct"] == pytest.approx(80.0)
    assert sectors["IT"]["points"] == pytest.approx(140.0)
    assert sectors["Banks"]["points"] == pytest.approx(0.0)
    assert data["breadth"] == {"advancers": 1, "decliners": 1, "unchanged": 1}
    assert data["index_change_points"] == pytest.approx(100.0)
    assert data["residual_points"] == pytest.approx(100.0 - 140.0)
    assert [s["symbol"] for s in data["stocks"]][0] == "AAA"  # biggest contributor first


def test_missing_weight_or_price_is_excluded_not_zeroed() -> None:
    rows = [*ROWS, {"tradingsymbol": "DDD", "sector": None, "index_weight": None, "ltp": None, "close": None, "change_1d": None}]
    data = compute_movers(rows, QUOTES, 20000.0, 20100.0)
    ddd = next(s for s in data["stocks"] if s["symbol"] == "DDD")
    assert ddd["points"] is None and ddd["sector"] == "Unclassified"
    assert data["breadth"]["advancers"] + data["breadth"]["decliners"] + data["breadth"]["unchanged"] == 3


def test_get_movers_uses_live_quotes_then_table_prices(deps, fake_kite) -> None:
    async def constituents(_source_list):
        return ROWS, []

    deps.constituents = constituents
    fake_kite.stocks = {s: {"ltp": q["ltp"], "prev_close": q["prev_close"]} for s, q in QUOTES.items()}
    result = asyncio.run(get_movers(deps, "NIFTY 50"))
    assert result.source == "derived" and result.data["index"] == "NIFTY 50"
    assert result.data["stocks"][0]["points"] == pytest.approx(200.0)

    fake_kite.stocks = {}  # no live equity quotes: stored table prices (ltp == close) -> no change
    deps.cache._memory._items.clear()
    result = asyncio.run(get_movers(deps, "NIFTY 50"))
    assert all(s["points"] == pytest.approx(0.0) for s in result.data["stocks"])


def test_get_movers_rejects_unknown_index(deps) -> None:
    with pytest.raises(MarketInputError):
        asyncio.run(get_movers(deps, "NIFTY IT"))


# --- period views (1W / 1M / 1Y) ---------------------------------------------------------

from datetime import date, datetime, timedelta  # noqa: E402

from backend.market.candles import IST  # noqa: E402
from backend.market.movers import WEIGHTS_WARNING, close_on_or_before  # noqa: E402


def _bars(closes_by_day: dict[date, float]) -> list[dict]:
    return [
        {"t": f"{d.isoformat()}T00:00:00+05:30", "o": c, "h": c, "l": c, "c": c, "v": 0}
        for d, c in sorted(closes_by_day.items())
    ]


def test_start_close_uses_the_last_session_on_or_before_the_target() -> None:
    fri, mon = date(2026, 12, 4), date(2026, 12, 7)
    bars = _bars({date(2026, 12, 3): 1.0, fri: 2.0, mon: 3.0})
    assert close_on_or_before(bars, date(2026, 12, 6)) == (fri, 2.0)  # Sunday -> Friday
    assert close_on_or_before(bars, date(2026, 12, 5)) == (fri, 2.0)  # Saturday -> Friday
    assert close_on_or_before(bars, mon) == (mon, 3.0)
    assert close_on_or_before(bars, date(2026, 12, 1)) is None  # history starts later


def _period_setup(deps, fake_kite, days: int = 7):
    today = datetime.now(IST).date()
    target = today - timedelta(days=days)
    start = target - timedelta(days=1)  # pretend the target date was a holiday
    past, recent = start - timedelta(days=3), today

    async def constituents(_source_list):
        return ROWS, []

    deps.constituents = constituents
    fake_kite.index["NIFTY 50"] = {"ltp": 21000.0, "prev_close": 20900.0}
    fake_kite.stocks = {s: {"ltp": q["ltp"], "prev_close": q["prev_close"]} for s, q in QUOTES.items()}
    fake_kite.bars_by_symbol = {
        "NIFTY 50": _bars({past: 19000.0, start: 20000.0, recent: 21000.0}),
        "NSE:AAA": _bars({past: 90.0, start: 100.0, recent: 102.0}),
        "NSE:BBB": _bars({past: 190.0, start: 200.0, recent: 198.0}),
        "NSE:CCC": [],  # no history at all
    }
    return start


def test_period_points_use_start_close_and_todays_weights(deps, fake_kite) -> None:
    start = _period_setup(deps, fake_kite)
    result = asyncio.run(get_movers(deps, "NIFTY 50", "1W"))
    data = result.data
    assert data["period"] == "1W" and data["period_start"] == start.isoformat()
    assert data["index_start_close"] == 20000.0
    by = {s["symbol"]: s for s in data["stocks"]}
    assert by["AAA"]["change_pct"] == pytest.approx(2.0)  # 102 / 100
    assert by["AAA"]["points"] == pytest.approx(20000 * 0.5 * 0.02)
    assert by["BBB"]["change_pct"] == pytest.approx(-1.0)
    assert by["BBB"]["points"] == pytest.approx(-60.0)
    assert data["index_change_points"] == pytest.approx(1000.0)
    assert data["residual_points"] == pytest.approx(1000.0 - 140.0)
    assert WEIGHTS_WARNING in result.warnings


def test_period_stock_without_history_is_excluded_not_zeroed(deps, fake_kite) -> None:
    _period_setup(deps, fake_kite, 30)
    result = asyncio.run(get_movers(deps, "NIFTY 50", "1M"))
    ccc = next(s for s in result.data["stocks"] if s["symbol"] == "CCC")
    assert ccc["points"] is None and ccc["change_pct"] is None
    assert any("1 constituent(s) lack" in w for w in result.warnings)
    assert result.data["breadth"] == {"advancers": 1, "decliners": 1, "unchanged": 0}


def test_period_history_never_uses_quotes_and_is_cached(deps, fake_kite) -> None:
    _period_setup(deps, fake_kite, 30)
    asyncio.run(get_movers(deps, "NIFTY 50", "1W"))
    history_calls = [c for c in fake_kite.calls if c.startswith("history:")]
    assert len(history_calls) == 4 and all(c.endswith(":1D") for c in history_calls)
    asyncio.run(get_movers(deps, "NIFTY 50", "1M"))  # other period: daily history is reused
    assert len([c for c in fake_kite.calls if c.startswith("history:")]) == 4


def test_period_validation_and_default_unchanged(deps, fake_kite) -> None:
    with pytest.raises(MarketInputError):
        asyncio.run(get_movers(deps, "NIFTY 50", "5Y"))
    _period_setup(deps, fake_kite)
    one_day = asyncio.run(get_movers(deps, "NIFTY 50"))
    assert one_day.data["period"] == "1D" and one_day.data["period_start"] is None
    assert one_day.data["stocks"][0]["points"] == pytest.approx(200.0 * 20900 / 20000)


def test_opening_weights_do_not_drift_with_the_move_or_missing_quotes():
    rows = [dict(tradingsymbol=s, baseline_ff_factor=1) for s in ("A", "B")]
    quotes = {"A": {"ltp": 120, "prev_close": 100}, "B": {"ltp": 100, "prev_close": 100}}
    data = compute_movers(rows, quotes, 1000, 1100, strict_prev=True)
    assert data["stocks"][0]["weight_pct"] == 50
    assert data["stocks"][0]["points"] == pytest.approx(100)
    rows[0]["needs_weight_review"] = True
    assert all(s["points"] is None for s in compute_movers(rows, quotes, 1000, 1100)["stocks"])
    rows[0]["needs_weight_review"] = False
    del quotes["B"]
    data = compute_movers(rows, quotes, 1000, 1100)
    assert data["breadth"]["advancers"] == 1
    assert all(s["weight_pct"] is None and s["points"] is None for s in data["stocks"])

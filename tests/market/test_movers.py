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

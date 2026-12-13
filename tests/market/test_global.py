from __future__ import annotations

import asyncio

import pytest

from backend.market.envelope import MarketSourceUnavailable
from backend.market.global_markets import get_global
from backend.market.sources.yahoo_source import GLOBAL_BOARD, YahooSource, is_yahoo_symbol
from tests.market.conftest import FakeYFinance, frame


def test_board_rows_from_fake_yfinance(deps) -> None:
    frames = {s: frame([100.0, 102.0]) for s in GLOBAL_BOARD}
    deps.yahoo = YahooSource(loader=lambda: FakeYFinance(frames))
    result = asyncio.run(get_global(deps))
    assert result.source == "yfinance" and [r["symbol"] for r in result.data] == list(GLOBAL_BOARD)
    first = result.data[0]
    assert first["last"] == 102.0 and first["change"] == pytest.approx(2.0)
    assert first["change_pct"] == pytest.approx(2.0) and first["name"] == "Dow Jones"


def test_one_failing_symbol_is_a_warning_all_failing_is_unavailable(deps) -> None:
    frames = {s: frame([100.0, 101.0]) for s in GLOBAL_BOARD if s != "GC=F"}
    deps.yahoo = YahooSource(loader=lambda: FakeYFinance(frames))
    result = asyncio.run(get_global(deps))
    assert len(result.data) == len(GLOBAL_BOARD) - 1 and any("GC=F" in w for w in result.warnings)

    deps.cache._memory._items.clear()
    deps.yahoo = YahooSource(loader=lambda: FakeYFinance({}))
    with pytest.raises(MarketSourceUnavailable):
        asyncio.run(get_global(deps))


def test_symbol_routing() -> None:
    assert is_yahoo_symbol("^GSPC") and is_yahoo_symbol("ES=F") and is_yahoo_symbol("DX-Y.NYB")
    assert not is_yahoo_symbol("NIFTY 50") and not is_yahoo_symbol("NSE:RELIANCE")

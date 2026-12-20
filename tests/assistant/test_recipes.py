import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.assistant import recipes, store
from backend.market.market_hours import IST


def test_two_workflows_share_report_and_screen_only_known_members():
    brief = recipes.parse("NIFTY 50 report every morning")
    banks = recipes.parse(
        "Every Friday after close rank profitable Nifty bank members with rising EMA20 by distance from their 60-session low"
    )
    assert brief["schedule"] == "morning" and banks["schedule"] == "weekly"
    row = dict(
        symbol="ABC",
        in_bank=True,
        profitable=True,
        ema20_rising=True,
        above_low_60d_pct=5,
    )
    report = {
        "as_of": "2026-12-18",
        "members": [
            row,
            {**row, "symbol": "XYZ", "above_low_60d_pct": 3},
            {**row, "in_bank": None},
            {**row, "in_bank": False},
            {**row, "profitable": False},
        ],
    }
    result = recipes.screen(report, banks)
    assert [r["symbol"] for r in result["members"]] == ["XYZ", "ABC"]
    assert len(report["members"]) == 5
    assert result["unknown"] == 1
    for text in (
        "Buy NIFTY every morning",
        "Nifty report every Monday",
        "NIFTY report if OI > 30",
        "Every Friday rank by PE",
    ):
        with pytest.raises(ValueError):
            recipes.parse(text)


def test_confirmed_condition_checks_index_and_all_50_quotes(monkeypatch):
    rule = recipes.parse(
        "Tell me if NIFTY stays green while fewer than 15 stocks advance for two consecutive five-minute checks."
    )
    assert (rule["below"], rule["minutes"], rule["consecutive"]) == (15, 5, 2)
    now = datetime(2026, 12, 18, 11, 0, tzinfo=IST)
    monkeypatch.setattr(store, "now", lambda: now)
    rows = [{"tradingsymbol": str(i), "index_weight": 2} for i in range(50)]
    quote = dict(timestamp=now, last_price=101, ohlc={"close": 100})
    prices = {
        "NSE:" + str(i): {**quote, "last_price": 101 if i < 14 else 99}
        for i in range(50)
    }
    prices["NSE:NIFTY 50"] = quote
    deps = SimpleNamespace(
        is_market_open=AsyncMock(return_value=True),
        constituents=AsyncMock(return_value=(rows, [])),
        kite=SimpleNamespace(quote=AsyncMock(return_value=prices)),
    )
    assert asyncio.run(recipes.check_condition(deps, rule))["matched"] is True
    live = asyncio.run(recipes.briefs.intraday(deps))
    assert (
        live[0]["value"] == "14/50 advancing"
        and "previous-close weights" in live[1]["label"]
    )
    quote["last_price"] = 100
    assert asyncio.run(recipes.check_condition(deps, rule))["matched"] is False
    del prices["NSE:1"]
    assert asyncio.run(recipes.check_condition(deps, rule))["matched"] is None


def test_custom_screen_and_unknown_fields():
    spec = recipes.parse(
        "Every morning rank profitable NIFTY 50 stocks with RSI above 55 by distance from 40-session low"
    )
    assert spec["sort"] == "above_low_40d_pct" and spec["rsi_above"] == 55
    with pytest.raises(ValueError):
        recipes.validate({**spec, "order": "buy"})
    with pytest.raises(ValueError):
        recipes.validate({**spec, "minutes": 0})


def test_workflow_editor_round_trip():
    for text in [
        "NIFTY 50 report every morning",
        "Every Friday after close rank profitable NIFTY bank members with rising EMA20 by distance from 60-session low",
        "Tell me if NIFTY stays green while fewer than 15 stocks advance for two consecutive five-minute checks.",
        "Every morning rank profitable NIFTY 50 stocks with RSI above 55 by distance from 40-session low",
    ]:
        parsed = recipes.parse(text)
        assert recipes.parse(parsed["request"]) == parsed

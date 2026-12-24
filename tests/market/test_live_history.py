from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from backend.market.candles import IST, daily_series, daily_series_live, patch_last_bar
from backend.market.indices import get_indices
from backend.market.market_hours import OFF_HOURS_TTL_SECONDS, is_market_open, live_ttl
from backend.market import market_hours
from backend.market.returns import get_returns
from backend.market.volatility import get_volatility
from tests.market.conftest import closes_from_returns, make_bars

TODAY = datetime.now(IST).date().isoformat()


def test_patch_replaces_todays_close_and_widens_high_low() -> None:
    bars = make_bars([100.0, 101.0, 102.0])
    patched = patch_last_bar(bars, 110.0, TODAY, True)
    assert patched[-1]["c"] == 110.0 and patched[-1]["h"] == 110.0 and patched[-1]["l"] == 102.0
    assert bars[-1]["c"] == 102.0  # cached history is never mutated
    assert len(patched) == 3


def test_patch_appends_today_only_when_open_and_history_ends_earlier() -> None:
    old = make_bars([100.0, 101.0], end=datetime.now(IST) - timedelta(days=3))
    assert len(patch_last_bar(old, 105.0, TODAY, True)) == 3
    assert patch_last_bar(old, 105.0, TODAY, True)[-1]["c"] == 105.0
    assert len(patch_last_bar(old, 105.0, TODAY, False)) == 2
    assert patch_last_bar(old, None, TODAY, True) is old


def test_history_cached_an_hour_per_symbol_and_lookback_while_price_is_live(deps, fake_kite) -> None:
    fake_kite.bars = make_bars([100.0, 101.0, 102.0])
    fake_kite.index["NIFTY 50"]["ltp"] = 150.0
    bars, *_ = asyncio.run(daily_series_live(deps, "NIFTY 50", 400))
    assert bars[-1]["c"] == 150.0
    deps.cache._memory._items = {k: v for k, v in deps.cache._memory._items.items() if "ltp:" not in k}
    fake_kite.index["NIFTY 50"]["ltp"] = 160.0
    bars, *_ = asyncio.run(daily_series_live(deps, "NIFTY 50", 400))
    assert bars[-1]["c"] == 160.0
    assert sum(c.startswith("history:") for c in fake_kite.calls) == 1  # history fetched once
    asyncio.run(daily_series(deps, "NIFTY 50", 1500))
    assert sum(c.startswith("history:") for c in fake_kite.calls) == 2  # other lookback, own entry


def test_missing_live_price_keeps_history_and_warns(deps, fake_kite) -> None:
    fake_kite.bars = make_bars([100.0, 101.0])

    async def no_quotes(_names):
        from backend.market.envelope import MarketSourceUnavailable

        raise MarketSourceUnavailable("kite", "down")

    fake_kite.index_quotes = no_quotes
    bars, _as_of, _stale, warnings = asyncio.run(daily_series_live(deps, "NIFTY 50", 400))
    assert bars[-1]["c"] == 101.0 and any("live price unavailable" in w for w in warnings)


def test_returns_and_volatility_use_the_patched_price(deps, fake_kite) -> None:
    fake_kite.bars = make_bars(closes_from_returns([0.001] * 400, start=100.0))
    last = fake_kite.bars[-1]["c"]
    fake_kite.index["NIFTY 50"]["ltp"] = last * 1.10
    out = asyncio.run(get_returns(deps, ["NIFTY 50"], ["1D"]))
    assert out.data["NIFTY 50"]["1D"] == pytest.approx((last * 1.10 / fake_kite.bars[-2]["c"] - 1) * 100)
    vol = asyncio.run(get_volatility(deps, "NIFTY 50", lookback_years=1, windows=[22]))
    assert vol.data["price"] == pytest.approx(last * 1.10)


def test_off_hours_ttl_serves_cache_for_ten_minutes(deps, fake_kite) -> None:
    async def closed() -> bool:
        return False

    deps.is_market_open = closed
    assert asyncio.run(live_ttl(deps)) == OFF_HOURS_TTL_SECONDS
    import backend.market.indices as indices_mod

    original = indices_mod.TTL_SECONDS
    indices_mod.TTL_SECONDS = 0  # would force a refetch if the market were open
    try:
        asyncio.run(get_indices(deps, ["NIFTY 50"]))
        asyncio.run(get_indices(deps, ["NIFTY 50"]))
    finally:
        indices_mod.TTL_SECONDS = original
    assert fake_kite.calls.count("index_quotes") == 1


def test_market_hours_fail_closed_then_recheck_and_refresh(monkeypatch) -> None:
    monday = datetime(2026, 12, 14, 10, tzinfo=IST)
    sessions = iter([None, (monday, monday + timedelta(hours=1)), None])

    def load(_day):
        if clock == 0:
            raise RuntimeError("calendar missing")
        return next(sessions)

    monkeypatch.setattr(market_hours, "_load_session", load)
    monkeypatch.setattr(market_hours, "_session_cache", {})
    monkeypatch.setattr(market_hours, "monotonic", lambda: clock)
    clock = 0
    assert not asyncio.run(is_market_open(monday))
    clock += market_hours.OPEN_TTL_SECONDS
    assert not asyncio.run(is_market_open(monday))  # verified holiday
    clock += market_hours.SESSION_TTL_SECONDS
    assert asyncio.run(is_market_open(monday))  # corrected session
    assert asyncio.run(is_market_open(monday))
    assert not asyncio.run(is_market_open(monday + timedelta(days=1)))
    assert len(market_hours._session_cache) == 1


def test_market_hours_parse_imported_weekend_special_in_ist(monkeypatch) -> None:
    from unittest.mock import Mock
    from backend.app import database
    from backend.broker_api.market import exchange_calendar

    conn = Mock()
    session = {"session_type": "SPECIAL", "opens_at": "18:15:00", "closes_at": "19:15:00", "verified": True}
    monkeypatch.setattr(database, "get_db_connection", lambda: conn)
    monkeypatch.setattr(exchange_calendar, "get_calendar_sessions", lambda *a, **kw: {"sessions": [session]})
    monkeypatch.setattr(market_hours, "_session_cache", {})
    start = datetime(2026, 12, 12, 12, 45, tzinfo=timezone.utc)
    assert not asyncio.run(is_market_open(start - timedelta(seconds=1)))
    assert asyncio.run(is_market_open(start))
    assert not asyncio.run(is_market_open(start + timedelta(hours=1)))
    conn.close.assert_called_once()


def test_market_hours_use_the_exchange_calendar_holiday(monkeypatch) -> None:
    monkeypatch.setattr(market_hours, "_load_session", lambda _day: None)
    market_hours._session_cache.clear()
    assert asyncio.run(is_market_open(datetime(2026, 12, 14, 10, tzinfo=IST))) is False
    market_hours._session_cache.clear()

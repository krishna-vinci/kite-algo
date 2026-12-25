from __future__ import annotations

import asyncio
from datetime import date

import pytest

from backend.market.envelope import MarketInputError
from backend.market.returns import compute_returns, get_returns, parse_periods, parse_symbols
from tests.market.conftest import make_bars


def bars_for(days: int, step: float = 1.0):
    """Daily bars: close = 100 + step * index, newest last (today)."""
    return make_bars([100.0 + step * i for i in range(days)])


def test_period_returns_use_close_on_or_before_target() -> None:
    bars = bars_for(400)  # close = 100 + i, last = 499
    out = compute_returns(bars, ["1D", "1W", "1M", "1Y"])
    assert out["1D"] == pytest.approx((499 / 498 - 1) * 100)
    assert out["1W"] == pytest.approx((499 / 492 - 1) * 100)
    assert out["1M"] == pytest.approx((499 / 469 - 1) * 100)
    assert out["1Y"] == pytest.approx((499 / 134 - 1) * 100)


def test_period_without_enough_history_is_null_not_zero() -> None:
    out = compute_returns(bars_for(10), ["1D", "1M", "1Y"])
    assert out["1D"] is not None and out["1M"] is None and out["1Y"] is None


def test_custom_range_adds_custom_entry() -> None:
    bars = bars_for(60)
    last = date.fromisoformat(bars[-1]["t"][:10])
    start = date.fromordinal(last.toordinal() - 20)
    out = compute_returns(bars, ["1D"], custom_from=start, custom_to=last)
    assert out["custom"] == pytest.approx((159 / 139 - 1) * 100)


def test_get_returns_for_kite_and_yahoo_symbols(deps) -> None:
    result = asyncio.run(get_returns(deps, ["NIFTY 50", "^GSPC"], ["1D", "1W"]))
    assert set(result.data) == {"NIFTY 50", "^GSPC"} and set(result.data["NIFTY 50"]) == {"1D", "1W"}
    # The bar dates are for in-process callers. The shared envelope keeps its shape.
    assert set(result.last_bar_days) == {"NIFTY 50", "^GSPC"} and all(result.last_bar_days.values())
    assert set(result.to_envelope()) == {"data", "as_of", "source", "stale", "warnings"}


def test_bad_periods_and_symbol_limits() -> None:
    with pytest.raises(MarketInputError):
        parse_periods("1D,2Y")
    with pytest.raises(MarketInputError):
        parse_symbols(",".join(f"S{i}" for i in range(25)))
    assert parse_symbols(None) == ["NIFTY 50", "NIFTY BANK"]

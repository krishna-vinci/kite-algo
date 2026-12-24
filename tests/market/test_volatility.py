from __future__ import annotations

import asyncio
import math

import numpy as np
import pandas as pd
import pytest

from backend.market.envelope import MarketInputError
from backend.market.volatility import compute_volatility, get_volatility, parse_windows
from tests.market.conftest import closes_from_returns, make_bars

ALTERNATING = [0.005, -0.005] * 150  # 300 returns, mean 0, last return -0.005


def test_sigma_levels_zscore_on_known_series() -> None:
    closes = closes_from_returns(ALTERNATING)
    data = compute_volatility(closes, [5, 22, 252])
    daily_252 = math.sqrt(252 * 0.005**2 / 251)  # std(ddof=1) of 126 +0.005 and 126 -0.005
    win = {w["window"]: w for w in data["windows"]}
    assert win[22]["fixed"]["sigma"] == pytest.approx(daily_252 * math.sqrt(22))
    price = closes[-1]
    lv = win[22]["fixed"]["levels"]["2sd"]
    assert lv["upper"] == pytest.approx(price * math.exp(2 * daily_252 * math.sqrt(22)))
    assert lv["lower"] == pytest.approx(price * math.exp(-2 * daily_252 * math.sqrt(22)))
    assert lv["upper_points"] == pytest.approx(lv["upper"] - price)
    daily_all = math.sqrt(300 * 0.005**2 / 299)
    assert data["today_z_score"] == pytest.approx(-0.005 / daily_all)
    # recent window uses only the last N returns: 5 returns = -,+,-,+,- -> mean -0.001
    last5 = np.array([-0.005, 0.005, -0.005, 0.005, -0.005])
    assert win[5]["recent"]["sigma"] == pytest.approx(float(np.std(last5, ddof=1)) * math.sqrt(5))


def test_histogram_normal_fit_and_fluctuation() -> None:
    rng = np.random.default_rng(7)
    returns = list(rng.normal(0.0, 0.01, 600))
    returns[100] = -0.12  # one fat-tail day
    data = compute_volatility(closes_from_returns(returns), [22])
    hist = data["histogram"]
    assert len(hist["bin_centers"]) == len(hist["density"]) == 60
    assert sum(d * hist["bin_width"] for d in hist["density"]) == pytest.approx(1.0)
    fit = data["normal_fit"]
    assert fit["mean"] == pytest.approx(np.mean(np.array(returns)) * 100, abs=1e-6)
    x = hist["bin_centers"][30]
    expected = math.exp(-0.5 * ((x - fit["mean"]) / fit["std"]) ** 2) / (fit["std"] * math.sqrt(2 * math.pi))
    assert fit["pdf"][30] == pytest.approx(expected)
    fl = data["fluctuation"]
    assert fl["days"] == 600 and fl["within_2pct_share"] >= fl["within_1pct_share"] > 0.5
    assert fl["beyond_3sigma_share"] >= 1 / 600


def test_not_the_std_of_the_rolling_volatility_series() -> None:
    """Regression: the old code returned std(rolling 22d vol), which is tiny for stable volatility."""
    rng = np.random.default_rng(1)
    returns = rng.normal(0.0, 0.01, 1000)
    closes = closes_from_returns(list(returns))
    log_r = np.diff(np.log(closes))
    old_style = float(pd.Series(log_r).rolling(22).std().mul(math.sqrt(22)).std())
    ours = compute_volatility(closes, [22])["windows"][0]["fixed"]["sigma"]
    assert ours == pytest.approx(float(np.std(log_r[-252:], ddof=1)) * math.sqrt(22))
    assert ours > 3 * old_style  # roughly 0.047 vs 0.007


def test_short_history_and_bad_windows() -> None:
    with pytest.raises(MarketInputError):
        compute_volatility([100.0, 101.0], [5])
    with pytest.raises(MarketInputError):
        parse_windows("1,5", None)
    assert parse_windows(None, 30) == [5, 22, 30, 252]


def test_get_volatility_hist_and_iv(deps, fake_kite) -> None:
    fake_kite.bars = make_bars(closes_from_returns(ALTERNATING))
    result = asyncio.run(get_volatility(deps, "NIFTY 50", lookback_years=1, windows=[5, 22]))
    assert result.source == "derived" and result.data["symbol"] == "NIFTY 50"
    assert [w["window"] for w in result.data["windows"]] == [5, 22]
    assert not any("sessions of history" in w for w in result.warnings)  # 300 returns >= 252
    short = asyncio.run(get_volatility(deps, "NIFTY BANK", lookback_years=1, windows=[5]))
    assert short.data["sessions"] == 300
    result = asyncio.run(get_volatility(deps, "NIFTY 50", lookback_years=1, windows=[22], mode="iv"))
    implied = result.data["implied"]
    assert implied["iv_source"] == "option_chain" and implied["days_to_expiry"] == 7
    assert implied["atm_iv"] == pytest.approx(0.14)
    assert implied["sigma_expiry"] == pytest.approx(0.14 * math.sqrt(7 / 365))
    with pytest.raises(MarketInputError):
        asyncio.run(get_volatility(deps, "NSE:RELIANCE", mode="iv"))


def test_iv_falls_back_to_india_vix(deps) -> None:
    async def broken_manager(_request, _underlying):
        raise RuntimeError("no session")

    deps.options_manager = broken_manager
    result = asyncio.run(get_volatility(deps, "NIFTY 50", lookback_years=1, windows=[22], mode="iv"))
    assert result.data["implied"]["iv_source"] == "india_vix"
    assert result.data["implied"]["atm_iv"] == pytest.approx(0.14)
    assert any("India VIX" in w for w in result.warnings)


def test_non_kite_symbol_uses_yahoo(deps, fake_kite) -> None:
    result = asyncio.run(get_volatility(deps, "^GSPC", lookback_years=1, windows=[22]))
    assert result.data["symbol"] == "^GSPC" and not fake_kite.calls

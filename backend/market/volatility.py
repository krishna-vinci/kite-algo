"""Sigma levels, return histogram with normal fit, and fluctuation stats.

Method (fixes the old ``investing-app-personal`` code, which took the standard deviation
of the *rolling-volatility series* and so measured how volatile the volatility was):

* ``r`` = daily log returns over the look-back.
* ``sigma_N`` (fixed) = ``std(r over the last 252 sessions, ddof=1) * sqrt(N)``.
* ``sigma_N`` (recent) = ``std(last N daily returns, ddof=1) * sqrt(N)``.
* levels = ``price * exp(+-k * sigma)`` for k = 1, 2, 3.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np

from backend.market.cache import Fetched
from backend.market.candles import IST, daily_series_live, symbol_source
from backend.market.deps import MarketDeps
from backend.market.envelope import MarketInputError, MarketResult
from backend.market.sources.kite_source import INDEX_KEYS, normalize_symbol
from backend.market.sources.yahoo_source import is_yahoo_symbol

TTL_SECONDS = 60
BASIS_SESSIONS = 252
HISTOGRAM_BINS = 60
LOOKBACK_YEARS = (1, 3, 5, 10)
DEFAULT_WINDOWS = (5, 22, 252)
LEVEL_MULTIPLES = (1, 2, 3)
#: Index name -> option underlying used by the chain analytics.
OPTION_UNDERLYING = {"NIFTY 50": "NIFTY", "NIFTY BANK": "BANKNIFTY"}


def parse_windows(raw: str | None, custom_days: int | None) -> list[int]:
    windows: list[int] = []
    if raw is None or not raw.strip():
        windows = list(DEFAULT_WINDOWS)
    else:
        for part in raw.split(","):
            if not part.strip():
                continue
            try:
                windows.append(int(part))
            except ValueError as exc:
                raise MarketInputError(f"invalid window '{part.strip()}'") from exc
    if custom_days is not None:
        windows.append(custom_days)
    for n in windows:
        if not 2 <= n <= 504:
            raise MarketInputError("windows must be between 2 and 504 days")
    return sorted(set(windows))[:8]


def log_returns(closes: list[float]) -> np.ndarray:
    arr = np.asarray(closes, dtype=float)
    arr = arr[np.isfinite(arr) & (arr > 0)]
    if arr.size < 3:
        raise MarketInputError("not enough price history for volatility")
    return np.diff(np.log(arr))


def _levels(price: float, sigma: float) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for k in LEVEL_MULTIPLES:
        upper = price * math.exp(k * sigma)
        lower = price * math.exp(-k * sigma)
        out[f"{k}sd"] = {
            "lower": lower,
            "upper": upper,
            "lower_points": lower - price,
            "upper_points": upper - price,
        }
    return out


def window_stats(returns: np.ndarray, price: float, n: int) -> dict[str, Any]:
    basis = returns[-BASIS_SESSIONS:]
    fixed_std = float(np.std(basis, ddof=1))
    fixed = fixed_std * math.sqrt(n)
    recent: float | None = None
    if returns.size >= n:
        recent = float(np.std(returns[-n:], ddof=1)) * math.sqrt(n)
    return {
        "window": n,
        "fixed": {
            "method": f"std of last {basis.size} daily returns * sqrt({n})",
            "sigma": fixed,
            "levels": _levels(price, fixed),
        },
        "recent": {
            "method": f"std of last {n} daily returns * sqrt({n})",
            "sigma": recent,
            "levels": _levels(price, recent) if recent is not None else None,
        },
    }


def normal_pdf(x: np.ndarray, mean: float, std: float) -> np.ndarray:
    return np.exp(-0.5 * ((x - mean) / std) ** 2) / (std * math.sqrt(2.0 * math.pi))


def distribution(returns: np.ndarray) -> dict[str, Any]:
    pct = returns * 100.0
    density, edges = np.histogram(pct, bins=HISTOGRAM_BINS, density=True)
    centers = 0.5 * (edges[1:] + edges[:-1])
    mean = float(np.mean(pct))
    std = float(np.std(pct, ddof=1))
    pdf = normal_pdf(centers, mean, std) if std > 0 else np.zeros_like(centers)
    sigma_daily = float(np.std(returns, ddof=1))
    beyond = (
        float(np.mean(np.abs(returns - np.mean(returns)) > 3.0 * sigma_daily)) if sigma_daily > 0 else 0.0
    )
    return {
        "histogram": {
            "bin_centers": centers.tolist(),
            "density": density.tolist(),
            "bin_width": float(edges[1] - edges[0]),
            "unit": "percent",
        },
        "normal_fit": {"mean": mean, "std": std, "pdf": pdf.tolist()},
        "fluctuation": {
            "days": int(pct.size),
            "within_1pct_share": float(np.mean(np.abs(pct) <= 1.0)),
            "within_2pct_share": float(np.mean(np.abs(pct) <= 2.0)),
            "beyond_3sigma_share": beyond,
            "beyond_3sigma_normal_share": 0.0027,
        },
    }


def compute_volatility(closes: list[float], windows: list[int]) -> dict[str, Any]:
    returns = log_returns(closes)
    price = float(closes[-1])
    daily_std = float(np.std(returns, ddof=1))
    data = {
        "price": price,
        "daily_std": daily_std,
        "today_return": float(returns[-1]),
        "today_z_score": float(returns[-1]) / daily_std if daily_std > 0 else None,
        "sessions": int(returns.size),
        "windows": [window_stats(returns, price, n) for n in windows],
    }
    data.update(distribution(returns))
    return data


def implied_block(atm_iv: float, days_to_expiry: int, price: float, source: str, expiry: str) -> dict[str, Any]:
    sigma = atm_iv * math.sqrt(max(days_to_expiry, 0) / 365.0)
    return {
        "expiry": expiry,
        "days_to_expiry": days_to_expiry,
        "atm_iv": atm_iv,
        "iv_source": source,
        "sigma_expiry": sigma,
        "levels": _levels(price, sigma),
    }


def _decimal_iv(value: float) -> float:
    """Chain IV is a decimal (0.14); India VIX is quoted in percent (14.0)."""
    return value / 100.0 if value > 3.0 else value


async def _implied(deps: MarketDeps, request: Any, name: str, price: float) -> tuple[dict[str, Any], list[str]]:
    from backend.options.market.service import OptionsMarketService

    underlying = OPTION_UNDERLYING[name]
    warnings: list[str] = []
    atm_iv: float | None = None
    source = "option_chain"
    expiry = None
    dte = 0
    try:
        manager = await deps.options_manager(request, underlying)
        service = OptionsMarketService(manager)
        today = datetime.now(IST).date()
        expiries = [e for e in service.list_expiries(underlying)["expiries"] if date.fromisoformat(str(e)) >= today]
        if expiries:
            chain = service.get_chain(underlying, str(expiries[0]))
            expiry = chain["expiry"]
            dte = (date.fromisoformat(expiry) - today).days
            atm = next((r for r in chain["chain"] if r["strike"] == chain.get("atm_strike")), None)
            ivs = [
                float(leg["iv"]) for leg in ((atm or {}).get("ce"), (atm or {}).get("pe")) if leg and leg.get("iv")
            ]
            if ivs:
                atm_iv = _decimal_iv(sum(ivs) / len(ivs))
    except Exception as exc:  # noqa: BLE001 - fall back to VIX below
        warnings.append(f"option chain IV unavailable ({exc}); falling back to India VIX")
    if atm_iv is None:
        if name != "NIFTY 50":
            raise MarketInputError("implied volatility is unavailable for this index right now")
        vix = await deps.kite.index_quotes(["INDIA VIX"])
        if not vix or vix[0].get("ltp") is None:
            raise MarketInputError("implied volatility is unavailable right now")
        atm_iv = _decimal_iv(float(vix[0]["ltp"]))
        source = "india_vix"
        if expiry is None:
            expiry = (datetime.now(IST).date() + timedelta(days=30)).isoformat()
            dte = 30
            warnings.append("no option expiry found; India VIX scaled over 30 days")
        warnings.append("ATM IV from India VIX (30-day annualised), not the nearest expiry")
    return implied_block(atm_iv, dte, price, source, expiry), warnings


async def get_volatility(
    deps: MarketDeps,
    symbol: str,
    *,
    lookback_years: int = 5,
    windows: list[int] | None = None,
    mode: str = "hist",
    request: Any = None,
) -> MarketResult:
    if lookback_years not in LOOKBACK_YEARS:
        raise MarketInputError(f"lookback_years must be one of {', '.join(map(str, LOOKBACK_YEARS))}")
    if mode not in ("hist", "iv"):
        raise MarketInputError("mode must be hist or iv")
    symbol = " ".join(str(symbol or "").strip().upper().split())
    if not symbol:
        raise MarketInputError("symbol is required")
    if mode == "iv" and symbol not in OPTION_UNDERLYING:
        raise MarketInputError("mode=iv is available for NIFTY 50 and NIFTY BANK only")
    if not is_yahoo_symbol(symbol):
        normalize_symbol(symbol)
    windows = windows or list(DEFAULT_WINDOWS)
    days = int(lookback_years * 365.25) + 7

    async def fetch() -> Fetched:
        bars, _as_of, stale, warnings = await daily_series_live(deps, symbol, days)
        closes = [b["c"] for b in bars if b.get("c") is not None]
        warnings = list(warnings)
        if len(closes) - 1 < BASIS_SESSIONS:
            warnings.append(f"only {max(len(closes) - 1, 0)} sessions of history; fixed method uses what is available")
        return Fetched(compute_volatility(closes, windows), warnings, stale)

    result = await deps.cache.get_or_fetch(
        f"volatility:{symbol}:{lookback_years}:{','.join(map(str, windows))}",
        TTL_SECONDS,
        fetch,
        source=symbol_source(symbol),
    )
    data, as_of, stale, out_warnings = dict(result.data), result.as_of, result.stale, list(result.warnings)
    if mode == "iv":
        implied, iv_warnings = await _implied(deps, request, symbol, data["price"])
        data["implied"] = implied
        out_warnings.extend(iv_warnings)
    data.update(symbol=symbol, lookback_years=lookback_years, mode=mode)
    return MarketResult(data, "derived", as_of, stale, out_warnings)

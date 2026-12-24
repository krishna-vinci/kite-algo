"""Fakes for the market backend tests: no network, no Kite, no yfinance, no biquote, no Redis."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd
import pytest

from backend.market.cache import MarketCache
from backend.market.deps import MarketDeps
from backend.market.envelope import MarketSourceUnavailable
from backend.market.sources.yahoo_source import YahooSource

IST = timezone(timedelta(hours=5, minutes=30))


def make_bars(closes: list[float], end: datetime | None = None) -> list[dict[str, Any]]:
    """Daily bars ending today (IST), one per close."""
    end = end or datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    n = len(closes)
    return [
        {"t": (end - timedelta(days=n - 1 - i)).isoformat(), "o": c, "h": c, "l": c, "c": c, "v": 0}
        for i, c in enumerate(closes)
    ]


def closes_from_returns(returns: list[float], start: float = 100.0) -> list[float]:
    return list(start * np.exp(np.concatenate([[0.0], np.cumsum(returns)])))


class FakeKite:
    def __init__(self) -> None:
        self.fail = False
        self.calls: list[str] = []
        self.index = {
            "NIFTY 50": {"ltp": 20100.0, "prev_close": 20000.0},
            "NIFTY BANK": {"ltp": 44000.0, "prev_close": 44400.0},
            "INDIA VIX": {"ltp": 14.0, "prev_close": 13.5},
        }
        self.stocks: dict[str, dict[str, float]] = {}
        self.bars = make_bars(closes_from_returns([0.005, -0.005] * 150))
        self.bars_by_symbol: dict[str, list[dict[str, Any]]] = {}
        self.raw_quotes: dict[str, dict[str, Any]] = {}
        self.quote_keys: list[str] = []

    def _row(self, symbol: str, ltp: float, prev_close: float) -> dict[str, Any]:
        change = ltp - prev_close
        return {
            "symbol": symbol, "ltp": ltp, "prev_close": prev_close, "open": prev_close,
            "high": max(ltp, prev_close), "low": min(ltp, prev_close),
            "change": change, "change_pct": change / prev_close * 100.0,
        }

    async def index_quotes(self, names: list[str]) -> list[dict[str, Any]]:
        self.calls.append("index_quotes")
        if self.fail:
            raise MarketSourceUnavailable("kite", "down")
        return [self._row(n, **self.index[n]) for n in names if n in self.index]

    async def equity_quotes(self, symbols: list[str], exchange: str = "NSE") -> dict[str, dict[str, Any]]:
        self.calls.append("equity_quotes")
        if self.fail:
            raise MarketSourceUnavailable("kite", "down")
        return {s: self._row(s, **self.stocks[s]) for s in symbols if s in self.stocks}

    async def quote(self, keys: list[str]) -> dict[str, dict[str, Any]]:
        self.calls.append("quote")
        self.quote_keys = list(keys)
        if self.fail:
            raise MarketSourceUnavailable("kite", "down")
        return {k: self.raw_quotes[k] for k in keys if k in self.raw_quotes}

    async def option_quotes(self, underlying: str, expiry: Any, spot: float, window: int = 15) -> dict[str, Any]:
        self.calls.append(f"option_quotes:{underlying}:{window}")

        def leg(strike: int, kind: str, ltp: float, oi: float) -> dict[str, Any]:
            return {
                "tsym": f"OPT{strike}{kind}", "ltp": ltp, "oi": oi, "volume": 7.0, "prev_close": ltp - 5, "bid": ltp - 1,
                "bid_qty": 10.0, "ask": ltp + 1, "ask_qty": 20.0,
            }

        return {
            "atm_strike": 22500,
            "chain": [
                {"strike": 22400, "ce": leg(22400, "CE", 180.0, 1000), "pe": leg(22400, "PE", 40.0, 3000)},
                {"strike": 22500, "ce": leg(22500, "CE", 110.0, 2000), "pe": leg(22500, "PE", 90.0, 2500)},
                {"strike": 22600, "ce": leg(22600, "CE", 50.0, 4000), "pe": leg(22600, "PE", 160.0, 500)},
            ],
        }

    async def history(self, symbol: str, interval: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        self.calls.append(f"history:{symbol}:{interval}")
        if self.fail:
            raise MarketSourceUnavailable("kite", "down")
        return self.bars_by_symbol.get(symbol, self.bars)


class FakeYahoo:
    def __init__(self) -> None:
        self.fail = False

    async def quotes(self, symbols: list[str]):
        if self.fail:
            raise MarketSourceUnavailable("yfinance", "down")
        rows = [
            {"symbol": s, "last": 100.0 + i, "prev_close": 99.0 + i, "change": 1.0, "change_pct": 1.0, "as_of": "2026-12-12"}
            for i, s in enumerate(symbols)
        ]
        return rows, []

    async def daily_history(self, symbol: str, start: datetime, end: datetime):
        if self.fail:
            raise MarketSourceUnavailable("yfinance", "down")
        return make_bars(closes_from_returns([0.004, -0.004] * 150))


class FakeBiquote:
    def __init__(self, events: list[dict[str, Any]] | None = None) -> None:
        self.events_payload = events or []
        self.params: list[dict[str, str]] = []
        self.fail = False

    async def events(self, params: dict[str, str]) -> list[dict[str, Any]]:
        self.params.append(params)
        if self.fail:
            raise MarketSourceUnavailable("biquote", "down")
        return self.events_payload


class FakeOptionsManager:
    """Just enough of the option session manager for ``OptionsMarketService``."""

    def __init__(self) -> None:
        self.expiry = (datetime.now(IST).date() + timedelta(days=7)).isoformat()

        def leg(ltp: float, oi: float, iv: float) -> dict[str, Any]:
            return {"token": 1, "tsym": "X", "ltp": ltp, "oi": oi, "iv": iv}

        rows = [
            {"strike": 22400, "ce": leg(180.0, 1000, 0.15), "pe": leg(40.0, 3000, 0.16)},
            {"strike": 22500, "ce": leg(110.0, 2000, 0.14), "pe": leg(90.0, 2500, 0.14)},
            {"strike": 22600, "ce": leg(50.0, 4000, 0.15), "pe": leg(160.0, 500, 0.16)},
        ]
        self.snapshot = {
            "spot_ltp": 22510.0,
            "updated_at": "2026-12-11T10:00:00Z",
            "expiries": [self.expiry],
            "per_expiry": {self.expiry: {"atm_strike": 22500, "rows": rows}},
        }

    def normalize_underlying_symbol(self, value: str) -> str:
        return value.strip().upper()

    def get_snapshot(self, _underlying: str) -> dict[str, Any]:
        return self.snapshot


class FakeFrameTicker:
    def __init__(self, frames: dict[str, pd.DataFrame], symbol: str) -> None:
        self._frames, self._symbol = frames, symbol

    def history(self, **_kwargs: Any) -> pd.DataFrame:
        if self._symbol not in self._frames:
            raise RuntimeError("no data")
        return self._frames[self._symbol]


class FakeYFinance:
    """Stands in for the ``yfinance`` module."""

    def __init__(self, frames: dict[str, pd.DataFrame]) -> None:
        self._frames = frames

    def Ticker(self, symbol: str) -> FakeFrameTicker:  # noqa: N802 - mirrors yfinance
        return FakeFrameTicker(self._frames, symbol)


def frame(closes: list[float]) -> pd.DataFrame:
    idx = pd.date_range(end="2026-12-11", periods=len(closes), freq="D")
    return pd.DataFrame({"Open": closes, "High": closes, "Low": closes, "Close": closes, "Volume": 0}, index=idx)


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.fail = False

    async def get(self, key: str) -> str | None:
        if self.fail:
            raise ConnectionError("redis down")
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        if self.fail:
            raise ConnectionError("redis down")
        self.data[key] = value


@pytest.fixture()
def fake_kite() -> FakeKite:
    return FakeKite()


@pytest.fixture()
def fake_biquote() -> FakeBiquote:
    return FakeBiquote()


@pytest.fixture()
def deps(fake_kite: FakeKite, fake_biquote: FakeBiquote) -> MarketDeps:
    manager = FakeOptionsManager()

    async def options_manager(_request: Any, _underlying: str) -> Any:
        return manager

    async def constituents(_source_list: str):
        return [], []

    async def is_market_open() -> bool:
        return True

    return MarketDeps(
        cache=MarketCache(None),
        kite=fake_kite,
        yahoo=FakeYahoo(),
        biquote=fake_biquote,
        options_manager=options_manager,
        constituents=constituents,
        is_market_open=is_market_open,
    )


__all__ = ["YahooSource", "math"]

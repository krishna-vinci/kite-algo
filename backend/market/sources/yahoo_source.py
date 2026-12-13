"""yfinance quotes and daily history (US indices, futures, commodities, FX, yields).

``yfinance`` is imported lazily so the module loads (and tests run with a fake) where the
package is missing. All calls are blocking, so they run in worker threads.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from typing import Any, Callable

from backend.market.envelope import MarketInputError, MarketSourceUnavailable

logger = logging.getLogger(__name__)

#: The fixed global board: symbol -> display name.
GLOBAL_BOARD: dict[str, str] = {
    "^DJI": "Dow Jones",
    "^GSPC": "S&P 500",
    "^IXIC": "Nasdaq Composite",
    "ES=F": "S&P 500 futures",
    "NQ=F": "Nasdaq 100 futures",
    "CL=F": "Crude oil (WTI)",
    "GC=F": "Gold",
    "INR=X": "USD/INR",
    "^TNX": "US 10Y yield",
    "DX-Y.NYB": "US dollar index",
}

_YAHOO_PATTERN = re.compile(r"^[A-Z0-9^=.\-]{1,16}$")


def is_yahoo_symbol(symbol: str) -> bool:
    """True for symbols served by Yahoo rather than Kite (board symbols and ``^``/``=F`` tickers)."""
    text = str(symbol or "").strip().upper()
    if text in GLOBAL_BOARD:
        return True
    return bool(_YAHOO_PATTERN.match(text)) and (text.startswith("^") or "=" in text)


def validate_symbol(symbol: str) -> str:
    text = str(symbol or "").strip().upper()
    if not is_yahoo_symbol(text):
        raise MarketInputError(f"unsupported yahoo symbol '{symbol}'")
    return text


def _load_yfinance() -> Any:
    import yfinance  # noqa: PLC0415 - lazy by design

    return yfinance


class YahooSource:
    def __init__(self, loader: Callable[[], Any] | None = None) -> None:
        self._loader = loader or _load_yfinance

    def _daily_frame(self, symbol: str, *, period: str | None = None, start: str | None = None, end: str | None = None) -> Any:
        yf = self._loader()
        ticker = yf.Ticker(symbol)
        if period:
            return ticker.history(period=period, interval="1d", auto_adjust=False)
        return ticker.history(start=start, end=end, interval="1d", auto_adjust=False)

    async def _frame(self, symbol: str, **kwargs: Any) -> Any:
        try:
            return await asyncio.to_thread(self._daily_frame, symbol, **kwargs)
        except Exception as exc:  # noqa: BLE001
            raise MarketSourceUnavailable("yfinance", f"yfinance failed for {symbol}: {exc}") from exc

    async def quote(self, symbol: str) -> dict[str, Any]:
        """``{symbol, last, prev_close, change, change_pct, as_of}`` from the last two daily bars."""
        frame = await self._frame(symbol, period="5d")
        closes = frame["Close"].dropna() if frame is not None and len(frame) else []
        if len(closes) < 1:
            raise MarketSourceUnavailable("yfinance", f"no data for {symbol}")
        last = float(closes.iloc[-1])
        prev = float(closes.iloc[-2]) if len(closes) > 1 else None
        change = last - prev if prev is not None else None
        stamp = closes.index[-1]
        return {
            "symbol": symbol,
            "last": last,
            "prev_close": prev,
            "change": change,
            "change_pct": (change / prev * 100.0) if change is not None and prev else None,
            "as_of": stamp.isoformat() if hasattr(stamp, "isoformat") else str(stamp),
        }

    async def quotes(self, symbols: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
        results = await asyncio.gather(*(self.quote(s) for s in symbols), return_exceptions=True)
        rows: list[dict[str, Any]] = []
        warnings: list[str] = []
        for symbol, result in zip(symbols, results):
            if isinstance(result, Exception):
                warnings.append(f"{symbol}: {result}")
            else:
                rows.append(result)
        if not rows:
            raise MarketSourceUnavailable("yfinance", "; ".join(warnings) or "no yfinance data")
        return rows, warnings

    async def daily_history(self, symbol: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """Daily candles ``[{t, o, h, l, c, v}]`` ascending between two datetimes."""
        frame = await self._frame(symbol, start=start.date().isoformat(), end=end.date().isoformat())
        if frame is None or not len(frame):
            raise MarketSourceUnavailable("yfinance", f"no history for {symbol}")
        out: list[dict[str, Any]] = []
        for stamp, row in frame.dropna(subset=["Close"]).iterrows():
            out.append(
                {
                    "t": stamp.isoformat() if hasattr(stamp, "isoformat") else str(stamp),
                    "o": float(row.get("Open", row["Close"])),
                    "h": float(row.get("High", row["Close"])),
                    "l": float(row.get("Low", row["Close"])),
                    "c": float(row["Close"]),
                    "v": int(row.get("Volume", 0) or 0),
                }
            )
        return out

"""Global board (US indices, futures, crude, gold, USDINR, US10Y, DXY) via yfinance."""
from __future__ import annotations

from backend.market.cache import Fetched
from backend.market.deps import MarketDeps
from backend.market.envelope import MarketResult
from backend.market.sources.yahoo_source import GLOBAL_BOARD

TTL_SECONDS = 60


async def get_global(deps: MarketDeps) -> MarketResult:
    symbols = list(GLOBAL_BOARD)

    async def fetch() -> Fetched:
        rows, warnings = await deps.yahoo.quotes(symbols)
        by_symbol = {row["symbol"]: row for row in rows}
        board = [
            {
                "symbol": symbol,
                "name": GLOBAL_BOARD[symbol],
                "last": by_symbol[symbol]["last"],
                "change": by_symbol[symbol]["change"],
                "change_pct": by_symbol[symbol]["change_pct"],
                "as_of": by_symbol[symbol]["as_of"],
            }
            for symbol in symbols
            if symbol in by_symbol
        ]
        return Fetched(board, warnings)

    result = await deps.cache.get_or_fetch("global", TTL_SECONDS, fetch, source="yfinance")
    return MarketResult(result.data, "yfinance", result.as_of, result.stale, result.warnings)

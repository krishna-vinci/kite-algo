"""Index strip: LTP, change and OHLC for allowed Kite indices."""
from __future__ import annotations

from backend.market.deps import MarketDeps
from backend.market.market_hours import live_ttl
from backend.market.envelope import MarketInputError, MarketResult
from backend.market.sources.kite_source import DEFAULT_INDEX_SYMBOLS, INDEX_KEYS

TTL_SECONDS = 5
MAX_SYMBOLS = 12


def parse_index_symbols(raw: str | None) -> list[str]:
    if raw is None or not raw.strip():
        return list(DEFAULT_INDEX_SYMBOLS)
    names: list[str] = []
    for part in raw.split(","):
        name = " ".join(part.strip().upper().split())
        if not name:
            continue
        if name not in INDEX_KEYS:
            raise MarketInputError(f"unsupported index '{part.strip()}'")
        if name not in names:
            names.append(name)
    if not names:
        return list(DEFAULT_INDEX_SYMBOLS)
    if len(names) > MAX_SYMBOLS:
        raise MarketInputError(f"at most {MAX_SYMBOLS} indices per call")
    return names


async def get_indices(deps: MarketDeps, names: list[str]) -> MarketResult:
    key = "indices:" + "|".join(names)
    result = await deps.cache.get_or_fetch(
        key, await live_ttl(deps, TTL_SECONDS), lambda: deps.kite.index_quotes(names), source="kite"
    )
    return MarketResult(result.data, "kite", result.as_of, result.stale, result.warnings)

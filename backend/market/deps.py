"""Dependency bundle for the market package (one object so tests swap everything at once)."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable

from backend.market.cache import MarketCache
from backend.market.market_hours import is_market_open
from backend.market.sources.biquote_source import BiquoteSource
from backend.market.sources.kite_source import KiteSource
from backend.market.sources.yahoo_source import YahooSource


@dataclass
class MarketDeps:
    cache: MarketCache
    kite: Any
    yahoo: Any
    biquote: Any
    #: ``async (request, underlying) -> options session manager``; only options-based endpoints call it.
    options_manager: Callable[[Any], Any]
    #: ``(source_list) -> (rows, warnings)`` constituents table reader (async).
    constituents: Callable[[str], Any]
    #: ``async () -> bool``: NSE cash market open now.
    is_market_open: Callable[[], Any]


def _redis_or_none() -> Any:
    from backend.broker_api.core.redis_events import get_redis

    return get_redis()


async def _default_options_manager(request: Any, underlying: str) -> Any:
    """The shared option session manager, with the underlying's session started."""
    from fastapi import HTTPException

    from backend.market.envelope import MarketSourceUnavailable
    from backend.options.api.market_router import ensure_option_session, get_options_session_manager

    try:
        manager = get_options_session_manager(request)
    except HTTPException as exc:
        raise MarketSourceUnavailable("kite", "option market runtime is unavailable") from exc
    await ensure_option_session(manager, underlying)
    return manager


async def _default_constituents(source_list: str) -> tuple[list[dict[str, Any]], list[str]]:
    from backend.market.movers import read_constituents

    return await read_constituents(source_list)


@lru_cache(maxsize=1)
def get_market_deps() -> MarketDeps:
    return MarketDeps(
        cache=MarketCache(_redis_or_none),
        kite=KiteSource(),
        yahoo=YahooSource(),
        biquote=BiquoteSource(),
        options_manager=_default_options_manager,
        constituents=_default_constituents,
        is_market_open=is_market_open,
    )

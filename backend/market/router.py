"""``/api/market/*`` (owner cookie) and the worker-token twin used by the MCP tools."""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from backend.market import calendar as calendar_mod
from backend.market import candles as candles_mod
from backend.market import global_markets, indices, movers, options_snapshot, returns, volatility
from backend.market.deps import MarketDeps, get_market_deps
from backend.market.sources import zerodha
from backend.market.envelope import (
    SOURCE_UNAVAILABLE_CODE,
    MarketInputError,
    MarketResult,
    MarketSourceUnavailable,
)

logger = logging.getLogger(__name__)

async def _worker_read_guard(request: Request) -> None:
    from backend.api.routers.worker_shared import require_worker_read_action, require_worker_token

    token = await require_worker_token(request)
    await require_worker_read_action(request, token, "market:read")


async def _respond(call: Callable[[], Awaitable[MarketResult]]) -> JSONResponse:
    try:
        result = await call()
    except MarketInputError as exc:
        return JSONResponse(status_code=422, content={"detail": str(exc)})
    except MarketSourceUnavailable as exc:
        return JSONResponse(
            status_code=503, content={"code": SOURCE_UNAVAILABLE_CODE, "source": exc.source}
        )
    return JSONResponse(content=result.to_envelope())


router = APIRouter(prefix="/api/market", tags=["Market"])
#: Same handlers, authenticated by a worker bearer token (the MCP server's credential).
worker_router = APIRouter(
    prefix="/api/algo-workers/worker/market-data",
    tags=["Algo Workers"],
    dependencies=[Depends(_worker_read_guard)],
)


def _register(target: APIRouter) -> None:
    @target.get("/indices")
    async def market_indices(
        symbols: str | None = Query(None, max_length=300),
        deps: MarketDeps = Depends(get_market_deps),
    ):
        return await _respond(lambda: indices.get_indices(deps, indices.parse_index_symbols(symbols)))

    @target.get("/candles")
    async def market_candles(
        symbol: str = Query(..., min_length=1, max_length=40),
        interval: str = Query("5m", max_length=4),
        from_: str | None = Query(None, alias="from", max_length=40),
        to: str | None = Query(None, max_length=40),
        deps: MarketDeps = Depends(get_market_deps),
    ):
        return await _respond(
            lambda: candles_mod.get_candles(
                deps,
                symbol,
                interval,
                candles_mod.parse_when(from_),
                candles_mod.parse_when(to, end_of_day=True),
            )
        )

    @target.get("/movers")
    async def market_movers(
        index: str = Query("NIFTY 50", max_length=20),
        period: str = Query("1D", max_length=2),
        deps: MarketDeps = Depends(get_market_deps),
    ):
        return await _respond(lambda: movers.get_movers(deps, index, period))

    @target.get("/volatility")
    async def market_volatility(
        request: Request,
        symbol: str = Query(..., min_length=1, max_length=40),
        lookback_years: int = Query(5),
        windows: str | None = Query(None, max_length=60),
        custom_days: int | None = Query(None, ge=2, le=504),
        mode: str = Query("hist", max_length=4),
        deps: MarketDeps = Depends(get_market_deps),
    ):
        async def call() -> MarketResult:
            return await volatility.get_volatility(
                deps,
                symbol,
                lookback_years=lookback_years,
                windows=volatility.parse_windows(windows, custom_days),
                mode=mode,
                request=request,
            )

        return await _respond(call)

    @target.get("/returns")
    async def market_returns(
        symbols: str | None = Query(None, max_length=600),
        periods: str | None = Query(None, max_length=60),
        from_: str | None = Query(None, alias="from", max_length=40),
        to: str | None = Query(None, max_length=40),
        deps: MarketDeps = Depends(get_market_deps),
    ):
        async def call() -> MarketResult:
            return await returns.get_returns(
                deps, returns.parse_symbols(symbols), returns.parse_periods(periods), from_, to
            )

        return await _respond(call)

    @target.get("/options-snapshot")
    async def market_options_snapshot(
        request: Request,
        underlying: str = Query("NIFTY", max_length=12),
        expiry: str | None = Query(None, max_length=10),
        deps: MarketDeps = Depends(get_market_deps),
    ):
        return await _respond(lambda: options_snapshot.get_options_snapshot(deps, request, underlying, expiry))

    @target.get("/global")
    async def market_global(deps: MarketDeps = Depends(get_market_deps)):
        return await _respond(lambda: global_markets.get_global(deps))

    @target.get("/calendar")
    async def market_calendar(
        from_: str | None = Query(None, alias="from", max_length=10),
        to: str | None = Query(None, max_length=10),
        countries: str | None = Query("IN,US", max_length=120),
        importance: str | None = Query("high,medium", max_length=40),
        deps: MarketDeps = Depends(get_market_deps),
    ):
        return await _respond(lambda: calendar_mod.get_calendar(deps, from_, to, countries, importance))


_register(router)
_register(worker_router)


@router.get("/zerodha/{feed}")
async def market_zerodha(feed: zerodha.Feed, deps: MarketDeps = Depends(get_market_deps)):
    return await _respond(lambda: zerodha.get_feed(deps, feed))

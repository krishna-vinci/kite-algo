from __future__ import annotations

import asyncio
import logging
from functools import partial

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.broker_api.instruments.instruments_repository import InstrumentsRepository
from backend.broker_api.options.options_sessions import OptionsSessionManager
from backend.broker_api.session.kite_session import get_session_account_id
from backend.app.database import SessionLocal
from backend.market.cache import Fetched
from backend.market.deps import MarketDeps, get_market_deps
from backend.market.envelope import MarketSourceUnavailable
from backend.market.option_chain_data import (
    DEFAULT_WINDOW,
    MAX_WINDOW,
    build_iv_smile,
    build_oi_profile,
    enrich_chain,
)
from backend.options.market.freshness import OPTION_CHAIN_UNAVAILABLE
from backend.options.market.service import OptionsMarketService
from backend.options.strategy.ready_made import (
    READY_MADE_STRUCTURES, ReadyMadeRequest, build_ready_made, kite_margin_loader, with_margin,
)

router = APIRouter(prefix="/api/options", tags=["Options"])

logger = logging.getLogger(__name__)


class OptionsSessionItemPayload(BaseModel):
    underlying: str = Field(min_length=1)
    # ATM±window per expiry; far expiries widen up to FAR_WINDOW_MAX (30).
    window: int = Field(default=12, ge=1, le=30)
    cadence_sec: int = Field(default=5, ge=1, le=3600)


class OptionsSessionsStartPayload(BaseModel):
    replace: bool = False
    items: list[OptionsSessionItemPayload]


def get_options_session_manager(request: Request):
    # Request is the HTTP dependency; bootstrap passes the app itself so the
    # live dispatcher can lazily resolve the same process-wide option source.
    app = getattr(request, "app", request)
    if not hasattr(app.state, "options_session_manager"):
        market_data_runtime = getattr(app.state, "market_data_runtime", None)
        if market_data_runtime is None:
            raise HTTPException(status_code=503, detail="Market runtime not available")
        instrument_repo = InstrumentsRepository(db=SessionLocal)
        app.state.options_session_manager = OptionsSessionManager(
            market_data_runtime,
            instrument_repo,
        )
    return app.state.options_session_manager


async def ensure_option_session(manager, underlying: str) -> bool:
    """ONE best-effort, idempotent session start for a read or admission path.

    The manager only starts underlyings it recognizes and is a no-op when the
    session already exists, so a miss costs at most one start. A failed start
    returns ``False`` (logging a warning) instead of raising, so the caller's own
    refusal/response path is never masked by the start attempt.
    """
    ensure = getattr(manager, "ensure_session", None)
    if ensure is None:
        return False
    try:
        return bool(await ensure(underlying))
    except Exception:  # noqa: BLE001 - a failed start must not mask the refusal
        logger.warning("Option session ensure failed for %s", underlying, exc_info=True)
        return False


#: A first read for an underlying with no session waits this long for its start.
OPTION_SESSION_READY_TIMEOUT_S = 8.0
OPTION_SESSION_RETRY_AFTER_S = 2

_SESSION_ENSURE_TASKS: set[asyncio.Task] = set()


async def _ensure_option_session_ready(manager, underlying: str) -> bool:
    """Start the session if needed, waiting at most ``OPTION_SESSION_READY_TIMEOUT_S``.

    Returns ``True`` when the ensure is still pending at the deadline. The task
    is left running so a slow start finishes in the background instead of being
    cancelled half-way through ``OptionsSession.start``.
    """
    task = asyncio.create_task(ensure_option_session(manager, underlying))
    _SESSION_ENSURE_TASKS.add(task)

    def _finished(done: asyncio.Task) -> None:
        _SESSION_ENSURE_TASKS.discard(done)
        if not done.cancelled():
            done.exception()

    task.add_done_callback(_finished)
    done, _ = await asyncio.wait((task,), timeout=OPTION_SESSION_READY_TIMEOUT_S)
    if done:
        return False
    logger.info(
        "Option session for %s not ready within %.1fs; continuing without waiting",
        underlying,
        OPTION_SESSION_READY_TIMEOUT_S,
    )
    return True


def _with_session_retry_after(exc: HTTPException) -> HTTPException:
    if not isinstance(exc.detail, dict):
        return exc
    return HTTPException(
        status_code=exc.status_code,
        detail={**exc.detail, "retry_after_s": OPTION_SESSION_RETRY_AFTER_S},
        headers=exc.headers,
    )


async def _session_scoped_read(manager, underlying: str, read):
    """Wait for the option session, then run one synchronous session-scoped read."""
    timed_out = await _ensure_option_session_ready(manager, underlying)
    try:
        return read()
    except HTTPException as exc:
        if timed_out and exc.status_code in (404, 503):
            retryable = _with_session_retry_after(exc)
            if retryable is not exc:
                raise retryable from exc
        raise


@router.post("/sessions")
async def start_option_sessions(
    payload: OptionsSessionsStartPayload,
    manager=Depends(get_options_session_manager),
):
    await manager.start_sessions(
        [item.model_dump() for item in payload.items],
        replace=payload.replace,
    )
    return {"status": "ok", "watchlist": manager.get_watchlist()}


@router.get("/ready-made/structures")
async def list_ready_made_structures():
    return {"structures": READY_MADE_STRUCTURES}


@router.post("/ready-made/preview")
async def preview_ready_made(
    payload: ReadyMadeRequest,
    request: Request,
):
    account = None
    if getattr(request.state, "app_user", None) is not None:
        account = await asyncio.to_thread(_owner_margin_scope)
    return await ready_made_preview(request, payload, margin_account=account)


def _owner_margin_scope() -> str | None:
    try:
        with SessionLocal() as session:
            return get_session_account_id(session, "system")
    except Exception:
        logger.warning("Unable to resolve the system account for option margin preview", exc_info=True)
        return None


async def ready_made_preview(request: Request, payload: ReadyMadeRequest, *, margin_account: str | None = None):
    try:
        manager = get_options_session_manager(request)
    except HTTPException as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": OPTION_CHAIN_UNAVAILABLE, "message": "Option market runtime is unavailable."},
        ) from exc
    await ensure_option_session(manager, payload.underlying)
    # An expiry outside the streamed tiers is fetched once through the quote batcher.
    fetch = getattr(manager, "ensure_expiry_data", None)
    if callable(fetch):
        expiries = {payload.expiry} | {leg.expiry for leg in (payload.legs or []) if getattr(leg, "expiry", None)}
        for expiry in expiries:
            await fetch(payload.underlying, expiry)
    result = build_ready_made(OptionsMarketService(manager), payload)
    if margin_account is None:
        return result
    # The broker margin read is a network call: keep it off the event loop.
    loader = partial(kite_margin_loader, account_scope=margin_account)
    return await asyncio.to_thread(with_margin, result, loader, account_scope=margin_account)


@router.get("/underlyings/{underlying}/session")
async def get_option_session(
    underlying: str,
    manager=Depends(get_options_session_manager),
):
    return await _session_scoped_read(
        manager, underlying, lambda: OptionsMarketService(manager).get_session(underlying)
    )


@router.get("/underlyings/{underlying}/expiries")
async def list_option_expiries(
    underlying: str,
    manager=Depends(get_options_session_manager),
):
    return await _session_scoped_read(
        manager, underlying, lambda: OptionsMarketService(manager).list_expiries(underlying)
    )


@router.get("/underlyings/{underlying}/chain")
async def get_option_chain(
    underlying: str,
    expiry: str | None = None,
    window: int = Query(DEFAULT_WINDOW, ge=1, le=MAX_WINDOW),
    manager=Depends(get_options_session_manager),
    deps: MarketDeps = Depends(get_market_deps),
):
    chain = await _session_scoped_read(
        manager, underlying, lambda: OptionsMarketService(manager).get_chain(underlying, expiry)
    )
    # OI change, volume, change %, bid/ask for the strikes around ATM (batched Kite quotes).
    return await enrich_chain(deps, chain["underlying"], chain, window)


@router.get("/underlyings/{underlying}/analytics/oi-profile")
async def get_option_oi_profile(
    underlying: str,
    expiry: str | None = None,
    window: int = Query(DEFAULT_WINDOW, ge=1, le=MAX_WINDOW),
    manager=Depends(get_options_session_manager),
    deps: MarketDeps = Depends(get_market_deps),
):
    chain = await _session_scoped_read(
        manager, underlying, lambda: OptionsMarketService(manager).get_chain(underlying, expiry)
    )
    return await build_oi_profile(deps, chain["underlying"], chain, window)


@router.get("/underlyings/{underlying}/analytics/iv-smile")
async def get_option_iv_smile(
    underlying: str,
    expiries: str | None = Query(None, max_length=40),
    manager=Depends(get_options_session_manager),
    deps: MarketDeps = Depends(get_market_deps),
):
    requested = [e.strip() for e in (expiries or "").split(",") if e.strip()]
    if len(requested) > 2:
        raise HTTPException(status_code=422, detail={"code": "OPTION_INVALID_EXPIRIES", "message": "at most 2 expiries"})
    service = OptionsMarketService(manager)
    normalized = service._normalize_underlying(underlying)
    market_open = await deps.is_market_open()

    async def fetch():
        data = await build_iv_smile(service, manager, normalized, requested or None)
        if not any(e["available"] for e in data["expiries"]):
            raise MarketSourceUnavailable("kite", "no implied volatility available")
        return Fetched(data, data["warnings"])

    try:
        result = await deps.cache.get_or_fetch(
            f"ivsmile:{normalized}:{','.join(requested)}", 5 if market_open else 600, fetch, source="kite"
        )
    except MarketSourceUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": OPTION_CHAIN_UNAVAILABLE, "message": f"IV smile unavailable: {exc}"},
        ) from exc
    return {**result.data, "stale": bool(result.stale or not market_open), "warnings": result.warnings}


@router.get("/underlyings/{underlying}/analytics/pcr")
async def get_option_pcr(
    underlying: str,
    expiry: str | None = None,
    manager=Depends(get_options_session_manager),
):
    return await _session_scoped_read(
        manager, underlying, lambda: OptionsMarketService(manager).get_pcr(underlying, expiry)
    )


@router.get("/underlyings/{underlying}/analytics/max-pain")
async def get_option_max_pain(
    underlying: str,
    expiry: str | None = None,
    manager=Depends(get_options_session_manager),
):
    return await _session_scoped_read(
        manager, underlying, lambda: OptionsMarketService(manager).get_max_pain(underlying, expiry)
    )

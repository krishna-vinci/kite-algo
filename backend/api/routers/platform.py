"""Platform control plane: live settings, platform status, approvals inbox.

Owner surfaces that span every hosted strategy:

``GET/PUT /api/platform/live-settings``
    Which live lanes may take NEW exposure. ``HOSTED_LIVE_ENABLED`` stays a
    read-only master switch (this router can never arm live trading), the lane
    map is persisted with an append-only audit row, and a lane closed here never
    blocks a reduction, an exit, the MIS square-off, repair or flatten.

``GET /api/platform/status``
    One honest state per component (broker, market data, strategy runner) plus
    the derived ``live``/``paper`` mode. A component with no evidence reports
    ``unknown``/``down`` rather than being guessed from a neighbour.

``GET /api/platform/readiness``
    Live entry readiness and the evidence for each check.

``GET /api/platform/portfolio``, ``GET /api/platform/strategies``
    Read-only documents for the owner's Home, Portfolio and Strategies pages.

``GET /api/strategies/approvals/pending``
    Every execution request awaiting THIS owner's decision, across strategies.
    Approve/reject keep using the existing
    ``POST /api/strategies/{id}/execution-requests/{rid}/approve|reject`` routes;
    this route only reads.

Auth is cookie-only (``require_app_user``, the same server-derived ``app:<user>``
owner the hosted-strategy router uses); the PUT additionally enforces the
same-origin assertion every other cookie-authenticated mutation uses, since
``SameSite=None`` on HTTPS removes the cookie defense. No worker token opens any
route here.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel

from fastapi import APIRouter, Depends, HTTPException, Request

from backend.api.routers.strategies import require_strategy_owner
from backend.api.schemas.platform import (
    KillSwitchJobOutcome,
    KillSwitchWaitingJob,
    KillSwitchRequest,
    KillSwitchResponse,
    KillSwitchStrategyProgress,
    PendingApprovalRow,
    PendingApprovalsResponse,
    PlatformAccountView,
    PlatformBrokerStatus,
    PlatformLanes,
    PlatformLiveSettingsResponse,
    PlatformLiveSettingsUpdateRequest,
    PlatformLiveStatus,
    PlatformMarketDataStatus,
    PlatformOptionsSessionStatus,
    PlatformOptionsSettingsResponse,
    PlatformOptionsSettingsUpdateRequest,
    PlatformRiskStatus,
    PlatformRuntimeStatus,
    PlatformStatusResponse,
    PlatformStrategyRunnerStatus,
)
from backend.api.services.csrf import enforce_same_origin
from backend.api.services.kill_switch import (
    KillSwitchRefusal,
    KillSwitchService,
)
from backend.platform import trading_readiness
from backend.platform.settings import (
    LIVE_LANE_KEYS,
    InvalidLossPolicy,
    StaleLiveSettings,
    SettingsUnavailable,
    read_live_settings,
    update_live_settings,
)
from backend.platform.options_settings import (
    AVAILABLE_OPTION_UNDERLYINGS,
    OptionsSettings,
    read_options_settings,
    update_options_settings,
)
from backend.platform.status import (
    broker_account_view,
    platform_account_scope,
    platform_status_view,
    watchdog_view,
)
from backend.strategies import corporate_actions
from backend.strategies.execution_requests import ExecutionRequestService
from backend.strategies.live_settings import hosted_live_enabled

router = APIRouter(tags=["Platform control plane (operator)"])

__all__ = ["router"]


class CorporateActionConfirmation(BaseModel):
    ratio: str


#: The cross-strategy approvals inbox. Deliberately a LITERAL path under
#: ``/strategies``: it is registered before the hosted-strategy router (see
#: ``backend.api.routers.ALL_ROUTERS``) so no ``/{strategy_id}`` pattern can ever
#: be considered first for it.
PENDING_APPROVALS_PATH = "/strategies/approvals/pending"


def _platform_db(request: Request):
    """Sessionmaker for the platform tables (injectable for tests)."""
    factory = getattr(request.app.state, "platform_session_factory", None)
    if factory is not None:
        return factory
    from backend.app.database import SessionLocal

    return SessionLocal


def _settings_response(*, session_factory: Any) -> PlatformLiveSettingsResponse:
    source = os.environ
    try:
        persisted = read_live_settings(session_factory, strict=True)
        mode = persisted.account_daily_loss_mode if persisted else "disabled"
    except SettingsUnavailable:
        persisted, mode = None, "unknown"
    if persisted is not None:
        lanes = PlatformLanes(**persisted.lanes)
        lanes_source = "db"
        updated_at = persisted.updated_at
        updated_by = persisted.updated_by
    else:
        # No stored row: the deployment's own env allowlist is what the live
        # path is honouring, so that (and not "nothing") is what is reported.
        from backend.strategies.live_service import enabled_live_lanes

        open_lanes = set(enabled_live_lanes(source))
        lanes = PlatformLanes(**{lane: (lane in open_lanes) for lane in LIVE_LANE_KEYS})
        lanes_source = "env"
        updated_at = None
        updated_by = None
    return PlatformLiveSettingsResponse(
        live_enabled=hosted_live_enabled(source),
        lanes=lanes,
        lanes_source=lanes_source,
        account_daily_loss_mode=mode,
        account_daily_loss_cap_inr=(
            persisted.account_daily_loss_cap_inr if persisted is not None else None
        ),
        account=PlatformAccountView(**broker_account_view(session_factory)),
        updated_at=updated_at,
        updated_by=updated_by,
    )


@router.get("/platform/live-settings", response_model=PlatformLiveSettingsResponse)
def get_live_settings(
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    """The lane policy in force right now, and where it came from."""
    return _settings_response(session_factory=session_factory)


@router.get("/platform/corporate-actions")
def list_corporate_actions(
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    return {"cases": corporate_actions.list_open(session_factory, owner)}


@router.post("/platform/corporate-actions/{case_id}/confirm")
def confirm_corporate_action(
    request: Request,
    case_id: UUID,
    payload: CorporateActionConfirmation,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    enforce_same_origin(request)
    return corporate_actions.resolve(session_factory, owner, case_id, payload.ratio)


@router.post("/platform/corporate-actions/{case_id}/dismiss")
def dismiss_corporate_action(
    request: Request,
    case_id: UUID,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    enforce_same_origin(request)
    return corporate_actions.resolve(session_factory, owner, case_id)


@router.put("/platform/live-settings", response_model=PlatformLiveSettingsResponse)
def update_live_settings_route(
    request: Request,
    payload: PlatformLiveSettingsUpdateRequest,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    """Persist the lane policy and audit the change.

    The master switch is NOT editable here, and the written row can only ever
    narrow what the deployment already allows: ``HOSTED_LIVE_ENABLED`` still has
    to be on for any live execution to happen.
    """
    enforce_same_origin(request)
    try:
        update_live_settings(
            payload.lanes.model_dump(),
            actor_id=owner,
            reason=payload.reason,
            require_explicit_mode=True,
            session_factory=session_factory,
            **payload.model_dump(exclude_unset=True, exclude={"lanes", "reason"}),
        )
    except StaleLiveSettings as exc:
        raise HTTPException(409, str(exc)) from exc
    except InvalidLossPolicy as exc:
        raise HTTPException(422, str(exc)) from exc
    return _settings_response(session_factory=session_factory)


def _options_settings_response(
    request: Request, settings: OptionsSettings
) -> PlatformOptionsSettingsResponse:
    manager = getattr(request.app.state, "options_session_manager", None)
    sessions = []
    if manager is not None:
        status = getattr(manager, "get_session_status", None)
        if callable(status):
            sessions = [PlatformOptionsSessionStatus(**item) for item in status()]
    return PlatformOptionsSettingsResponse(
        always_on=settings.always_on,
        available_underlyings=list(AVAILABLE_OPTION_UNDERLYINGS),
        cadence_sec=settings.cadence_sec,
        tick_driven=settings.tick_driven,
        min_interval_sec=settings.min_interval_sec,
        idle_stop_minutes=settings.idle_stop_minutes,
        source=settings.source,
        updated_at=settings.updated_at,
        updated_by=settings.updated_by,
        sessions=sessions,
    )


@router.get(
    "/platform/options-settings", response_model=PlatformOptionsSettingsResponse
)
def get_options_settings(
    request: Request,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    return _options_settings_response(
        request, read_options_settings(session_factory=session_factory)
    )


@router.put(
    "/platform/options-settings", response_model=PlatformOptionsSettingsResponse
)
async def update_options_settings_route(
    request: Request,
    payload: PlatformOptionsSettingsUpdateRequest,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    enforce_same_origin(request)
    settings = update_options_settings(
        always_on=payload.always_on,
        cadence_sec=payload.cadence_sec,
        tick_driven=payload.tick_driven,
        min_interval_sec=payload.min_interval_sec,
        idle_stop_minutes=payload.idle_stop_minutes,
        actor_id=owner,
        reason=payload.reason,
        session_factory=session_factory,
    )
    manager = getattr(request.app.state, "options_session_manager", None)
    if manager is not None:
        apply_settings = getattr(manager, "apply_settings", None)
        if callable(apply_settings):
            await apply_settings(settings)
    return _options_settings_response(request, settings)


@router.get("/platform/status", response_model=PlatformStatusResponse)
async def get_platform_status(
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    """Broker, market-data and runner state, plus the derived live/paper mode."""
    body = await platform_status_view(session_factory=session_factory)
    from backend.app.monitor import get_components

    app_meta = (get_components().get("app") or {}).get("meta") or {}
    return PlatformStatusResponse(
        mode=body["mode"],
        broker=PlatformBrokerStatus(**body["broker"]),
        market_data=PlatformMarketDataStatus(**body["market_data"]),
        strategy_runner=PlatformStrategyRunnerStatus(**body["strategy_runner"]),
        live=PlatformLiveStatus(**body["live"]),
        risk=PlatformRiskStatus(**body["risk"]),
        runtime=PlatformRuntimeStatus(
            loop_lag_ms=app_meta.get("loop_lag_ms") or {"p50": 0.0, "p99": 0.0}
        ),
    )


@router.get("/platform/watchdog")
async def get_platform_watchdog(
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
) -> dict:
    """Read-only evidence for the host timer, independent of live admission."""
    return await watchdog_view(session_factory)


@router.get("/platform/telemetry")
def get_platform_telemetry(
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
) -> dict:
    from backend.platform.telemetry import telemetry_view

    account = platform_account_scope(session_factory)
    if not account:
        raise HTTPException(status_code=503, detail="Platform account unavailable")
    return telemetry_view(
        session_factory, now=datetime.now(timezone.utc), owner_id=owner, account_id=account
    )


@router.get("/platform/readiness")
async def get_trading_readiness(owner: str = Depends(require_strategy_owner)) -> dict:
    snapshot = await trading_readiness.current()
    return {
        "checked_at": snapshot.checked_at,
        "entry_open": snapshot.entry_open,
        "failing": snapshot.failing,
        "checks": trading_readiness.checks_view(snapshot.checks),
    }


def _read_portfolio(session_factory: Any) -> dict:
    from backend.broker_api.session.kite_session import build_kite_client, get_system_access_token
    from backend.platform.owner_views import build_portfolio, portfolio_cache

    account = platform_account_scope(session_factory)
    with session_factory() as db:
        token = get_system_access_token(db)
    if not account or not token:
        raise HTTPException(503, "Kite is not connected")
    kite = build_kite_client(token, session_id="system")
    value = portfolio_cache.read(
        account,
        lambda: build_portfolio(kite, account_id=account, session_factory=session_factory),
    )
    if value is None:
        raise HTTPException(503, "Kite did not answer")
    return value


@router.get("/platform/portfolio")
def get_portfolio(
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
) -> dict:
    """Funds, holdings, positions and today's orders, with the owning strategy."""
    return _read_portfolio(session_factory)


@router.get("/platform/strategies")
def get_strategies_overview(
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
) -> dict:
    """Every strategy's state, next run, holding and result in one read."""
    from backend.api.routers.strategies import _schedule_mapping
    from backend.platform.owner_views import strategies_overview
    from backend.strategies.scheduling import next_occurrence

    now = datetime.now(timezone.utc)

    def next_run(schedule: Any):
        following = next_occurrence(_schedule_mapping(schedule), now=now)
        return following.due_at if following is not None else None

    return strategies_overview(owner, session_factory=session_factory, next_run=next_run)


@router.get("/platform/strategies/{strategy_id}/practice-holdings")
def get_practice_holdings(
    strategy_id: str,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
) -> dict:
    """Read the Practice book without requiring a connected broker portfolio."""
    from backend.platform.owner_views import practice_holdings
    from backend.strategies.repository import SqlAlchemyStrategyRepository

    strategy = SqlAlchemyStrategyRepository(session_factory).get_strategy(owner, strategy_id)
    if strategy is None or strategy.default_execution_mode != "paper":
        raise HTTPException(404, "Practice setup not found")
    with session_factory() as db:
        return practice_holdings(db, strategy)


@router.get("/platform/strategies/{strategy_id}/reports")
def get_strategy_reports(
    strategy_id: str,
    mode: Literal["paper", "live", "dry_run"],
    job_id: str | None = None,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
) -> dict:
    """Latest optional panels for the selected setup run, never raw worker state."""
    from backend.platform.strategy_reports import strategy_reports

    with session_factory() as db:
        return strategy_reports(db, owner, strategy_id, mode, job_id)


@router.get("/platform/strategies/{strategy_id}/trades")
def get_strategy_trades(
    strategy_id: str,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
) -> dict:
    """The trades that make up one strategy's own book, newest first."""
    from backend.platform.owner_views import strategy_trades
    from backend.strategies.repository import SqlAlchemyStrategyRepository

    strategy = SqlAlchemyStrategyRepository(session_factory).get_strategy(owner, strategy_id)
    if strategy is None:
        raise HTTPException(404, "Strategy not found")
    return {"strategy_id": strategy_id, "trades": strategy_trades(session_factory, strategy)}


class WriteClaimResolution(BaseModel):
    outcome: Literal["never_created", "accepted_children_only"]
    reason: str
    evidence: str


@router.get("/platform/write-claims")
def list_write_claims(
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    from backend.broker_api.orders.admission import list_open_claims

    with session_factory() as db:
        return {"claims": list_open_claims(db)}


@router.post("/platform/write-claims/{claim_id}/resolve")
def resolve_write_claim(
    claim_id: str,
    payload: WriteClaimResolution,
    request: Request,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    from backend.broker_api.orders.admission import resolve_claim
    from backend.broker_api.session.kite_session import build_kite_client, get_system_access_token

    enforce_same_origin(request)
    if not payload.reason.strip() or not payload.evidence.strip():
        raise HTTPException(422, "Reason and evidence are required")
    with session_factory() as db:
        token = get_system_access_token(db)
    if not token:
        raise HTTPException(503, "BROKER_ORDER_BOOK_UNAVAILABLE")
    kite = build_kite_client(token, session_id="system")
    return resolve_claim(session_factory, kite, claim_id, actor=owner, **payload.model_dump())


@router.get(PENDING_APPROVALS_PATH, response_model=PendingApprovalsResponse)
def list_pending_approvals(
    limit: int = 100,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    """Every execution request awaiting this owner's decision, newest first."""
    service = ExecutionRequestService(session_factory=session_factory)
    rows = service.list_pending_for_owner(owner, limit=max(1, min(int(limit), 500)))
    return PendingApprovalsResponse(
        items=[PendingApprovalRow(**row) for row in rows],
        count=len(rows),
    )


# ---------------------------------------------------------------------------
# Kill switch (stop everything, flatten everything, close every lane)
# ---------------------------------------------------------------------------


def _kill_switch_service(
    request: Any, session_factory: Any
) -> KillSwitchService:
    """Use the platform account-close service for live and owner Flatten for paper."""
    from backend.api.routers.strategy_owner_actions import build_owner_actions_service
    from backend.strategies.repository import SqlAlchemyStrategyRepository

    repo = SqlAlchemyStrategyRepository(session_factory)

    async def flatten(scope: Any, *, reason: str, actor: str) -> dict:
        service = build_owner_actions_service(
            request,
            session_factory,
            repo,
            strategy_id=str(scope["strategy_id"]),
            owner=str(actor),
        )
        return await service.flatten(
            scope,
            reason=str(reason or ""),
            stop_evaluator=True,
            actor=str(actor),
        )

    def flatten_status(scope: Any) -> Any:
        service = build_owner_actions_service(
            request,
            session_factory,
            repo,
            strategy_id=str(scope["strategy_id"]),
            owner=str(scope.get("owner_id") or ""),
        )
        try:
            return service.flatten_status(scope)
        except HTTPException as exc:
            if int(exc.status_code) == 404:
                return None
            raise

    return KillSwitchService(
        session_factory=session_factory,
        repository=repo,
        flatten=flatten,
        flatten_status=flatten_status,
        account_close=getattr(request.app.state, "account_close_service", None),
    )


def _kill_switch_body(result: Any) -> KillSwitchResponse:
    return KillSwitchResponse(
        operation_id=str(result.get("operation_id") or ""),
        status=str(result.get("status") or ""),
        idempotent=bool(result.get("idempotent")),
        actor_id=result.get("actor_id"),
        reason=str(result.get("reason") or ""),
        created_at=result.get("created_at"),
        strategies=[
            KillSwitchStrategyProgress(**row)
            for row in (result.get("strategies") or [])
        ],
        jobs=[KillSwitchJobOutcome(**row) for row in (result.get("jobs") or [])],
        waiting_on_jobs=[KillSwitchWaitingJob(**row) for row in (result.get("waiting_on_jobs") or [])],
        lanes_closed=result.get("lanes_closed"),
        account_close=result.get("account_close"),
        live_state=result.get("live_state", "active"),
        ended_by_owner=result.get("ended_by_owner"),
    )


@router.post("/platform/kill-switch", response_model=KillSwitchResponse)
async def start_kill_switch(
    request: Request,
    payload: KillSwitchRequest,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    """Stop every running job, flatten every exposed book, close every live lane.

    The bodied confirmation (``"FLATTEN ALL"``) is the operator's explicit
    intent; without it nothing moves. The operation is durable before any work
    runs, so a second POST while it is still open returns the SAME operation
    rather than starting a parallel one.
    """
    enforce_same_origin(request)
    service = _kill_switch_service(request, session_factory)
    try:
        result = await service.start(
            owner=str(owner),
            reason=str(payload.reason or ""),
            confirm=str(payload.confirm or ""),
        )
    except KillSwitchRefusal as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.as_detail()) from exc
    return _kill_switch_body(result)


@router.get("/platform/kill-switch", response_model=KillSwitchResponse)
def inspect_kill_switch(
    request: Request,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_platform_db),
):
    """The latest kill-switch operation and its per-strategy progress, or 404."""
    service = _kill_switch_service(request, session_factory)
    result = service.latest()
    if result is None:
        raise HTTPException(
            status_code=404,
            detail={
                "rejection_reason": "KILL_SWITCH_OPERATION_NONE",
                "message": "no kill-switch operation has been run",
            },
        )
    return _kill_switch_body(result)


class AccountCloseRequest(BaseModel):
    confirm_token: str
    reason: str


def _account_close_service(request):
    service = getattr(request.app.state, "account_close_service", None)
    if service is None:
        raise HTTPException(503, "ACCOUNT_CLOSE_UNAVAILABLE")
    return service


@router.get("/platform/account-close/preview")
async def preview_account_close(request: Request, owner: str = Depends(require_strategy_owner)):
    return await _account_close_service(request).preview(str(owner))


@router.post("/platform/account-close", status_code=202)
async def start_account_close(request: Request, payload: AccountCloseRequest,
                              owner: str = Depends(require_strategy_owner)):
    enforce_same_origin(request)
    reason = payload.reason.strip()
    if not reason or len(reason) > 1000:
        raise HTTPException(422, "ACCOUNT_CLOSE_REASON_REQUIRED")
    return await _account_close_service(request).submit(str(owner), payload.confirm_token, reason)


@router.get("/platform/account-close/active")
async def get_active_account_close(request: Request, owner: str = Depends(require_strategy_owner)):
    return await _account_close_service(request).active()


@router.get("/platform/account-close/{operation_id}")
async def get_account_close(operation_id: str, request: Request, owner: str = Depends(require_strategy_owner)):
    return await _account_close_service(request).status(operation_id)

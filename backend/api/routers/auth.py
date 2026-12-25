from decimal import Decimal
from typing import Any, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app import admin_credentials
from backend.app.auth import (
    LOGIN_UNAVAILABLE,
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    AdminSetupRequired,
    AppUser,
    _allow_insecure_dev_auth_defaults,
    authenticate_admin,
    clear_auth_cookies,
    get_configured_app_username,
    get_optional_app_user,
    get_refresh_user,
    hash_password,
    issue_auth_cookies,
    legacy_credential_configured,
    require_app_user,
)
from backend.app.config import get_allowed_cors_origins
from backend.broker_api import broker_api
from backend.broker_api.session.kite_session import KiteSession
from backend.app.database import get_db
from backend.options.execution.option_strategy_store import OptionStrategyStore
from backend.app.monitor import get_components, get_meta
from backend.options.execution.runtime_updates import apply_protection_patch, build_option_run_capabilities, build_option_run_summary_fields


router = APIRouter()


def _build_system_broker_status(request: Request, db: Session) -> dict:
    meta = get_meta()
    broker_meta = meta.get("daily_broker_login", {}) or {}
    scheduler_meta = meta.get("daily_token_scheduler", {}) or {}
    scheduler_component = get_components().get("daily_token_scheduler", {}) or {}
    gate_ready = bool(getattr(getattr(request.app.state, "daily_token_ready", None), "is_set", lambda: False)())

    system_session = db.query(KiteSession).filter_by(session_id="system").first()
    raw_status = str(broker_meta.get("status") or scheduler_component.get("status") or "unknown").lower()
    scheduler_status = str(scheduler_component.get("status") or "unknown").lower()

    if scheduler_status == "running":
        status = "reconnecting"
    elif raw_status == "degraded":
        status = "degraded"
    elif system_session and gate_ready:
        status = "connected"
    elif system_session:
        status = "reconnecting"
    else:
        status = "disconnected"

    token_suffix = None
    if system_session and getattr(system_session, "access_token", None):
        token_suffix = system_session.access_token[-6:]
    elif broker_meta.get("token_suffix"):
        token_suffix = broker_meta.get("token_suffix")

    return {
        "connected": status == "connected",
        "status": status,
        "mode": "system",
        "automation": {
            "enabled": True,
            "requires_manual_totp_entry": False,
        },
        "system_session": {
            "present": system_session is not None,
            "updated_at": system_session.created_at.isoformat() if system_session and system_session.created_at else None,
            "token_suffix": token_suffix,
        },
        "last_login": {
            "last_success_at": broker_meta.get("last_success_at"),
            "last_failure_at": broker_meta.get("last_failure_at"),
            "last_error": broker_meta.get("last_error"),
            "attempts": broker_meta.get("attempts"),
        },
        "scheduler": {
            "status": scheduler_status,
            "detail": scheduler_component.get("detail"),
            "next_run": scheduler_meta.get("next_run"),
            "sleep_seconds": scheduler_meta.get("sleep_seconds"),
            "last_heartbeat": scheduler_component.get("last_heartbeat") or scheduler_meta.get("last_heartbeat"),
        },
        "gate": {
            "ready": gate_ready,
        },
    }


class AppLoginRequest(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class AppUserResponse(BaseModel):
    username: str
    role: str


class PaperAccountResetRequest(BaseModel):
    starting_balance: float | None = None


class PaperPracticeMoneyRequest(BaseModel):
    amount: float = Field(gt=0)


class PaperAccountUpsertRequest(BaseModel):
    starting_balance: float | None = None


class PaperStrategyExitRequest(BaseModel):
    strategy_id: str = Field(min_length=1)


class PaperStrategyRiskUpdateRequest(BaseModel):
    combined_premium_target: float | None = None
    combined_premium_stoploss: float | None = None
    basket_mtm_target: float | None = None
    basket_mtm_stoploss: float | None = None
    index_lower_boundary: float | None = None
    index_upper_boundary: float | None = None


def _signed_in(request: Request, response: Response, user: AppUser) -> dict:
    issue_auth_cookies(response, request, user)
    return {"user": {"username": user.username, "role": user.role}}


def _require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin") or ""
    if origin in get_allowed_cors_origins():
        return
    netloc = urlsplit(origin).netloc.lower()
    # A proxy may rewrite Host and keep the public one in X-Forwarded-Host.
    # A cross-site page cannot set either.
    for name in ("x-forwarded-host", "host"):
        if netloc and netloc == (request.headers.get(name) or "").split(",")[0].strip().lower():
            return
    raise HTTPException(status_code=403, detail="This request did not come from the app's own page.")


def _new_password(value: Any) -> str:
    # Checked by hand: framework validation errors echo submitted values.
    if isinstance(value, str) and MIN_PASSWORD_LENGTH <= len(value) <= MAX_PASSWORD_LENGTH:
        try:
            value.encode("utf-8")
            return value
        except UnicodeEncodeError:
            pass
    raise HTTPException(
        status_code=400,
        detail=f"Use a password of {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters.",
    )


def _unavailable() -> HTTPException:
    return HTTPException(status_code=503, detail=LOGIN_UNAVAILABLE)


@router.post("/auth/login", tags=["Authentication"])
def app_login(payload: AppLoginRequest, request: Request, response: Response):
    try:
        version = authenticate_admin(payload.username, payload.password)
    except admin_credentials.CredentialUnavailable:
        raise _unavailable()
    except AdminSetupRequired:
        raise HTTPException(status_code=409, detail="Set up the admin password first.")
    if version is None:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    return _signed_in(request, response, AppUser(payload.username, credential_version=version))


@router.get("/auth/setup-status", tags=["Authentication"])
def app_setup_status():
    if legacy_credential_configured() or _allow_insecure_dev_auth_defaults():
        return {"setup_required": False}
    try:
        credential = admin_credentials.fresh()
    except admin_credentials.CredentialUnavailable:
        raise _unavailable()
    if credential.password_hash:
        return {"setup_required": False}
    return {"setup_required": True, "username": get_configured_app_username()}


@router.post("/auth/setup", tags=["Authentication"])
def app_setup(request: Request, response: Response, payload: dict[str, Any] = Body(...)):
    _require_same_origin(request)
    if legacy_credential_configured():
        raise HTTPException(status_code=409, detail="An admin password is already configured.")
    password = _new_password(payload.get("password"))
    code = str(payload.get("code") or "").strip()
    refused = HTTPException(status_code=403, detail="That setup code is wrong, used or expired.")
    try:
        # Checked before hashing so strangers cannot make the server do that work.
        if not admin_credentials.setup_code_is_valid(code):
            raise refused
        version = admin_credentials.consume_setup_code(code, hash_password(password))
    except admin_credentials.CredentialUnavailable:
        raise _unavailable()
    if version is None:
        raise refused
    admin_credentials.remember(version)
    return _signed_in(request, response, AppUser(get_configured_app_username(), credential_version=version))


@router.post("/auth/password", tags=["Authentication"])
def app_change_password(request: Request, response: Response, payload: dict[str, Any] = Body(...)):
    user = require_app_user(request)
    _require_same_origin(request)
    current = str(payload.get("current_password") or "")
    password = _new_password(payload.get("new_password"))
    try:
        version = authenticate_admin(get_configured_app_username(), current)
        # 400, not 401: the browser treats 401 as an ended session.
        if version is None:
            raise HTTPException(status_code=400, detail="Current password is not right.")
        if version != user.credential_version:
            raise HTTPException(status_code=401, detail="App authentication required")
        if password == current:
            raise HTTPException(status_code=400, detail="Choose a password different from the current one.")
        new_version = admin_credentials.replace_password(hash_password(password), version)
    except admin_credentials.CredentialUnavailable:
        raise _unavailable()
    except AdminSetupRequired:
        raise HTTPException(status_code=409, detail="Set up the admin password first.")
    if new_version is None:
        raise HTTPException(status_code=409, detail="The password was just changed elsewhere. Log in again.")
    admin_credentials.remember(new_version)
    return _signed_in(request, response, AppUser(user.username, user.role, new_version))


@router.post("/auth/refresh", tags=["Authentication"])
def app_refresh(request: Request, response: Response):
    return _signed_in(request, response, get_refresh_user(request))


@router.post("/auth/logout", tags=["Authentication"])
def app_logout(response: Response):
    clear_auth_cookies(response)
    return {"message": "Logged out"}


@router.get("/auth/me", response_model=AppUserResponse, tags=["Authentication"])
def app_me(request: Request):
    user = require_app_user(request)
    return AppUserResponse(username=user.username, role=user.role)


@router.get("/auth/session-status", tags=["Authentication"])
async def session_status(request: Request, db: Session = Depends(get_db)):
    user = get_optional_app_user(request)
    broker_status = _build_system_broker_status(request, db)
    broker = {
        "connected": broker_status["connected"],
        "status": broker_status["status"],
        "mode": broker_status["mode"],
        "last_login": {
            "last_success_at": broker_status["last_login"]["last_success_at"],
            "last_failure_at": broker_status["last_login"]["last_failure_at"] if user else None,
            "last_error": broker_status["last_login"]["last_error"] if user else None,
        },
        "scheduler": {
            "next_run": broker_status["scheduler"]["next_run"],
        },
    }
    market_data_runtime = getattr(request.app.state, "market_data_runtime", None)
    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    paper_market_engine = getattr(request.app.state, "paper_market_engine", None)
    daily_gate = getattr(request.app.state, "daily_token_ready", None)
    return {
        "app": {
            "authenticated": user is not None,
            "user": {"username": user.username, "role": user.role} if user else None,
            "configured_admin": get_configured_app_username(),
        },
        "broker": {
            **broker,
        },
        "runtime": {
            "components": get_components(),
            "meta": get_meta(),
            "websocket": {
                "status": market_data_runtime.get_websocket_status() if market_data_runtime else "unavailable",
                "last_order_update_at": getattr(market_data_runtime, "last_order_update_at", None),
            },
            "daily_token_gate": {
                "ready": bool(daily_gate.is_set()) if daily_gate else False,
            },
            "algo_runtime": None,
            "paper_runtime": {
                "available": paper_runtime_service is not None,
                "market_engine": paper_market_engine.status() if paper_market_engine else None,
            },
        },
    }


@router.get("/system/runtime", tags=["System"])
async def runtime_status(request: Request):
    require_app_user(request)
    market_data_runtime = getattr(request.app.state, "market_data_runtime", None)
    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    paper_market_engine = getattr(request.app.state, "paper_market_engine", None)
    daily_gate = getattr(request.app.state, "daily_token_ready", None)
    return {
        "components": get_components(),
        "meta": get_meta(),
        "websocket": {
            "status": market_data_runtime.get_websocket_status() if market_data_runtime else "unavailable",
            "last_order_update_at": getattr(market_data_runtime, "last_order_update_at", None),
        },
        "daily_token_gate": {
            "ready": bool(daily_gate.is_set()) if daily_gate else False,
        },
        "algo_runtime": None,
        "paper_runtime": {
            "available": paper_runtime_service is not None,
            "market_engine": paper_market_engine.status() if paper_market_engine else None,
        },
    }


@router.get("/system/paper/accounts/{account_scope}", tags=["System"])
async def get_paper_account_summary(request: Request, account_scope: str):
    require_app_user(request)
    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    if not paper_runtime_service:
        raise HTTPException(status_code=503, detail="Paper runtime is not available")
    return await paper_runtime_service.get_account_summary(account_scope)


@router.post("/system/paper/accounts/{account_scope}/reset", tags=["System"])
async def reset_paper_account(request: Request, account_scope: str, payload: PaperAccountResetRequest):
    require_app_user(request)
    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    paper_market_engine = getattr(request.app.state, "paper_market_engine", None)
    if not paper_runtime_service:
        raise HTTPException(status_code=503, detail="Paper runtime is not available")

    result = await paper_runtime_service.reset_account(account_scope, starting_balance=payload.starting_balance)
    if paper_market_engine:
        await paper_market_engine.sync_subscriptions()
    return result


@router.post("/system/paper/accounts/{account_scope}/practice-money", tags=["System"])
async def set_paper_practice_money(request: Request, account_scope: str, payload: PaperPracticeMoneyRequest):
    require_app_user(request)
    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    if not paper_runtime_service:
        raise HTTPException(status_code=503, detail="Paper runtime is not available")
    return await paper_runtime_service.set_practice_cash(account_scope, amount=Decimal(str(payload.amount)))


@router.post("/system/paper/accounts/{account_scope}/upsert", tags=["System"])
async def upsert_paper_account(request: Request, account_scope: str, payload: PaperAccountUpsertRequest):
    require_app_user(request)
    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    if not paper_runtime_service:
        raise HTTPException(status_code=503, detail="Paper runtime is not available")
    account = await paper_runtime_service.ensure_account(account_scope, starting_balance=payload.starting_balance)
    return {"account": account.model_dump(mode="json")}


@router.get("/system/paper/orders", tags=["System"])
async def list_paper_orders(
    request: Request,
    account_scope: str = Query(...),
    strategy_tag: Optional[str] = Query(default=None),
    algo_instance_id: Optional[str] = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
):
    require_app_user(request)
    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    if not paper_runtime_service:
        raise HTTPException(status_code=503, detail="Paper runtime is not available")
    items = await paper_runtime_service.list_orders(
        account_scope,
        strategy_tag=strategy_tag,
        algo_instance_id=algo_instance_id,
        limit=limit,
    )
    return {"items": [item.model_dump(mode="json") for item in items]}


@router.get("/system/paper/trades", tags=["System"])
async def list_paper_trades(
    request: Request,
    account_scope: str = Query(...),
    strategy_tag: Optional[str] = Query(default=None),
    algo_instance_id: Optional[str] = Query(default=None),
    limit: int = Query(default=500, ge=1, le=2000),
):
    require_app_user(request)
    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    if not paper_runtime_service:
        raise HTTPException(status_code=503, detail="Paper runtime is not available")
    items = await paper_runtime_service.list_trades(
        account_scope,
        strategy_tag=strategy_tag,
        algo_instance_id=algo_instance_id,
        limit=limit,
    )
    return {"items": [item.model_dump(mode="json") for item in items]}


@router.get("/system/paper/positions", tags=["System"])
async def list_paper_positions(
    request: Request,
    account_scope: str = Query(...),
    only_open: bool = Query(default=False),
):
    require_app_user(request)
    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    if not paper_runtime_service:
        raise HTTPException(status_code=503, detail="Paper runtime is not available")
    items = await paper_runtime_service.list_positions(account_scope, only_open=only_open)
    return {"items": [item.model_dump(mode="json") for item in items]}


@router.get("/system/paper/strategies", tags=["System"])
async def list_paper_strategies(request: Request, account_scope: str = Query(...)):
    require_app_user(request)
    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    if not paper_runtime_service:
        raise HTTPException(status_code=503, detail="Paper runtime is not available")

    summary = await paper_runtime_service.get_strategy_summary(account_scope)
    option_strategy_store = getattr(request.app.state, "option_strategy_store", None)
    if option_strategy_store is None:
        option_strategy_store = OptionStrategyStore(journal_service=getattr(request.app.state, "journal_service", None))
        request.app.state.option_strategy_store = option_strategy_store

    for strategy in summary.get("strategies", []):
        run_id = strategy.get("strategy_id")
        if not run_id:
            continue
        if str(run_id).startswith("manual:"):
            strategy["capabilities"] = {
                **dict(strategy.get("capabilities") or {}),
                "can_edit_risk": False,
                "edit_risk_reason": "Manual paper activity does not support runtime risk edits",
                "can_exit_strategy": False,
                "exit_reason": "Strategy-level exit is unavailable for manual paper activity",
                "allowed_actions": [],
                "risk_schema": [],
            }
            strategy["summary_fields"] = []
            continue
        if str(run_id).startswith("unsupported:"):
            strategy["capabilities"] = {
                **dict(strategy.get("capabilities") or {}),
                "can_edit_risk": False,
                "edit_risk_reason": "Unsupported shared positions do not support runtime risk edits",
                "can_exit_strategy": False,
                "exit_reason": strategy.get("capabilities", {}).get("exit_reason")
                or "Strategy-level exit is disabled because the open position attribution is ambiguous",
                "allowed_actions": [],
                "risk_schema": [],
            }
            strategy["summary_fields"] = []
            continue
        run = option_strategy_store.get_strategy_run(str(run_id)) if hasattr(option_strategy_store, "get_strategy_run") else option_strategy_store.get_run(str(run_id))
        if run is None:
            strategy["capabilities"] = {
                **dict(strategy.get("capabilities") or {}),
                "can_edit_risk": False,
                "edit_risk_reason": "Runtime monitoring is unavailable for this paper strategy",
                "can_exit_strategy": False,
                "exit_reason": "Strategy-level exit requires a monitored paper strategy",
                "allowed_actions": [],
                "risk_schema": [],
            }
            strategy["summary_fields"] = []
            continue
        canonical = dict(run.get("canonical_strategy") or {})
        strategy["mode"] = run.get("execution_mode") or strategy.get("mode") or "paper"
        strategy["summary_fields"] = build_option_run_summary_fields(canonical)
        strategy["capabilities"] = build_option_run_capabilities(
            run,
            canonical_strategy=canonical,
            is_open=bool(strategy.get("is_open")),
            mode=str(strategy.get("mode") or "paper"),
        )
    return summary


@router.patch("/system/paper/strategies/{strategy_id}/risk", tags=["System"])
async def update_paper_strategy_risk(
    request: Request,
    strategy_id: str,
    payload: PaperStrategyRiskUpdateRequest,
    account_scope: str = Query(default="default"),
):
    require_app_user(request)
    option_strategy_store = getattr(request.app.state, "option_strategy_store", None)
    if option_strategy_store is None:
        option_strategy_store = OptionStrategyStore(journal_service=getattr(request.app.state, "journal_service", None))
        request.app.state.option_strategy_store = option_strategy_store

    run = option_strategy_store.get_strategy_run(strategy_id) if hasattr(option_strategy_store, "get_strategy_run") else option_strategy_store.get_run(strategy_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Option strategy not found")
    if str(run.get("execution_mode") or "") != "paper":
        raise HTTPException(status_code=409, detail="Only paper strategies can be edited from this route")

    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    if not paper_runtime_service:
        raise HTTPException(status_code=503, detail="Paper runtime is not available")
    summary = await paper_runtime_service.get_strategy_summary(account_scope)
    strategy = next((item for item in summary.get("strategies", []) if str(item.get("strategy_id")) == strategy_id), None)
    if strategy is None:
        raise HTTPException(status_code=404, detail="Paper strategy summary not found")
    if not bool(strategy.get("is_open")):
        raise HTTPException(status_code=409, detail="Risk can only be edited while the strategy is open")

    patch = {field: getattr(payload, field) for field in payload.model_fields_set}
    updated = apply_protection_patch(run, patch)
    option_strategy_store.update_canonical_strategy(strategy_id, canonical_strategy=updated["canonical_strategy"])

    return {
        "strategy_id": strategy_id,
        **updated,
    }


@router.post("/system/paper/accounts/{account_scope}/exit-strategy", tags=["System"])
async def exit_paper_strategy(request: Request, account_scope: str, payload: PaperStrategyExitRequest):
    require_app_user(request)
    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    if not paper_runtime_service:
        raise HTTPException(status_code=503, detail="Paper runtime is not available")

    normalized_strategy_id = str(payload.strategy_id or "").strip()
    if normalized_strategy_id.startswith("manual:"):
        raise HTTPException(status_code=409, detail="Strategy-level exit is unavailable for manual paper activity")
    if normalized_strategy_id.startswith("unsupported:"):
        raise HTTPException(status_code=409, detail="Strategy-level exit is disabled because the open position attribution is ambiguous")

    option_strategy_store = getattr(request.app.state, "option_strategy_store", None)
    if option_strategy_store is None:
        option_strategy_store = OptionStrategyStore(journal_service=getattr(request.app.state, "journal_service", None))
        request.app.state.option_strategy_store = option_strategy_store

    strategy_run = option_strategy_store.get_strategy_run(payload.strategy_id) if hasattr(option_strategy_store, "get_strategy_run") else option_strategy_store.get_run(payload.strategy_id)
    if strategy_run is None:
        raise HTTPException(status_code=409, detail="Strategy-level exit requires a monitored paper strategy")

    result = await paper_runtime_service.exit_strategy(account_scope=account_scope, strategy_id=payload.strategy_id)

    algo_instance_id = strategy_run.get("algo_instance_id")
    if result.get("status") != "noop":
        option_strategy_store.mark_exited(payload.strategy_id, execution_result=result, algo_instance_id=algo_instance_id)
    return result


@router.get("/system/broker-login-health", tags=["System"])
def broker_login_health(request: Request, db: Session = Depends(get_db)):
    require_app_user(request)
    broker_status = _build_system_broker_status(request, db)
    return {
        **broker_status,
        "notes": [
            "Automatic login uses stored Kite credentials and TOTP secret on the backend.",
            "This avoids daily manual TOTP entry, but still depends on Zerodha's web login flow remaining compatible.",
        ],
    }


router.add_api_route("/login_kite", broker_api.headless_login, methods=["POST"], tags=["Authentication"])
router.add_api_route("/logout_kite", broker_api.logout, methods=["POST"], tags=["Authentication"])
router.add_api_route("/profile_kite", broker_api.profile, methods=["GET"], tags=["Authentication"])
router.add_api_route("/holdings_kite", broker_api.holdings, methods=["GET"], tags=["Authentication"])
router.add_api_route("/margins", broker_api.get_margins, methods=["GET"], tags=["Authentication"])

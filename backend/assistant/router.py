"""Signed-in app only. There is deliberately no worker or model-accessible mutation API."""

import asyncio
import os
from typing import Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.app.auth import require_app_user
from backend.assistant import (
    delivery,
    delivery_routes,
    market_context,
    memory_routes,
    notebook_routes,
    pi,
    preferences,
    research,
    service,
    store,
    strategy_routes,
    threads,
    watches,
    workflow_routes,
)
from backend.market.deps import get_market_deps

router = APIRouter(prefix="/api/assistant", tags=["Assistant"])


def factory():
    from backend.app.database import SessionLocal

    return SessionLocal


def owner(request: Request, response: Response, user=Depends(require_app_user)):
    response.headers["Cache-Control"] = "private, no-store"
    if request.method != "GET" and (
        request.headers.get("X-Kite-Assistant") != "1"
        or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
    ):
        raise HTTPException(403, "Use the signed-in application")
    return "app:" + user.username


def active(user=Depends(owner)):
    if os.getenv("KITE_ASSISTANT_ENABLED") != "1":
        raise HTTPException(404)
    return user


def watch_owner(user=Depends(active)):
    if not watches.enabled():
        raise HTTPException(404)
    return user


def memory_owner(user=Depends(active)):
    if not preferences.enabled():
        raise HTTPException(404)
    return user


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message_id: UUID
    thread_id: UUID
    scope: str = Field(pattern=watches.SYMBOL)
    text: str = Field(min_length=1, max_length=800)
    skill: Literal["news", "events", "breadth", "nifty"] | None = None
    model: str | None = Field(None, pattern=pi.MODEL_ID)


class Preference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: str = Field(pattern=watches.SYMBOL)


class Pause(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    paused: bool


@router.get("/status")
async def status(user=Depends(owner)):
    enabled = os.getenv("KITE_ASSISTANT_ENABLED") == "1"
    caps = await pi.request("status") if enabled else {}
    models = pi.models(caps)
    default = caps.get("default_model")
    unavailable = [model for model in pi.models({"models": caps.get("unavailable_models")}) if model in models]
    return dict(
        enabled=enabled,
        delivery=delivery.enabled(),
        chat=caps.get("chat") is True,
        jev=caps.get("jev") is True,
        watches=watches.enabled(),
        memory=enabled and preferences.enabled(),
        models=models,
        **({"unavailable_models": unavailable} if unavailable else {}),
        default_model=default if default in models else None,
    )


@router.get("/history")
def history(user=Depends(active), db=Depends(factory)):
    return {"turns": store.history(db, user)}


@router.get("/strategy-choices")
def strategy_choices(user=Depends(active), db=Depends(factory)):
    """Only list setups that this user can open in the private strategy dialog."""
    from sqlalchemy import text

    from backend.api.services.hosted_strategy_authz import authorized_account_scopes

    scopes = authorized_account_scopes()
    if not scopes:
        return {"strategies": []}
    with db() as session:
        rows = session.execute(
            text("""
                SELECT s.id, s.name
                FROM hosted_strategies h JOIN strategies s ON s.id=h.id
                  AND s.owner_id=h.owner_id AND s.account_scope=h.default_account_scope
                WHERE h.owner_id=:owner AND h.default_account_scope=ANY(:scopes)
                ORDER BY lower(s.name), s.id
            """),
            {"owner": user, "scopes": scopes},
        )
        return {"strategies": [dict(id=row.id, name=row.name) for row in rows]}


@router.delete("/history")
def clear(user=Depends(active), db=Depends(factory)):
    store.clear(db, user)
    return Response(status_code=204)


@router.get("/market-context")
async def public_context(user=Depends(active), deps=Depends(get_market_deps)):
    return await market_context.snapshot(deps, store.now())


@router.post("/turn")
async def turn(
    message: Message, request: Request, user=Depends(active), db=Depends(factory)
):
    stamp, existing = await asyncio.to_thread(store.reserve, db, user, message)
    if not stamp:
        if existing:
            return existing
        raise HTTPException(409, "Turn in progress or message ID reused")
    try:
        history = await asyncio.to_thread(
            store.history, db, user, str(message.thread_id)
        )
        async with asyncio.timeout(45):
            reply = await service.answer(message, history, get_market_deps(), db, user)
        if await request.is_disconnected():
            raise HTTPException(409, "Request cancelled")
        if not await asyncio.to_thread(
            store.finish, db, user, message.message_id, stamp, reply
        ):
            raise HTTPException(409, "History changed")
        return reply
    except (Exception, asyncio.CancelledError) as exc:
        await asyncio.to_thread(store.finish, db, user, message.message_id, stamp)
        if isinstance(exc, (HTTPException, asyncio.CancelledError)):
            raise
        raise HTTPException(503, "Assistant unavailable") from None


@router.get("/watches")
def list_watches(user=Depends(watch_owner), db=Depends(factory)):
    return store.list_watches(db, user)


@router.post("/watches")
def follow(rule: watches.Watch, user=Depends(watch_owner), db=Depends(factory)):
    return store.save_watch(db, user, rule.model_dump())


@router.patch("/watches/{watch_id}")
def pause(watch_id: str, body: Pause, user=Depends(watch_owner), db=Depends(factory)):
    if not store.update_watch(db, user, watch_id, body.paused):
        raise HTTPException(404)
    return Response(status_code=204)


@router.delete("/watches/{watch_id}")
def remove(watch_id: str, user=Depends(watch_owner), db=Depends(factory)):
    if not store.update_watch(db, user, watch_id):
        raise HTTPException(404)
    return Response(status_code=204)


@router.get("/preferences")
def preferences_list(user=Depends(memory_owner), db=Depends(factory)):
    return {"scopes": sorted(preferences.saved(db, user))}


@router.post("/preferences")
async def remember(body: Preference, user=Depends(memory_owner), db=Depends(factory)):
    if body.scope in watches.INDICES:
        raise HTTPException(422, "Choose a stock")
    try:
        await preferences.remember(db, user, body.scope)
    except (ValueError, httpx.HTTPError):
        raise HTTPException(503, "Saved locally. Memory sync unavailable.") from None
    return await asyncio.to_thread(preferences_list, user, db)


@router.delete("/preferences/{scope}")
async def forget(scope: str, user=Depends(memory_owner), db=Depends(factory)):
    try:
        await preferences.forget(db, user, scope)
    except (ValueError, httpx.HTTPError):
        raise HTTPException(503, "Could not verify removal. Please retry.") from None
    return await asyncio.to_thread(preferences_list, user, db)


router.include_router(delivery_routes.build_router(active, factory))
router.include_router(workflow_routes.build_router(watch_owner, factory))
router.include_router(threads.build_router(active, factory))
router.include_router(research.build_router(active, factory))
router.include_router(strategy_routes.build_router(active, factory))
router.include_router(memory_routes.build_router(memory_owner, factory))

router.include_router(notebook_routes.build_router(active, watch_owner, factory))

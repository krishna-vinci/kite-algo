"""Signed-in, scoped research workflows. Only server-saved previews can be confirmed."""

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.assistant import store, workflows


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_id: str = Field(pattern="^[0-9a-f]{32}$")


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)


async def _call(fn, *args):
    try:
        return await asyncio.to_thread(fn, *args)
    except workflows.Stale:
        raise HTTPException(
            409, "The preview expired or the workflow changed. Preview again."
        ) from None
    except workflows.NoCalendar:
        raise HTTPException(503, "Verified NSE calendar unavailable") from None


async def _preview(db, owner, body):
    from backend.assistant import recipes

    workflow_id = body.pop("workflow_id", None)
    version = body.pop("version", None)
    if workflow_id is not None or version is not None:
        if (
            not isinstance(workflow_id, str)
            or not workflow_id
            or type(version) is not int
            or version < 1
        ):
            raise HTTPException(422, "Provide the workflow and its current version")
    try:
        draft = await recipes.preview(db, owner, body, store.now())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    stored = await _call(
        workflows.preview, db, owner, draft["recipe"], store.now(), workflow_id, version
    )
    return {**draft, **stored}


def build_router(watch_owner, factory):
    router = APIRouter(prefix="/workflows")

    @router.get("")
    def listing(user=Depends(watch_owner), db=Depends(factory)):
        return workflows.listing(db, user)

    @router.get("/runs/{run_id}")
    def detail(run_id: str, user=Depends(watch_owner), db=Depends(factory)):
        row = workflows.result(db, user, run_id)
        if row is None:
            raise HTTPException(404)
        return row

    @router.post("/preview")
    async def preview(body: dict, user=Depends(watch_owner), db=Depends(factory)):
        return await _preview(db, user, body)

    @router.post("/confirm")
    async def confirm(
        body: Confirmation, user=Depends(watch_owner), db=Depends(factory)
    ):
        return await _call(workflows.confirm, db, user, body.preview_id, store.now())

    @router.post("/{workflow_id}/{action}")
    async def update(
        workflow_id: str,
        action: Literal["run", "clone", "archive", "pause", "resume", "promote"],
        body: Version,
        user=Depends(watch_owner),
        db=Depends(factory),
    ):
        value = await _call(
            workflows.action, db, user, workflow_id, body.version, action, store.now()
        )
        if action == "clone":
            return await _preview(db, user, {"recipe": value})
        if action == "run":
            from backend.assistant import recipes

            # Run now is an interactive sample, independent of the scheduled cursor.
            try:
                async with asyncio.timeout(60):
                    return {
                        "result": await recipes.evaluate(db, user, value, store.now(), interactive=True)
                    }
            except TimeoutError:
                raise HTTPException(
                    504, "Research timed out. Schedule unchanged."
                ) from None
        return value

    return router

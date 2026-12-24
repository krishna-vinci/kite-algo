"""Private notebook and explicit previews on the existing research scheduler."""

import asyncio
import re
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from backend.assistant import (
    notebook as notes,
    notebook_format as formats,
    notebook_reviews as reviews,
)
from backend.assistant import pi, service, store, workflows
from backend.assistant.workflow_routes import Confirmation, Version, _call
from backend.market.market_hours import IST


class Prompt(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    instruction: str = Field(min_length=1, max_length=800)


class Preview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipe: dict
    workflow_id: str | None = Field(None, pattern="^[0-9a-f]{32}$")
    version: int | None = Field(None, ge=1)


class Run(Version):
    request_id: UUID = Field(strict=False)


def _review(factory, owner, form):
    key = str(form.request_id)
    with factory.begin() as db:
        note_id = notes.replay(db, owner, key) or reviews.record(
            db, owner, key, form.day, form.period, store.now()
        )
        return notes.get(db, owner, note_id)


def _sample(factory, owner, period, now):
    with factory() as db:
        data = reviews.build(db, owner, now.astimezone(IST).date(), period, now)
        return dict(summary=data["body"], snapshots=[], gaps=[])


async def evaluate(factory, owner, recipe, now, *, scheduled=False):
    section = recipe["sections"][0]
    if section in ("day", "week", "month", "year"):
        if scheduled:
            return dict(summary="Period review saved")
        return await asyncio.to_thread(_sample, factory, owner, section, now)
    async with asyncio.timeout(60):
        return await formats.evaluate(factory, owner, recipe, now)


def generate(db, owner, key, workflow_id, version, recipe, result, now):
    if prior := notes.replay(db, owner, key):
        return prior
    day = now.astimezone(IST).date()
    template = dict(title=recipe["title"], version=version, id=workflow_id)
    section = recipe["sections"][0]
    if section in ("day", "week", "month", "year"):
        return reviews.record(db, owner, key, day, section, now, template)
    body = "\n".join([result["summary"], *result["gaps"]])
    data = notes.blank(recipe["title"], body)
    data.update(template=template, snapshots=result["snapshots"])
    return notes.save(db, owner, key, day, data, now)


def _recipe(db, owner, workflow_id, version, lock=False):
    row = db.scalar(
        text(
            """
        SELECT recipe FROM assistant_workflows WHERE owner=:owner AND id=:id AND version=:version
          AND NOT archived AND recipe->>'kind'='notebook'
    """
            + (" FOR UPDATE" if lock else "")
        ),
        dict(owner=owner, id=workflow_id, version=version),
    )
    if not row:
        raise workflows.Stale
    return row


def _start(factory, owner, workflow_id, form):
    with factory() as db:
        prior = notes.replay(db, owner, str(form.request_id))
        return prior, None if prior else _recipe(db, owner, workflow_id, form.version)


def _finish(factory, owner, workflow_id, form, result, now):
    with factory.begin() as db:
        recipe = _recipe(db, owner, workflow_id, form.version, lock=True)
        return generate(
            db,
            owner,
            str(form.request_id),
            workflow_id,
            form.version,
            recipe,
            result,
            now,
        )


def build_router(active, watch_owner, factory):
    router = APIRouter()

    @router.get("/notebook")
    def listing(
        q: str = Query("", max_length=120),
        day: date | None = None,
        offset: int = Query(0, ge=0),
        user=Depends(active),
        provider=Depends(factory),
    ):
        with provider() as db:
            return notes.listing(db, user, q, day, offset)

    @router.post("/notebook")
    def create(form: notes.Create, user=Depends(active), provider=Depends(factory)):
        return notes.write(provider, user, form)

    @router.post("/notebook/review")
    def review(form: notes.Review, user=Depends(active), provider=Depends(factory)):
        return _review(provider, user, form)

    @router.get("/notebook/{note_id}")
    def get(note_id: str, user=Depends(active), provider=Depends(factory)):
        with provider() as db:
            return notes.get(db, user, note_id)

    @router.post("/notebook/{note_id}")
    def edit(
        note_id: str, form: notes.Edit, user=Depends(active), provider=Depends(factory)
    ):
        return notes.write(provider, user, form, note_id)

    @router.get("/notebook-templates")
    def templates(user=Depends(watch_owner), provider=Depends(factory)):
        return dict(
            items=[
                w
                for w in workflows.listing(provider, user)["workflows"]
                if w["recipe"]["kind"] == "notebook"
            ]
        )

    @router.post("/notebook-templates/suggest")
    async def suggest(form: Prompt, user=Depends(watch_owner)):
        # Only the explicitly submitted instruction may leave the server, never saved content.
        try:
            local = await formats.suggest(form.instruction)
        except ValueError as exc:
            local = dict(recipe={"title": "Research note"}, gaps=[str(exc)])
        if service.private_question(form.instruction) or re.search(
            r"\b(?:strateg(?:y|ies)|password|secret|token|api[ _-]?key|bought|sold|balance|brokerage)\b|@|₹",
            form.instruction,
            re.I,
        ):
            if "sections" not in local["recipe"]:
                raise HTTPException(
                    422,
                    "Choose a daily, weekly, monthly or yearly review for private research.",
                )
            local["gaps"].append("Private requests use local rules only.")
            return local
        result = await pi.request("notebook", instruction=form.instruction)
        try:
            recipe = formats.validate(
                dict(
                    kind="notebook",
                    title=local["recipe"]["title"],
                    sections=result["sections"],
                    schedule=result["schedule"],
                    changes_only=formats.requested_changes(form.instruction),
                )
            )
            gaps = result["gaps"]
            if (
                isinstance(gaps, list)
                and len(gaps) <= 8
                and all(isinstance(g, str) and len(g) <= 240 for g in gaps)
            ):
                return dict(
                    recipe=recipe, gaps=list(dict.fromkeys(local["gaps"] + gaps))
                )
        except (KeyError, ValueError, TypeError):
            pass
        if "sections" not in local["recipe"]:
            raise HTTPException(422, local["gaps"][0])
        return local

    @router.post("/notebook-templates/preview")
    async def preview(
        form: Preview, user=Depends(watch_owner), provider=Depends(factory)
    ):
        try:
            recipe = formats.validate(form.recipe)
            if (form.workflow_id is None) != (form.version is None) or (
                not form.workflow_id and recipe["schedule"] != "manual"
            ):
                raise ValueError("Save a manual template before scheduling it.")
            sample = await evaluate(provider, user, recipe, store.now())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except TimeoutError:
            raise HTTPException(
                504, "Research timed out. Nothing was changed."
            ) from None
        stored = await _call(
            workflows.preview,
            provider,
            user,
            recipe,
            store.now(),
            form.workflow_id,
            form.version,
        )
        return dict(**stored, recipe=recipe, sample=sample)

    @router.post("/notebook-templates/confirm")
    async def confirm(
        form: Confirmation, user=Depends(watch_owner), provider=Depends(factory)
    ):
        return await _call(
            workflows.confirm, provider, user, form.preview_id, store.now(), True
        )

    @router.post("/notebook-templates/{workflow_id}/run")
    async def run(
        workflow_id: str,
        form: Run,
        user=Depends(watch_owner),
        provider=Depends(factory),
    ):
        prior, recipe = await _call(_start, provider, user, workflow_id, form)
        if prior:
            return {"id": prior}
        now = store.now()
        try:
            result = await evaluate(provider, user, recipe, now, scheduled=True)
        except TimeoutError:
            raise HTTPException(504, "Research timed out. Try again.") from None
        return {
            "id": await _call(_finish, provider, user, workflow_id, form, result, now)
        }

    return router

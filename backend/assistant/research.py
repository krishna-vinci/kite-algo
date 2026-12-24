"""Typed local research. Only interactive responses can include saved context."""

from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.assistant import (
    derivatives,
    journal_review,
    memory_learning,
    specialists,
    store,
    watches,
)


class Company(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["company"]
    symbol: str = Field(pattern=watches.SYMBOL)


class Exposure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["exposure"]


class Straddle(derivatives.Selection):
    kind: Literal["derivatives"]


async def run(factory, owner, body, now):
    kind = body["kind"]
    if kind == "derivatives":
        return await derivatives.analyze(
            factory, owner, {k: v for k, v in body.items() if k != "kind"}, now
        )
    if kind == "journal":
        return await journal_review.review(
            factory, owner, {k: v for k, v in body.items() if k != "kind"}, now
        )
    return await specialists.analyze(factory, owner, body, now)


async def contextualize(db, user, result, scope, kind):
    # Never write these rows to a workflow, shared market cache or conversation.
    card = result["card"]
    try:
        items = await memory_learning.recall(db, user, scope, kind)
    except Exception:
        card["warnings"].append("Saved context unavailable.")
        return result
    card["rows"].extend(
        dict(label=f"Saved {item['kind']} · {item['scope']}", value=item["text"])
        for item in items
    )
    return result


def build_router(active, factory):
    router = APIRouter()

    @router.post("/research")
    async def research(
        body: Annotated[Company | Exposure | Straddle, Body(discriminator="kind")],
        user=Depends(active),
        db=Depends(factory),
    ):
        try:
            result = await run(
                db, user, body.model_dump(exclude_none=True), store.now()
            )
        except ValueError:
            raise HTTPException(422, "Check the NSE symbol or option pair.") from None
        scope = (
            body.symbol
            if isinstance(body, Company)
            else "NIFTY"
            if isinstance(body, Straddle)
            else "ALL"
        )
        return await contextualize(db, user, result, scope, body.kind)

    @router.post("/journal")
    async def journal(
        body: journal_review.JournalQuery, user=Depends(active), db=Depends(factory)
    ):
        now = store.now()
        try:
            _, _, strict = journal_review.window(body, now)
            result = await journal_review.review(db, user, body, now)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if strict or body.date:
            return result
        return await contextualize(db, user, result, body.strategy or "ALL", "journal")

    return router

"""Signed-in strategy explanations. No route here can start, approve or change a trade."""

from datetime import date as Day
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.assistant import store, strategy_chat, strategy_context

Mode = Literal["paper", "live", "dry_run"]
Duty = Literal[
    "explain_decisions", "missing_evidence", "daily_exceptions", "since_entry"
]
Ref = Annotated[str, Field(min_length=1, max_length=255)]
OptionalRef = Annotated[str | None, Query(min_length=1, max_length=255)]


class Side(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strategy_id: Ref | None = None
    job_id: Ref | None = None


class Comparison(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paper: Side = Field(default_factory=Side)
    live: Side = Field(default_factory=Side)


class DutyDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Mode
    version_id: Ref
    duties: list[Duty] = Field(max_length=4)

    @field_validator("duties")
    @classmethod
    def unique(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("Choose each duty once")
        return value


class DutyConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_id: str = Field(pattern="^[0-9a-f]{32}$")


def build_router(active, factory):
    router = APIRouter(prefix="/strategies/{strategy_id}")

    @router.get("/chat")
    def chat_history(
        strategy_id: str,
        pick: Annotated[strategy_chat.Selection, Query()],
        user=Depends(active),
        db=Depends(factory),
    ):
        return strategy_chat.history(db, user, strategy_id, pick)

    @router.post("/chat")
    async def chat(
        strategy_id: str,
        body: strategy_chat.Question,
        user=Depends(active),
        db=Depends(factory),
    ):
        return await strategy_chat.ask(db, user, strategy_id, body)

    @router.post("/chat/confirm")
    def confirm_chat(
        strategy_id: str,
        body: strategy_chat.Confirmation,
        user=Depends(active),
        db=Depends(factory),
    ):
        return strategy_chat.confirm(db, user, strategy_id, body)

    @router.get("/context")
    def context(
        strategy_id: str,
        mode: Mode,
        job_id: OptionalRef = None,
        version_id: OptionalRef = None,
        evaluation_id: OptionalRef = None,
        date: Day | None = None,
        include_entry: bool = False,
        user=Depends(active),
        db=Depends(factory),
    ):
        return strategy_context.context(
            db,
            user,
            strategy_id,
            mode,
            store.now(),
            job_id=job_id,
            version_id=version_id,
            evaluation_id=evaluation_id,
            day=date,
            include_entry=include_entry,
        )

    @router.post("/compare")
    def compare(
        strategy_id: str,
        body: Comparison,
        user=Depends(active),
        db=Depends(factory),
    ):
        return strategy_context.compare(
            db, user, strategy_id, body.paper, body.live, store.now()
        )

    @router.post("/duties/preview")
    def preview(
        strategy_id: str, body: DutyDraft, user=Depends(active), db=Depends(factory)
    ):
        return strategy_context.preview_duties(
            db,
            user,
            strategy_id,
            body.mode,
            body.version_id,
            body.duties,
            store.now(),
        )

    @router.post("/duties/confirm")
    def confirm(
        strategy_id: str,
        body: DutyConfirmation,
        user=Depends(active),
        db=Depends(factory),
    ):
        return strategy_context.confirm_duties(
            db, user, strategy_id, body.preview_id, store.now()
        )

    return router

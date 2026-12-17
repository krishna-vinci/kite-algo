"""Owner-scoped strategy ideas and the setups they group."""

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from backend.api.routers.strategies import _strategies_db, authorize_account_scope, require_strategy_owner
from backend.api.services.strategy_ideas import builder_setups, lock_owner, read_ideas, setup_label, setup_parameters
from backend.api.services.csrf import enforce_same_origin
from backend.options.strategy.ready_made import ReadyMadeRequest, Structure
from backend.strategies.attribution_models import Strategy, StrategyIdea
from backend.strategies.service import MAX_NAME_LENGTH, StrategyValidationError, validate_account_scope


router = APIRouter(prefix="/strategy-ideas", tags=["Strategy Ideas"])
Name = Annotated[str, Field(min_length=1, max_length=MAX_NAME_LENGTH)]
IdeaStatus = Literal["active", "archived"]


class IdeaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CreateIdea(IdeaRequest):
    name: Name
    kind: Literal["code", "options"]
    structure: Structure | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def check_structure(self):
        if self.kind == "code" and self.structure is not None:
            raise ValueError("Code ideas do not have a builder structure")
        return self


class UpdateIdea(IdeaRequest):
    name: Name | None = None
    status: IdeaStatus | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def check_patch(self):
        if any(getattr(self, key) is None for key in self.model_fields_set & {"name", "status"}):
            raise ValueError("name and status cannot be null")
        return self


class MergeIdea(IdeaRequest):
    source_idea_id: str = Field(min_length=1)


class BuilderEntry(IdeaRequest):
    kind: Literal["one_off", "time"]
    at: str | None = Field(default=None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")

    @model_validator(mode="after")
    def check_time(self):
        if (self.kind == "time") != (self.at is not None):
            raise ValueError("Only time entries require an at value")
        return self


class SetupMatch(IdeaRequest):
    execution_mode: Literal["paper", "live"]
    account_scope: str = Field(min_length=1)
    entry: BuilderEntry
    params: ReadyMadeRequest

    def profile(self):
        try:
            scope = validate_account_scope(self.account_scope, self.execution_mode)
        except StrategyValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            **setup_parameters(self.params.model_dump(mode="json", exclude_unset=True)),
            "entry": self.entry.model_dump(exclude_none=True),
            "execution_mode": self.execution_mode, "account_scope": authorize_account_scope(scope),
        }


def owned_idea(db, owner, idea_id):
    idea = db.scalar(select(StrategyIdea).where(StrategyIdea.id == idea_id, StrategyIdea.owner_id == owner))
    if idea is None:
        raise HTTPException(status_code=404, detail="Strategy idea not found")
    return idea


def create_idea(db, owner, payload):
    row = StrategyIdea(id=f"si_{uuid4().hex}", owner_id=owner, **payload.model_dump())
    db.add(row)
    db.flush()
    return row


@router.get("")
def list_ideas(
    status: Literal["active", "archived", "all"] = "active",
    structure: Structure | None = None,
    owner: str = Depends(require_strategy_owner),
    session_factory=Depends(_strategies_db),
):
    stmt = select(StrategyIdea).where(StrategyIdea.owner_id == owner)
    if status != "all":
        stmt = stmt.where(StrategyIdea.status == status)
    if structure is not None:
        stmt = stmt.where(StrategyIdea.structure == structure)
    with session_factory() as db:
        return {"items": read_ideas(db, owner, db.scalars(stmt).all())}


@router.get("/{idea_id}")
def get_idea(idea_id: str, owner: str = Depends(require_strategy_owner), session_factory=Depends(_strategies_db)):
    with session_factory() as db:
        return read_ideas(db, owner, [owned_idea(db, owner, idea_id)], detail=True)[0]


@router.post("", status_code=201)
def post_idea(
    payload: CreateIdea, request: Request,
    owner: str = Depends(require_strategy_owner), session_factory=Depends(_strategies_db),
):
    enforce_same_origin(request)
    try:
        with session_factory() as db, db.begin():
            lock_owner(db, owner)
            return read_ideas(db, owner, [create_idea(db, owner, payload)])[0]
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="A strategy idea already has this name") from exc


@router.patch("/{idea_id}")
def patch_idea(
    idea_id: str, payload: UpdateIdea, request: Request,
    owner: str = Depends(require_strategy_owner), session_factory=Depends(_strategies_db),
):
    enforce_same_origin(request)
    try:
        with session_factory() as db, db.begin():
            lock_owner(db, owner)
            idea = owned_idea(db, owner, idea_id)
            for key, value in payload.model_dump(exclude_unset=True).items():
                setattr(idea, key, value)
            if db.is_modified(idea):
                idea.updated_at = datetime.now(timezone.utc)
                db.flush()
            return read_ideas(db, owner, [idea])[0]
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="A strategy idea already has this name") from exc


@router.post("/{idea_id}/merge")
def merge_idea(
    idea_id: str, payload: MergeIdea, request: Request,
    owner: str = Depends(require_strategy_owner), session_factory=Depends(_strategies_db),
):
    enforce_same_origin(request)
    with session_factory() as db, db.begin():
        lock_owner(db, owner)
        target = owned_idea(db, owner, idea_id)
        source = owned_idea(db, owner, payload.source_idea_id)
        if source.id == target.id or source.kind != target.kind or (
            source.structure and target.structure and source.structure != target.structure
        ):
            raise HTTPException(status_code=409, detail="The ideas cannot be merged")
        if target.status != "active":
            raise HTTPException(status_code=409, detail="The target idea is archived")
        db.execute(update(Strategy).where(
            Strategy.owner_id == owner, Strategy.idea_id == source.id,
        ).values(idea_id=target.id))
        target.structure = target.structure or source.structure
        source.status = "archived"
        source.updated_at = target.updated_at = datetime.now(timezone.utc)
        db.flush()
        return read_ideas(db, owner, [target])[0]


@router.post("/{idea_id}/setup-match")
def match_setup(
    idea_id: str, payload: SetupMatch, request: Request,
    owner: str = Depends(require_strategy_owner), session_factory=Depends(_strategies_db),
):
    enforce_same_origin(request)
    with session_factory() as db:
        idea = owned_idea(db, owner, idea_id)
        if idea.status != "active" or idea.kind != "options" or (
            idea.structure and idea.structure != payload.params.structure
        ):
            raise HTTPException(status_code=409, detail="This idea cannot use the requested builder structure")
        profile = payload.profile()
        candidates = list(builder_setups(db, idea))
        match = next((setup for setup, candidate in candidates if candidate == profile), None)
        return {
            "setup": {"id": match.id, "label": match.name} if match else None,
            "suggested_label": match.name if match else setup_label(profile, [row[-1] for row in candidates]),
        }

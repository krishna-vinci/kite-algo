"""Owner-scoped local evidence. No model, outbound delivery or execution calls."""

from datetime import date
from decimal import Decimal
import json
import re
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from backend.assistant import notebook_predictions, store
from backend.market.market_hours import IST

Title = Annotated[str, Field(min_length=1, max_length=120)]
Tags = Annotated[
    list[Annotated[str, Field(min_length=1, max_length=40)]], Field(max_length=10)
]
Body = Annotated[str, Field(max_length=16000)]
Period = Literal["day", "week", "month", "year"]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID


class Create(Request):
    title: Title
    day: date
    range_pct: Decimal | None = Field(
        default=None, ge=Decimal("0.01"), le=20, decimal_places=2
    )
    body: Body = ""
    tags: Tags = []
    message_id: UUID | None = None


class Outcome(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Literal["paper", "live"]
    trade_id: UUID
    definition: str = Field(default="", max_length=240)
    met: bool | None = Field(default=None, strict=True)
    comment: str = Field(default="", max_length=1000)


class Edit(Request):
    version: int = Field(ge=1)
    title: Title | None = None
    body: Body | None = None
    tags: Tags | None = None
    message_id: UUID | None = None
    append: Body | None = None
    outcome: Outcome | None = None


class Review(Request):
    day: date
    period: Period


def listing(db, owner, q, day, offset):
    rows = (
        db.execute(
            text("""
        SELECT id,day,version,period,payload->>'title' AS title,payload->'tags' AS tags
        FROM assistant_notes WHERE owner=:owner
          AND (CAST(:day AS date) IS NULL OR day=:day)
          AND (:q='' OR strpos(lower(concat_ws(' ',payload->>'title',payload->>'body',
                payload->>'tags',payload->>'subjects',payload->>'outcomes')), lower(:q))>0)
        ORDER BY day DESC,created_at DESC,id LIMIT 31 OFFSET :offset
    """),
            dict(owner=owner, q=q.strip(), day=day, offset=offset),
        )
        .mappings()
        .all()
    )
    return dict(items=[dict(r) for r in rows[:30]], more=len(rows) > 30)


def get(db, owner, note_id, *, lock=False):
    row = (
        db.execute(
            text(
                """
        SELECT id,day,created_at,updated_at,period,version,payload FROM assistant_notes
        WHERE owner=:owner AND id=:id
    """
                + (" FOR UPDATE" if lock else "")
            ),
            dict(owner=owner, id=note_id),
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(404, "Note unavailable")
    data = dict(row)
    data.update(data.pop("payload"))
    if not lock and "range_pct" in data:
        data["prediction"] = notebook_predictions.scores(db, [data], store.now())[
            data["id"]
        ]
    if data["period"]:
        from backend.assistant import notebook_reviews

        # New sources and finalized prices can change a review without a note edit.
        try:
            fresh = notebook_reviews.build(
                db, owner, data["day"], data["period"], store.now()
            )
        except HTTPException as exc:
            if exc.status_code != 422:
                raise
            fresh = {}
        data["review_stale"] = any(
            fresh.get(key) != data[key] for key in ("links", "body", "title")
        )
        versions = {link["id"]: link["version"] for link in fresh.get("links", [])}
        for link in data["links"]:
            link["stale"] = versions.get(link["id"]) != link["version"]
    return data


def replay(db, owner, key):
    # Serialise retries before checking the current version or resolving a pruned answer.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
        dict(key=owner + ":" + key),
    )
    return db.scalar(
        text("""
        SELECT note_id FROM assistant_note_changes WHERE owner=:owner AND request_id=:key
    """),
        dict(owner=owner, key=key),
    )


def blank(title, body="", tags=None):
    return dict(
        title=title, body=body, tags=tags or [], snapshots=[], outcomes=[], links=[]
    )


def save(db, owner, key, day, data, now, *, note_id=None, period=None, previous=None):
    note_id = note_id or uuid4().hex
    data["subjects"] = [turn.get("scope") for turn in data["snapshots"]]
    payload = json.dumps(jsonable_encoder(data), allow_nan=False, ensure_ascii=False)
    if (
        len(payload.encode()) > 524288
        or len(data["snapshots"]) > 12
        or len(data["body"]) > 16000
    ):
        raise HTTPException(422, "This note is full. Start another note.")
    values = dict(
        owner=owner,
        id=note_id,
        key=key,
        now=now,
        day=day,
        period=period,
        payload=payload,
        previous=json.dumps(jsonable_encoder(previous)) if previous else None,
    )
    if previous:
        db.execute(
            text("""
            UPDATE assistant_notes SET payload=CAST(:payload AS jsonb),version=version+1,updated_at=:now
            WHERE owner=:owner AND id=:id
        """),
            values,
        )
    else:
        db.execute(
            text("""
            INSERT INTO assistant_notes(owner,id,day,period,created_at,updated_at,payload)
            VALUES(:owner,:id,:day,:period,:now,:now,CAST(:payload AS jsonb))
        """),
            values,
        )
    db.execute(
        text("""
        INSERT INTO assistant_note_changes(owner,request_id,note_id,changed_at,previous)
        VALUES(:owner,:key,:id,:now,CAST(:previous AS jsonb))
    """),
        values,
    )
    return note_id


def _outcome(db, owner, form, now):
    from backend.journaling.strategy_journal import load_trades

    if form.met is not None and not (
        re.search(r"\d", form.definition)
        and re.search(
            r"[%<>=≤≥₹]|\b(?:above|below|at least|at most|exceeds?|within|under|over|between|points?|bps|days?|sessions?|minutes?)\b",
            form.definition,
            re.I,
        )
    ):
        raise HTTPException(
            422, "Give a numeric criterion such as a closing move within 0.5%."
        )
    trades, _ = load_trades(
        db,
        environment=form.mode,
        owner=owner,
        cutoff=now,
        observations="latest",
        include_worker_ids=True,
    )
    trade = next((t for t in trades if t["id"] == str(form.trade_id)), None)
    if not trade:
        raise HTTPException(404, "Trade unavailable in this journal")
    closed = trade["status"] == "closed" and trade["closed_at"] is not None
    if not closed and form.met is not None:
        raise HTTPException(422, "Leave open or unreconciled trades unresolved.")
    versions = db.scalars(
        text("""
        SELECT DISTINCT v.version FROM strategy_jobs j
        JOIN hosted_strategy_versions v ON v.id=j.version_id AND v.strategy_id=j.strategy_id
        WHERE j.owner_id=:owner AND j.strategy_id=:sid AND j.execution_mode=:mode
          AND j.run_id=ANY(CAST(:runs AS text[])) ORDER BY v.version
    """),
        dict(
            owner=owner,
            sid=trade["strategy_id"],
            mode=form.mode,
            runs=trade["_worker_ids"],
        ),
    ).all()
    return dict(
        **form.model_dump(mode="json"),
        strategy=trade["strategy_name"],
        strategy_id=trade["strategy_id"],
        setup_version=", ".join(map(str, versions)) or None,
        created_at=now.isoformat(),
        closed_at=trade["closed_at"],
        net=trade["pnl"]["net"] if closed else None,
    )


def write(factory, owner, form, note_id=None):
    key = str(form.request_id)
    now = store.now()
    with factory.begin() as db:
        if prior := replay(db, owner, key):
            return get(db, owner, prior)
        previous = None
        if note_id:
            old = get(db, owner, note_id, lock=True)
            if old["version"] != form.version:
                raise HTTPException(
                    409, "A newer version exists. Reopen the note before editing."
                )
            if old["period"]:
                raise HTTPException(
                    409, "Edit the source notes and regenerate this review."
                )
            day = old["day"]
            data = {
                k: old[k] for k in (*blank(""), "template", "range_pct") if k in old
            }
            previous = {
                k: old[k] for k in ("title", "body", "tags", "version", "updated_at")
            }
            data.update(
                form.model_dump(include={"title", "body", "tags"}, exclude_none=True)
            )
            if form.append:
                data["body"] += (
                    f"\n\n{now.astimezone(IST):%d %b %Y %H:%M} IST\n{form.append}"
                )
            if form.outcome:
                data["outcomes"].append(_outcome(db, owner, form.outcome, now))
        else:
            day = form.day
            data = blank(form.title, form.body, form.tags)
            if form.range_pct is not None:
                notebook_predictions.validate(db, day, now)
                data["range_pct"] = str(form.range_pct)
        if form.message_id:
            snapshot = db.scalar(
                text("""
                SELECT payload FROM assistant_turns WHERE owner=:owner AND id=:id
            """),
                dict(owner=owner, id=str(form.message_id)),
            )
            if not snapshot or snapshot.get("strategy_id"):
                raise HTTPException(
                    404, "Answer unavailable. Save a blank note instead."
                )
            if any(
                item["message_id"] == str(form.message_id) for item in data["snapshots"]
            ):
                raise HTTPException(409, "This answer is already in the note.")
            data["snapshots"].append(
                {
                    k: snapshot[k]
                    for k in (
                        "message_id",
                        "thread_id",
                        "skill",
                        "scope",
                        "created_at",
                        "text",
                        "answer",
                        "card",
                        "report",
                        "explained_by",
                        "analysis_gap",
                    )
                    if k in snapshot
                }
            )
        saved = save(db, owner, key, day, data, now, note_id=note_id, previous=previous)
        return get(db, owner, saved)

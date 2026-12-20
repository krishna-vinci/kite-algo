"""Saved assistant home. Opening the page never triggers a quote or model request."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import text

from backend.assistant import store, watches
from backend.market.market_hours import IST


class Rename(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=80)


class Seen(BaseModel):
    model_config = ConfigDict(extra="forbid")
    as_of: AwareDatetime


def _snapshot(db, owner, at, enabled):
    # Preserve the report and its own evidence together. Never substitute a filtered screen.
    choices = []
    close = db.execute(
        text("""
        SELECT observed_at AS stamp, summary, report, NULL AS card
        FROM assistant_daily_briefs WHERE observed_at<=:at ORDER BY session_date DESC LIMIT 1
    """),
        dict(at=at),
    ).first()
    if close:
        choices.append(close)
    chat = db.execute(
        text("""
        SELECT coalesce((payload#>>'{report,observed_at}')::timestamptz,created_at) AS stamp, payload->>'answer' AS summary,
               payload->'report' AS report, payload->'card' AS card
        FROM assistant_turns WHERE owner=:owner AND created_at<=:at AND payload->>'skill'='nifty'
          AND jsonb_typeof(payload->'report')='object' AND NOT (payload->'report' ? 'unknown')
          AND coalesce((payload#>>'{report,observed_at}')::timestamptz,created_at)<=:at
        ORDER BY created_at DESC LIMIT 1
    """),
        dict(owner=owner, at=at),
    ).first()
    if chat:
        choices.append(chat)
    if enabled:
        run = db.execute(
            text("""
            SELECT coalesce((result->>'observed_at')::timestamptz,logical_at) AS stamp,
                   summary, result->'report' AS report, result->'card' AS card
            FROM assistant_workflow_runs
            WHERE owner=:owner AND notice AND logical_at<=:at AND recipe->>'kind'='brief'
              AND jsonb_typeof(result->'report')='object'
              AND coalesce((result->>'observed_at')::timestamptz,logical_at)<=:at
            ORDER BY logical_at DESC LIMIT 1
        """),
            dict(owner=owner, at=at),
        ).first()
        if run:
            choices.append(run)
    return max(choices, key=lambda r: (r.report["as_of"], r.stamp), default=None)


def _alerts(db, owner, now):
    notices = (
        db.execute(
            text("""
        SELECT * FROM (
            SELECT id,summary,logical_at,'workflow' AS kind,NULL::jsonb AS card,
                   coalesce((result->>'observed_at')::timestamptz,logical_at) AS observed_at
            FROM assistant_workflow_runs WHERE owner=:owner AND notice AND logical_at<=:now
            UNION ALL
            SELECT payload->>'id',payload->>'summary',created_at,'watch',payload->'card',created_at
            FROM assistant_notices WHERE owner=:owner AND created_at<=:now
        ) n WHERE observed_at<=:now ORDER BY observed_at DESC LIMIT 20
    """),
            dict(owner=owner, now=now),
        )
        .mappings()
        .all()
    )
    upcoming = (
        db.execute(
            text("""
        SELECT id,recipe->>'title' AS title,next_run
        FROM assistant_workflows WHERE owner=:owner AND NOT paused AND NOT archived AND next_run IS NOT NULL
        ORDER BY next_run LIMIT 10
    """),
            dict(owner=owner),
        )
        .mappings()
        .all()
    )
    return notices, upcoming


def _changes(previous, latest):
    changes = [f"Updated NIFTY 50 brief for {latest.report['as_of']}."]
    if previous and previous.report.get("calculation_version") == latest.report.get(
        "calculation_version"
    ):
        for key in ("advancing", "qualified"):
            before = previous.report.get("breadth", {}).get(key, {})
            after = latest.report.get("breadth", {}).get(key, {})
            if (
                before.get("known") == after.get("known") == 50
                and before["count"] != after["count"]
            ):
                changes.append(
                    f"{key.capitalize()} stocks changed from {before['count']} to {after['count']} of 50."
                )
    return changes


def today(factory, owner):
    at = store.now()
    enabled = watches.enabled()
    with factory() as db:
        previous = db.scalar(
            text("SELECT seen_at FROM assistant_visits WHERE owner=:owner"),
            dict(owner=owner),
        )
        latest = _snapshot(db, owner, at, enabled)
        notices, upcoming = _alerts(db, owner, at) if enabled else ([], [])
        updated = previous and latest and latest.stamp > previous
        baseline = _snapshot(db, owner, previous, enabled) if updated else None
    changes = []
    warnings = []
    if previous:
        count = sum(item["observed_at"] > previous for item in notices)
        if count:
            changes.append(
                f"{'At least ' if count == 20 else ''}{count} new alert{'s' if count != 1 else ''}."
            )
        if updated:
            changes.extend(_changes(baseline, latest))
    if not latest:
        warnings.append("No saved close yet. Run NIFTY brief to check coverage.")
    else:
        if latest.stamp.astimezone(IST).date() < at.astimezone(IST).date():
            warnings.append(
                "Saved evidence is from an earlier day. Check the timestamps before using it."
            )
        if not latest.card:
            warnings.append(
                "No news or calendar saved with this close. Run a fresh brief for current context."
            )
        known = latest.report.get("breadth", {}).get("qualified", {}).get("known", 0)
        if known < 50:
            warnings.append(f"Checklist incomplete. {known} of 50 members assessed.")
    return dict(
        as_of=at,
        previous_visit=previous,
        summary=latest.summary if latest else "No saved NIFTY 50 brief.",
        report=latest.report if latest else None,
        card=latest.card if latest else None,
        changes=changes,
        warnings=warnings,
        notices=list(map(dict, notices)),
        next_runs=list(map(dict, upcoming)),
    )


def build_router(active, factory):
    router = APIRouter()

    @router.get("/today")
    def home(user=Depends(active), db=Depends(factory)):
        return today(db, user)

    @router.post("/today/seen")
    def seen(body: Seen, user=Depends(active), db=Depends(factory)):
        if body.as_of > store.now():
            raise HTTPException(422, "Cannot mark a future visit")
        with db.begin() as session:
            session.execute(
                text("""
                INSERT INTO assistant_visits(owner,seen_at) VALUES (:owner,:seen)
                ON CONFLICT (owner) DO UPDATE SET seen_at=greatest(assistant_visits.seen_at,excluded.seen_at)
            """),
                dict(owner=user, seen=body.as_of),
            )
        return {"ok": True}

    @router.get("/threads")
    def listing(user=Depends(active), db=Depends(factory)):
        with db() as session:
            items = session.execute(
                text("""
                SELECT id,title,scope,updated_at FROM assistant_threads
                WHERE owner=:owner ORDER BY updated_at DESC,id DESC
            """),
                dict(owner=user),
            ).mappings()
            return {"threads": list(map(dict, items))}

    @router.get("/threads/{thread_id}")
    def resume(thread_id: UUID, user=Depends(active), db=Depends(factory)):
        turns = store.history(db, user, str(thread_id))
        if not turns:
            raise HTTPException(404)
        return {"turns": turns}

    @router.patch("/threads/{thread_id}")
    def rename(
        thread_id: UUID, body: Rename, user=Depends(active), db=Depends(factory)
    ):
        with db.begin() as session:
            if not session.execute(
                text("""
                UPDATE assistant_threads SET title=:title WHERE owner=:owner AND id=:id
            """),
                dict(owner=user, id=str(thread_id), title=body.title),
            ).rowcount:
                raise HTTPException(404)
        return {"ok": True}

    @router.delete("/threads/{thread_id}")
    def remove(thread_id: UUID, user=Depends(active), db=Depends(factory)):
        params = dict(owner=user, id=str(thread_id))
        with db.begin() as session:
            session.execute(
                text(
                    "DELETE FROM assistant_turns WHERE owner=:owner AND thread_id=:id"
                ),
                params,
            )
            if not session.execute(
                text("DELETE FROM assistant_threads WHERE owner=:owner AND id=:id"),
                params,
            ).rowcount:
                raise HTTPException(404)
        return {"ok": True}

    return router

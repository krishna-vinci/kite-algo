"""Owner-confirmed research only. A recorded result is its own in-app notice."""

import asyncio
from datetime import datetime, timedelta
import json
import logging
from uuid import uuid4

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import text

from backend.assistant import store, watches
from backend.market.market_hours import IST
from backend.strategies.market_session import verified_session_window

log = logging.getLogger(__name__)
_FIELDS = "id,version,recipe,paused,next_run,last_run,last_status"


class NoCalendar(Exception):
    pass


class Stale(Exception):
    pass


def _last_session(day, cadence):
    from backend.assistant.notebook_reviews import bounds

    start, end = bounds(day, {"weekly": "week", "monthly": "month", "yearly": "year"}[cadence])
    for offset in range(min(14, (end - start).days + 1)):
        candidate = end - timedelta(days=offset)
        try:
            if verified_session_window("NSE", candidate):
                return candidate
        except Exception as exc:
            raise NoCalendar from exc
    raise NoCalendar


def _slots(recipe, day):
    if recipe.get("expiry") and day.isoformat() > recipe["expiry"]:
        return
    cadence = recipe["schedule"]
    if recipe.get("kind") == "notebook" and cadence in ("weekly", "monthly", "yearly"):
        if day != _last_session(day, cadence):
            return
    elif cadence == "weekly" and day.weekday() != 4:
        return
    try:
        hours = verified_session_window("NSE", day)
    except Exception as exc:
        raise NoCalendar from exc
    if not hours:
        return
    start, end = (datetime.combine(day, t, IST) for t in hours)
    if cadence == "morning":
        yield start - timedelta(minutes=15), start
    elif cadence in ("close", "weekly", "monthly", "yearly"):
        yield (
            end + timedelta(minutes=15),
            end.replace(hour=0, minute=0, second=0) + timedelta(days=1),
        )
    elif cadence == "interval":
        step = timedelta(minutes=recipe["minutes"])
        if step <= timedelta(0):
            raise ValueError("Invalid interval")
        slot = start + step
        while slot < end:
            yield slot, min(slot + step, end)
            slot += step


def next_run(recipe, now):
    if recipe["schedule"] == "manual":
        return None
    day = now.astimezone(IST).date()
    cadence = recipe["schedule"]
    if recipe.get("kind") == "notebook" and cadence in ("weekly", "monthly", "yearly"):
        from backend.assistant.notebook_reviews import bounds

        for _ in range(2):
            last = _last_session(day, cadence)
            for slot, _ in _slots(recipe, last):
                if slot > now:
                    return slot
            day = bounds(day, {"weekly": "week", "monthly": "month", "yearly": "year"}[cadence])[1] + timedelta(days=1)
        raise NoCalendar
    for offset in range(22):
        candidate = day + timedelta(days=offset)
        if recipe.get("expiry") and candidate.isoformat() > recipe["expiry"]:
            return None
        for slot, _ in _slots(recipe, candidate):
            if slot > now:
                return slot
    raise NoCalendar


def latest(recipe, due, now):
    """Skip closed windows, even if the scheduler missed several sessions."""
    for slot, until in _slots(recipe, now.astimezone(IST).date()):
        if due <= slot <= now < until:
            return slot
    return None


def preview(factory, owner, recipe, now, workflow_id=None, version=None):
    due = next_run(recipe, now)
    record = dict(
        preview_id=uuid4().hex, next_run=due, expires_at=now + timedelta(minutes=10)
    )
    with factory.begin() as db:
        if workflow_id:
            current = _current(db, owner, workflow_id, version)
            if (current["kind"] == "notebook") != (recipe["kind"] == "notebook"):
                raise Stale
        db.execute(
            text(
                "DELETE FROM assistant_workflow_previews WHERE owner=:owner AND expires_at<=:now"
            ),
            dict(owner=owner, now=now),
        )
        db.execute(
            text("""
            INSERT INTO assistant_workflow_previews(owner,id,recipe,workflow_id,version,next_run,expires_at)
            VALUES (:owner,:preview_id,CAST(:recipe AS jsonb),:workflow_id,:version,:next_run,:expires_at)
        """),
            dict(
                record,
                owner=owner,
                recipe=json.dumps(recipe),
                workflow_id=workflow_id,
                version=version,
            ),
        )
    return record


def confirm(factory, owner, preview_id, now, notebook=False):
    with factory.begin() as db:
        row = (
            db.execute(
                text("""
            DELETE FROM assistant_workflow_previews WHERE owner=:owner AND id=:id AND expires_at>:now
            RETURNING recipe, workflow_id, version, next_run
        """),
                dict(owner=owner, id=preview_id, now=now),
            )
            .mappings()
            .first()
        )
        if not row or (row["recipe"]["kind"] == "notebook") != notebook or next_run(row["recipe"], now) != row["next_run"]:
            raise Stale
        params = dict(
            owner=owner,
            id=row["workflow_id"] or uuid4().hex,
            version=row["version"],
            recipe=json.dumps(row["recipe"]),
            due=row["next_run"],
        )
        if row["workflow_id"]:
            query = """
                UPDATE assistant_workflows SET version=version+1,recipe=CAST(:recipe AS jsonb),
                    paused=false, next_run=:due,lease_until=NULL,last_run=NULL,
                    last_status='Ready',streak=0,notified=false
                WHERE owner=:owner AND id=:id AND version=:version AND NOT archived
            """
        else:
            query = """
                INSERT INTO assistant_workflows (owner,id,recipe,next_run)
                VALUES (:owner,:id,CAST(:recipe AS jsonb),:due)
            """
        saved = (
            db.execute(text(query + " RETURNING " + _FIELDS), params).mappings().first()
        )
        if not saved:
            raise Stale
        return dict(saved)


def _current(db, owner, workflow_id, version):
    recipe = db.scalar(
        text("""
        SELECT recipe FROM assistant_workflows
        WHERE owner=:owner AND id=:id AND version=:version AND NOT archived
    """),
        dict(owner=owner, id=workflow_id, version=version),
    )
    if not recipe:
        raise Stale
    return recipe


def action(factory, owner, workflow_id, version, verb, now):
    with factory.begin() as db:
        recipe = _current(db, owner, workflow_id, version)
        if recipe["kind"] == "notebook" and verb not in ("archive", "pause", "resume"):
            raise Stale
        if verb == "promote":
            if recipe["kind"] != "analysis" or recipe["placement"] != "draft":
                raise Stale
            # Placement is presentation only. Preserve paused state, cursor and evidence.
            updated = db.execute(
                text("""
                UPDATE assistant_workflows SET recipe=jsonb_set(recipe,'{placement}','"mine"'),
                    version=version+1, lease_until=NULL
                WHERE owner=:owner AND id=:id AND version=:version AND NOT archived
            """),
                dict(owner=owner, id=workflow_id, version=version),
            )
            if not updated.rowcount:
                raise Stale
            return {"ok": True}
        if verb in ("clone", "run"):
            return recipe
        due = next_run(recipe, now) if verb == "resume" else None
        changed = db.execute(
            text("""
            UPDATE assistant_workflows SET version=version+1,paused=:paused,archived=:archived,
                next_run=:due,lease_until=NULL,last_status=:status,streak=0
            WHERE owner=:owner AND id=:id AND version=:version AND NOT archived
        """),
            dict(
                owner=owner,
                id=workflow_id,
                version=version,
                due=due,
                paused=verb != "resume",
                archived=verb == "archive",
                status="Ready" if verb == "resume" else "Paused",
            ),
        )
        if not changed.rowcount:
            raise Stale
        return {"ok": True}


def listing(factory, owner):
    with factory() as db:
        rules = (
            db.execute(
                text(f"""
            SELECT {_FIELDS} FROM assistant_workflows WHERE owner=:owner AND NOT archived
            ORDER BY next_run NULLS LAST, id
        """),
                dict(owner=owner),
            )
            .mappings()
            .all()
        )
        notices = (
            db.execute(
                text("""
            SELECT id,workflow_id,version,logical_at,summary FROM assistant_workflow_runs
            WHERE owner=:owner AND notice ORDER BY logical_at DESC LIMIT 20
        """),
                dict(owner=owner),
            )
            .mappings()
            .all()
        )
        items = list(map(dict, rules))
        analyses = {r["id"]: r for r in items if r["recipe"]["kind"] == "analysis"}
        if analyses:
            rows = db.execute(
                text("""
                SELECT id,workflow_id,version,logical_at,summary FROM (
                    SELECT id,workflow_id,version,logical_at,summary,
                    row_number() OVER(PARTITION BY workflow_id ORDER BY logical_at DESC) AS n
                    FROM assistant_workflow_runs WHERE owner=:owner AND workflow_id=ANY(:ids)
                ) ranked WHERE n<=20 ORDER BY logical_at DESC
            """),
                dict(owner=owner, ids=list(analyses)),
            ).mappings()
            for row in rows:
                analyses[row["workflow_id"]].setdefault("history", []).append(dict(row))
        return {
            "workflows": items,
            "notices": list(map(dict, notices)),
        }


def result(factory, owner, run_id):
    with factory() as db:
        row = (
            db.execute(
                text("""
            SELECT id,workflow_id,version,logical_at,summary,recipe,result
            FROM assistant_workflow_runs WHERE owner=:owner AND id=:id
        """),
                dict(owner=owner, id=run_id),
            )
            .mappings()
            .first()
        )
        return dict(row) if row else None


def claim(factory, now):
    with factory.begin() as db:
        return (
            db.execute(
                text("""
            UPDATE assistant_workflows SET lease_until=:lease
            WHERE (owner,id) IN (
                SELECT owner,id FROM assistant_workflows
                WHERE NOT paused AND NOT archived AND next_run<=:now
                AND (lease_until IS NULL OR lease_until<=:now)
                ORDER BY next_run LIMIT 1 FOR UPDATE SKIP LOCKED
            ) RETURNING *
        """),
                dict(now=now, lease=now + timedelta(minutes=2)),
            )
            .mappings()
            .first()
        )


def _decision(job, slot, result):
    if not slot or result.get("matched", True) is None:
        return 0, job["notified"], False
    if job["recipe"]["kind"] in ("analysis", "notebook"):
        return 0, False, False
    if job["recipe"]["kind"] != "divergence":
        return 0, False, True
    if result.get("matched") is not True:
        return 0, False if result.get("matched") is False else job["notified"], False
    previous = slot - timedelta(minutes=job["recipe"]["minutes"])
    count = 1 + (job["streak"] if previous == job["last_run"] else 0)
    notify = count >= job["recipe"]["consecutive"] and not job["notified"]
    return count, job["notified"] or notify, notify


def _defer(factory, job, status, now):
    # Leave the logical slot intact. A later claim will check whether it is still useful.
    with factory.begin() as db:
        db.execute(
            text("""
            UPDATE assistant_workflows SET lease_until=:retry,last_status=:status,streak=0
            WHERE owner=:owner AND id=:id AND version=:version AND NOT paused AND NOT archived
                AND lease_until=:lease AND lease_until>:now
            """),
            dict(
                owner=job["owner"],
                id=job["id"],
                version=job["version"],
                lease=job["lease_until"],
                now=now,
                status=status,
                retry=now + timedelta(minutes=1),
            ),
        )


def record(factory, job, slot, result, now):
    """One transaction fences expired work, advances the cursor and saves the evidence."""
    due = job["next_run"]
    if slot:
        try:
            current = latest(job["recipe"], due, now)
        except NoCalendar:
            return _defer(factory, job, "Waiting for verified calendar", now)
        if current != slot:
            slot = None
    retry = None
    try:
        upcoming = next_run(job["recipe"], now)
    except NoCalendar:
        # Preserve a completed observation even if tomorrow's calendar is unavailable.
        upcoming = (slot + timedelta(microseconds=1)) if slot else due
        retry = now + timedelta(minutes=5)
    gap = not slot or due != slot
    streak, notified, notice = _decision(job, slot, result)
    status = result["summary"] if slot else "Missed check"
    if gap and slot:
        status = "Missed checks · " + status
    if retry:
        status = "Waiting for verified calendar · " + status
    params = dict(
        owner=job["owner"],
        id=job["id"],
        version=job["version"],
        lease=job["lease_until"],
        now=now,
        retry=retry,
        upcoming=upcoming,
        slot=slot,
        streak=streak,
        notified=notified,
        status=status,
    )
    with factory.begin() as db:
        changed = db.execute(
            text("""
            UPDATE assistant_workflows SET lease_until=:retry,next_run=:upcoming,
                last_run=COALESCE(:slot,last_run),last_status=:status,streak=:streak,notified=:notified
            WHERE owner=:owner AND id=:id AND version=:version AND NOT paused AND NOT archived
                AND lease_until=:lease AND lease_until>:now
        """),
            params,
        )
        if not changed.rowcount or not slot:
            return
        from backend.assistant import delivery

        run_id = uuid4().hex
        if job["recipe"]["kind"] == "notebook":
            from backend.assistant.notebook_routes import generate

            key = f"scheduled:{job['id']}:{slot.isoformat()}"
            try:
                note_id = generate(db, job["owner"], key, job["id"], job["version"],
                                   job["recipe"], result, now)
            except HTTPException as exc:
                if exc.status_code != 422:
                    raise
                params["status"] = "Note too large. Try a shorter review or fewer sections."
                db.execute(text("""
                    UPDATE assistant_workflows SET last_status=:status WHERE owner=:owner AND id=:id
                """), params)
                result = {"summary": params["status"]}
            else:
                result = {"summary": status, "note_id": note_id}
        if job["recipe"]["kind"] == "analysis" and result.get("card"):
            # A passive screener has one update per session. The card shows later refreshes.
            group = "screener refresh"
            delivery.record_run(db, job, run_id if job["recipe"]["retention"] else None,
                                slot, result, now, material=group)
        if job["recipe"].get("retention") == 0:
            return
        payload = jsonable_encoder(dict(result, missed_checks=gap, observed_at=now))
        db.execute(
            text("""
            INSERT INTO assistant_workflow_runs (owner,id,workflow_id,version,recipe,logical_at,summary,result,notice)
            VALUES (:owner,:run_id,:id,:version,CAST(:recipe AS jsonb),:slot,:status,CAST(:result AS jsonb),:notice)
        """),
            dict(
                params,
                run_id=run_id,
                recipe=json.dumps(job["recipe"]),
                result=json.dumps(payload, allow_nan=False),
                notice=notice,
            ),
        )
        if notice:
            delivery.record_run(db, job, run_id, slot, result, now)
        db.execute(
            text("""
            DELETE FROM assistant_workflow_runs
            WHERE owner=:owner AND workflow_id=:id AND logical_at<:now - make_interval(days =>
                CASE WHEN recipe->>'kind'='analysis' THEN (recipe->>'retention')::int
                     WHEN recipe->>'schedule'='interval' THEN 30 ELSE 180 END)
        """),
            params,
        )


async def run_once(factory):
    from backend.assistant import recipes

    now = store.now()
    job = await asyncio.to_thread(claim, factory, now)
    if not job:
        return False
    try:
        slot = await asyncio.to_thread(latest, job["recipe"], job["next_run"], now)
    except NoCalendar:
        await asyncio.to_thread(
            _defer, factory, job, "Waiting for verified calendar", store.now()
        )
        return True
    result = {}
    if slot:
        try:
            async with asyncio.timeout(60):
                if job["recipe"]["kind"] == "notebook":
                    from backend.assistant.notebook_routes import evaluate

                    result = await evaluate(factory, job["owner"], job["recipe"], now, scheduled=True)
                else:
                    result = await recipes.evaluate(factory, job["owner"], job["recipe"], now)
                if job["recipe"]["schedule"] != "interval" and (
                    result.get("matched", True) is None
                    or result.get("pending_close")
                    or result.get("report", {}).get("pending_close")
                ):
                    await asyncio.to_thread(
                        _defer,
                        factory,
                        job,
                        "Waiting for verified close data",
                        store.now(),
                    )
                    return True
        except Exception as exc:
            log.warning("Research input unavailable (%s)", type(exc).__name__)
            if job["recipe"]["schedule"] != "interval":
                await asyncio.to_thread(
                    _defer, factory, job, "Source unavailable · retrying", store.now()
                )
                return True
            result = {"summary": "Source unavailable", "matched": None}
    if watches.enabled():
        await asyncio.to_thread(record, factory, job, slot, result, store.now())
    return True


def expire_snapshots(factory, now):
    """Paused and archived analyses still honour their original recording period."""
    with factory.begin() as db:
        db.execute(text("""
            DELETE FROM assistant_workflow_runs
            WHERE recipe->>'kind'='analysis'
              AND logical_at < :now - make_interval(days => (recipe->>'retention')::int)
        """), dict(now=now))


async def run(factory):
    next_cleanup = None
    while watches.enabled():
        try:
            now = store.now()
            if next_cleanup is None or now >= next_cleanup:
                next_cleanup = now + timedelta(days=1)
                await asyncio.to_thread(expire_snapshots, factory, now)
            if not await run_once(factory):
                await asyncio.sleep(10)
        except Exception as exc:
            log.warning("Research workflow unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(30)

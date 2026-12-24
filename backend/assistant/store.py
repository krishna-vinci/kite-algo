"""Short owner-scoped transactions. Never hold a database connection during inference."""

from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

from sqlalchemy import text


UNAVAILABLE = "Source unavailable"


def now():
    return datetime.now(timezone.utc)


def history(factory, owner, thread=None):
    with factory() as db:
        query = "SELECT payload FROM assistant_turns WHERE owner=:owner AND payload IS NOT NULL"
        if thread:
            query += " AND thread_id=:thread"
        rows = db.scalars(
            text(query + " ORDER BY created_at DESC,id DESC LIMIT 40"),
            dict(owner=owner, thread=thread),
        )
        return list(reversed(list(rows)))


def clear(factory, owner):
    with factory.begin() as db:
        db.execute(
            text("DELETE FROM assistant_turns WHERE owner IN (:owner,:private)"),
            dict(owner=owner, private="strategy:" + owner),
        )
        db.execute(
            text("DELETE FROM assistant_threads WHERE owner IN (:owner,:private)"),
            dict(owner=owner, private="strategy:" + owner),
        )


def reserve(factory, owner, message):
    # A crashed request can be reclaimed. The timestamp fences a late original writer.
    params = dict(
        owner=owner,
        id=str(message.message_id),
        thread=str(message.thread_id),
        stamp=now(),
    )
    with factory.begin() as db:
        row = db.execute(
            text("""
            INSERT INTO assistant_turns (owner,id,thread_id,created_at) VALUES (:owner,:id,:thread,:stamp)
            ON CONFLICT (owner,id) DO UPDATE SET created_at=excluded.created_at
            WHERE assistant_turns.payload IS NULL AND assistant_turns.created_at < :expired
              AND assistant_turns.thread_id=excluded.thread_id RETURNING created_at
        """),
            {**params, "expired": params["stamp"] - timedelta(minutes=2)},
        ).first()
        if row:
            return row[0], None
        existing = db.scalar(
            text("""
            SELECT payload FROM assistant_turns WHERE owner=:owner AND id=:id AND thread_id=:thread
        """),
            params,
        )
        return None, existing


def finish(factory, owner, message_id, stamp, turn=None):
    with factory.begin() as db:
        query = (
            "DELETE FROM assistant_turns"
            if turn is None
            else "UPDATE assistant_turns SET payload=CAST(:data AS jsonb)"
        )
        result = db.execute(
            text(
                query
                + " WHERE owner=:owner AND id=:id AND created_at=:stamp AND payload IS NULL RETURNING thread_id"
            ),
            dict(owner=owner, id=str(message_id), stamp=stamp, data=json.dumps(turn)),
        )
        thread = result.scalar_one_or_none()
        if thread is None:
            return False
        if turn:
            db.execute(
                text("""
                INSERT INTO assistant_threads(owner,id,title,scope,updated_at)
                VALUES (:owner,:thread,:title,:scope,:stamp)
                ON CONFLICT (owner,id) DO UPDATE
                SET scope=excluded.scope, updated_at=excluded.updated_at
                WHERE assistant_threads.updated_at <= excluded.updated_at
            """),
                dict(
                    owner=owner,
                    thread=thread,
                    title=turn["text"][:80],
                    scope=turn["scope"],
                    stamp=stamp,
                ),
            )
            db.execute(
                text("""
                DELETE FROM assistant_turns WHERE owner=:owner AND id IN
                (SELECT id FROM assistant_turns WHERE owner=:owner AND thread_id=:thread AND payload IS NOT NULL
                 ORDER BY created_at DESC,id DESC OFFSET 40)
            """),
                dict(owner=owner, thread=thread),
            )
        return True


def list_watches(factory, owner):
    with factory() as db:
        watches = db.execute(
            text("""
            SELECT id,rule,paused,status,last_check,next_check FROM assistant_watches
            WHERE owner=:owner ORDER BY next_check
        """),
            dict(owner=owner),
        ).mappings()
        notices = db.scalars(
            text("""
            SELECT payload FROM assistant_notices WHERE owner=:owner ORDER BY created_at DESC LIMIT 20
        """),
            dict(owner=owner),
        )
        return {
            "watches": [
                {**r["rule"], **{k: v for k, v in r.items() if k != "rule"}}
                for r in watches
            ],
            "notifications": list(notices),
        }


def save_watch(factory, owner, rule):
    from hashlib import sha256

    data = json.dumps(rule, sort_keys=True)
    watch_id = sha256(data.encode()).hexdigest()[:32]
    with factory.begin() as db:
        db.execute(
            text("""
            INSERT INTO assistant_watches (owner,id,rule,next_check,status)
            VALUES (:owner,:id,CAST(:data AS jsonb),:stamp,'Waiting for first check')
            ON CONFLICT (owner,id) DO NOTHING
        """),
            dict(owner=owner, id=watch_id, data=data, stamp=now()),
        )
    return {"id": watch_id}


def update_watch(factory, owner, watch_id, paused=None):
    query = (
        "DELETE FROM assistant_watches"
        if paused is None
        # A resumed strategy watch starts again from now. What happened while paused stays quiet.
        else """UPDATE assistant_watches SET paused=:paused, next_check=:stamp, status=:status,
            rule=CASE WHEN rule->>'skill'='strategy' AND paused AND NOT CAST(:paused AS boolean)
                THEN jsonb_set(rule, '{resumed}', to_jsonb(CAST(:resumed AS text))) ELSE rule END"""
    )
    stamp = now()
    with factory.begin() as db:
        return (
            db.execute(
                text(query + " WHERE owner=:owner AND id=:id"),
                dict(
                    owner=owner,
                    id=watch_id,
                    paused=paused,
                    stamp=stamp,
                    resumed=stamp.isoformat(),
                    status="Paused" if paused else "Resuming",
                ),
            ).rowcount
            == 1
        )


def claim(factory):
    with factory.begin() as db:
        return (
            db.execute(
                text("""
            UPDATE assistant_watches SET next_check=:lease
            WHERE (owner,id) IN (SELECT owner,id FROM assistant_watches WHERE NOT paused AND next_check<=:stamp
              ORDER BY next_check LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING owner,id,rule,next_check,last_check
        """),
                dict(stamp=now(), lease=now() + timedelta(minutes=2)),
            )
            .mappings()
            .first()
        )


def record(factory, job, status, notices):
    stamp = now()
    from backend.assistant import attention, delivery

    extra = ()
    if notices and job["rule"]["skill"] == "news" and delivery.enabled():
        extra = attention.links(factory, job["owner"], job["rule"]["scope"], stamp)
    delay = 60 if job["rule"]["skill"] == "breadth" else 300
    strategy = job["rule"]["skill"] == "strategy"
    with factory.begin() as db:
        updated = db.execute(
            text("""
            UPDATE assistant_watches SET next_check=:due, status=:status,
                last_check=CASE WHEN CAST(:retry AS boolean) THEN last_check ELSE :stamp END
            WHERE owner=:owner AND id=:id AND NOT paused AND next_check=:lease AND :lease>:stamp
        """),
            dict(
                owner=job["owner"],
                id=job["id"],
                lease=job["next_check"],
                stamp=stamp,
                due=stamp + timedelta(seconds=delay),
                status=status,
                # The next strategy check must cover the period this one could not read.
                retry=strategy and status == UNAVAILABLE,
            ),
        )
        if not updated.rowcount:
            return
        for key, payload in notices:
            added = db.execute(
                text("""
                INSERT INTO assistant_notices (owner,watch_id,id,created_at,payload)
                VALUES (:owner,:watch,:key,:stamp,CAST(:data AS jsonb)) ON CONFLICT DO NOTHING
            """),
                dict(
                    owner=job["owner"],
                    watch=job["id"],
                    key=key,
                    stamp=stamp,
                    data=json.dumps(
                        dict(payload, id=uuid4().hex, created_at=stamp.isoformat())
                    ),
                ),
            )
            # Strategy notices stay in the app.
            if added.rowcount == 1 and not strategy:
                delivery.record_watch(db, job, key, payload, stamp, extra)
        db.execute(
            text("""
            DELETE FROM assistant_notices WHERE owner=:owner AND watch_id=:watch AND created_at<:cutoff
        """),
            dict(
                owner=job["owner"], watch=job["id"], cutoff=stamp - timedelta(days=30)
            ),
        )

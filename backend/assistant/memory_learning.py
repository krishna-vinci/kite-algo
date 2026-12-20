"""Only local approved records can be recalled. Hindsight sees topic labels, never raw notes."""

import asyncio
import logging
from collections import defaultdict
from hashlib import sha256
import re
from uuid import uuid4

import httpx
from sqlalchemy import text

from backend.assistant import preferences

TOPICS = {
    "breadth": r"breadth|participation|advances|declines",
    "events": r"events?|earnings|results|news",
    "volatility": r"volatility|iv|skew|premium|theta",
    "open interest": r"oi|open interest",
    "exit discipline": r"stop|exits?|slippage",
    "trend": r"momentum|rsi|ema|trend",
}
REMOTE_ERRORS = (
    ValueError,
    TimeoutError,
    httpx.HTTPError,
    KeyError,
    TypeError,
    AttributeError,
)


def topic(note):
    return next(
        (
            key
            for key, pattern in TOPICS.items()
            if re.search(r"\b(?:" + pattern + r")\b", note, re.I)
        ),
        None,
    )


def listing(factory, owner):
    with factory() as db:
        items = (
            db.execute(
                text("""
            SELECT id,kind,body AS text,scope,source_id,created_at,status,citations,synced
            FROM assistant_memory WHERE owner=:owner AND status!='rejected'
            ORDER BY created_at DESC
        """),
                dict(owner=owner),
            )
            .mappings()
            .all()
        )
        pending = db.scalar(
            text("SELECT count(*) FROM assistant_memory_cleanup WHERE owner=:owner"),
            dict(owner=owner),
        )
        unsynced = db.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM assistant_memory WHERE owner=:owner AND share AND NOT synced)"
            ),
            dict(owner=owner),
        )
    remote = preferences.remote_enabled()
    warning = None
    if not remote:
        warning = "Local only. Verify Hindsight provider and retention settings before enabling sync."
    elif pending or unsynced:
        warning = "Saved locally. Remote changes are pending."
    return dict(
        items=list(map(dict, items)),
        pending_cleanup=pending,
        remote_enabled=remote,
        warning=warning,
    )


def relevant(factory, owner, scope):
    if not preferences.enabled():
        return []
    return [
        i
        for i in listing(factory, owner)["items"]
        if i["status"] == "saved" and i["scope"] in ("ALL", scope)
    ]


async def recall(factory, owner, scope):
    # The query is fixed. Neither private questions nor symbols leave the app.
    local = await asyncio.to_thread(relevant, factory, owner, scope)
    if not local or not preferences.remote_enabled():
        return local[:5]
    ranked = set()
    for journal in (True, False):
        if not any(i["synced"] and (i["kind"] == "lesson") == journal for i in local):
            continue
        try:
            async with asyncio.timeout(1):
                result = await preferences.memory(
                    owner,
                    "/memories/recall",
                    {
                        "query": "Review approved market research topics",
                        "tags": ["research-review"],
                        "budget": "low",
                        "max_tokens": 256,
                    },
                    journal=journal,
                )
                ranked.update(r["document_id"] for r in result["results"])
        except REMOTE_ERRORS:
            pass
    # Re-read after network waits. A correction racing a recall always wins.
    current = await asyncio.to_thread(relevant, factory, owner, scope)
    return sorted(current, key=lambda i: i["id"] not in ranked)[:5]


def _insert(db, owner, kind, scope, body, source_id, *, citations=(), proposal=None):
    ident = proposal or uuid4().hex
    db.execute(
        text("""
        INSERT INTO assistant_memory(owner,id,kind,scope,body,source_id,status,citations,share)
        VALUES(:owner,:id,:kind,:scope,:body,:source,:status,:citations,:share)
        ON CONFLICT DO NOTHING
    """),
        dict(
            owner=owner,
            id=ident,
            kind=kind,
            scope=scope,
            body=body,
            source=source_id,
            status="suggested" if proposal else "saved",
            citations=list(citations),
            share=not proposal and preferences.remote_enabled() and bool(topic(body)),
        ),
    )
    return ident


def _change(factory, owner, action, ident, values):
    with factory.begin() as db:
        # Serialize changes and reflection for this owner only. No network calls here.
        _lock(db, owner)
        if action == "save":
            return _insert(
                db, owner, values.kind, values.scope, values.text, values.source_id
            )
        params = dict(owner=owner, id=ident)
        row = db.execute(
            text(
                "SELECT * FROM assistant_memory WHERE owner=:owner AND id=:id AND status!='rejected'"
            ),
            params,
        ).first()
        if not row:
            raise LookupError
        if action == "edit" and row.status != "saved":
            raise ValueError("Approve the suggestion before editing")
        if action in ("approve", "reject"):
            if row.status != "suggested":
                raise ValueError("Suggestion has already changed")
            if action == "approve":
                db.execute(
                    text(
                        "UPDATE assistant_memory SET status='saved',share=:share WHERE owner=:owner AND id=:id"
                    ),
                    dict(params, share=preferences.remote_enabled()),
                )
            else:
                db.execute(
                    text(
                        "UPDATE assistant_memory SET status='rejected',body='' WHERE owner=:owner AND id=:id"
                    ),
                    params,
                )
            return
        # Derived principles are one level deep. Removing a citation removes them too.
        db.execute(
            text("""
            WITH removed AS (
                DELETE FROM assistant_memory WHERE owner=:owner AND (id=:id OR :id=ANY(citations))
                RETURNING owner,id,kind,share
            )
            INSERT INTO assistant_memory_cleanup
            SELECT owner,id,kind='lesson' FROM removed WHERE share ON CONFLICT DO NOTHING
        """),
            params,
        )
        if row.citations:
            # Remember only the one-way digest of the source set so a rejected,
            # corrected or forgotten recommendation cannot regenerate each Sunday.
            db.execute(
                text("""
                INSERT INTO assistant_memory(owner,id,kind,scope,body,status)
                VALUES(:owner,:id,'principle','ALL','','rejected') ON CONFLICT DO NOTHING
            """),
                dict(owner=owner, id=_proposal_id(row.citations)),
            )
        if action == "edit":
            return _insert(
                db,
                owner,
                row.kind,
                row.scope,
                values.text,
                row.source_id,
                citations=row.citations,
            )


def _lock(db, owner):
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:owner, 0))"),
        dict(owner="assistant-memory:" + owner),
    )


def _proposal_id(refs):
    return sha256("|".join(sorted(refs)).encode()).hexdigest()[:32]


def reflect(factory, owner):
    """Group independent observations from a rolling week. Only propose a review question."""
    with factory.begin() as db:
        _lock(db, owner)
        rows = db.execute(
            text("""
            SELECT id,scope,body,source_id FROM assistant_memory
            WHERE owner=:owner AND kind='lesson' AND status='saved'
              AND created_at >= now()-interval '7 days' ORDER BY created_at DESC
        """),
            dict(owner=owner),
        )
        groups = defaultdict(dict)
        for row in rows:
            label = topic(row.body)
            if label:
                groups[(row.scope, label)].setdefault(row.source_id or row.id, row)
        for (scope, label), by_source in groups.items():
            entries = list(by_source.values())
            if len(entries) < 2:
                continue
            refs = [r.id for r in entries]
            contrary = [
                r.id
                for r in entries
                if re.search(
                    r"\b(no|not|despite|except|failed|contrary|avoid|without)\b",
                    r.body,
                    re.I,
                )
            ]
            note = (
                f"Review {label} before deciding. Mentioned in {len(entries)} lessons."
            )
            if contrary:
                note += (
                    " Check possible counterexamples "
                    + ", ".join(x[:8] for x in contrary[:3])
                    + "."
                )
            proposal = _proposal_id(refs)
            _insert(
                db,
                owner,
                "principle",
                scope,
                note,
                None,
                citations=refs,
                proposal=proposal,
            )


def _remove_cleanup(factory, owner, ident):
    with factory.begin() as db:
        db.execute(
            text("DELETE FROM assistant_memory_cleanup WHERE owner=:owner AND id=:id"),
            dict(owner=owner, id=ident),
        )


async def cleanup(factory, owner, ident, journal):
    try:
        kwargs = {"journal": True} if journal else {}
        await preferences.memory(owner, "/documents/" + ident, **kwargs)
    except REMOTE_ERRORS:
        return
    await asyncio.to_thread(_remove_cleanup, factory, owner, ident)


def _pending(factory, owner):
    with factory() as db:
        deletes = db.execute(
            text("""
            SELECT owner,id,journal FROM assistant_memory_cleanup
            WHERE owner=:owner LIMIT 10
        """),
            dict(owner=owner),
        ).all()
        saves = db.execute(
            text("""
            SELECT owner,id,kind,body FROM assistant_memory
            WHERE owner=:owner AND status='saved' AND share AND NOT synced
            ORDER BY created_at DESC LIMIT 10
        """),
            dict(owner=owner),
        ).all()
    return deletes, saves


def _ack(factory, row):
    with factory.begin() as db:
        params = dict(owner=row.owner, id=row.id)
        if not db.execute(
            text(
                "UPDATE assistant_memory SET synced=true WHERE owner=:owner AND id=:id"
            ),
            params,
        ).rowcount:
            # A concurrent forget may have completed while a remote write was in flight.
            db.execute(
                text(
                    "INSERT INTO assistant_memory_cleanup VALUES(:owner,:id,:journal) ON CONFLICT DO NOTHING"
                ),
                dict(params, journal=row.kind == "lesson"),
            )


async def sync(factory, owner):
    if not preferences.remote_enabled():
        return
    deletes, saves = await asyncio.to_thread(_pending, factory, owner)
    for item in deletes:
        await cleanup(factory, *item)
    for row in saves:
        label = topic(row.body)
        if not label:
            continue
        try:
            result = await preferences.memory(
                owner,
                "/memories",
                {
                    "async": False,
                    "items": [
                        {
                            "document_id": row.id,
                            "content": f"Approved {row.kind} topic: {label}.",
                            "tags": ["research-review", label],
                            "update_mode": "replace",
                        }
                    ],
                },
                journal=row.kind == "lesson",
            )
            if result.get("success") is True:
                await asyncio.to_thread(_ack, factory, row)
        except REMOTE_ERRORS:
            break


async def change(factory, owner, action, ident, values):
    await asyncio.to_thread(_change, factory, owner, action, ident, values)
    try:
        async with asyncio.timeout(2):
            await sync(factory, owner)
    except TimeoutError:
        pass
    return await asyncio.to_thread(listing, factory, owner)


def _owners(factory):
    with factory() as db:
        return db.execute(
            text("""
            SELECT owner, bool_or(review) FROM (
                SELECT owner,false AS review FROM assistant_memory_cleanup
                UNION ALL SELECT owner,false FROM assistant_memory WHERE share AND NOT synced
                UNION ALL SELECT owner,true FROM assistant_memory
                WHERE kind='lesson' AND status='saved' AND created_at >= now()-interval '7 days'
                  AND extract(isodow FROM now() AT TIME ZONE 'Asia/Kolkata')=7
            ) AS work GROUP BY owner
        """)
        ).all()


async def maintain(factory):
    if not preferences.enabled():
        return
    for owner, review in await asyncio.to_thread(_owners, factory):
        if review:
            await asyncio.to_thread(reflect, factory, owner)
        await sync(factory, owner)


async def run(factory):
    while True:
        try:
            await maintain(factory)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Assistant memory maintenance failed (%s)", type(exc).__name__
            )
        await asyncio.sleep(60)

"""Opt-in grouped research delivery. In-app first, optional ntfy through the existing outbox.

Nothing is stored for an owner without confirmed, unexpired settings. Only text passed as
public_summary can leave the app. Safety notifications do not use this module.
"""

import asyncio
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import logging
import os
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text

from backend.market.market_hours import IST
from backend.notifications.preferences import KEY as PREFERENCES
from backend.strategies.redaction import redact_text

log = logging.getLogger(__name__)

RUN_ID = "assistant-delivery"
GRACE = timedelta(hours=2)
PENDING = timedelta(hours=24)
RETENTION = timedelta(days=7)
MAX_LINKS = 20
MAX_ITEMS = 10
WINDOWS = {
    "morning": ("00:00", "11:59"),
    "intraday": ("09:15", "15:30"),
    "evening": ("15:30", "23:59"),
}
# These recipes only contain index-wide market facts.
PUBLIC_KINDS = {"brief", "screen", "divergence"}
# The title and request of these recipes are generated from their other fields.
CATALOG_KINDS = PUBLIC_KINDS | {"company", "exposure", "derivatives", "journal"}
LABELS = {
    "company": "Company research updated.",
    "exposure": "Portfolio research updated.",
    "derivatives": "Options research updated.",
    "journal": "Journal review ready.",
}
Clock = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]


class Stale(Exception):
    pass


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    morning: Clock | None = None
    intraday: Clock | None = None
    evening: Clock | None = None


class Quiet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: Clock
    end: Clock


class Settings(BaseModel):
    """Every field is required so that the owner confirms each choice."""

    model_config = ConfigDict(extra="forbid")
    channel_id: str | None = Field(min_length=1, max_length=36)
    interrupt: Literal["none", "explicit", "all"]
    schedule: Schedule
    quiet: Quiet | None
    expires_on: date

    @model_validator(mode="after")
    def check(self):
        quiet = self.quiet and self.quiet.model_dump()
        if quiet and quiet["start"] == quiet["end"]:
            raise ValueError("Quiet hours need different start and end times")
        times = {k: v for k, v in self.schedule.model_dump().items() if v}
        for slot, clock in times.items():
            first, last = WINDOWS[slot]
            if not first <= clock <= last:
                raise ValueError(f"Choose a {slot} time from {first} to {last} IST")
            if _inside(quiet, clock):
                raise ValueError(f"The {slot} digest falls in quiet hours")
        if self.channel_id and self.interrupt == "none" and not times:
            raise ValueError("Choose a digest or interruptions, or use in-app only")
        return self


def enabled():
    return (
        os.getenv("KITE_ASSISTANT_ENABLED") == "1"
        and os.getenv("KITE_ASSISTANT_DELIVERY") == "1"
    )


def _today(now):
    return now.astimezone(IST).date()


def _inside(quiet, clock):
    if not quiet:
        return False
    start, end = quiet["start"], quiet["end"]
    if start < end:
        return start <= clock < end
    return clock >= start or clock < end


def in_quiet(quiet, now):
    return _inside(quiet, now.astimezone(IST).strftime("%H:%M"))


def _slot_times(settings, day):
    for slot, clock in settings["schedule"].items():
        if clock:
            yield slot, datetime.combine(day, time.fromisoformat(clock), IST)


def due_digests(settings, confirmed_at, now):
    """Late digests are skipped. Their events stay available for the next one."""
    return [
        (slot, at)
        for slot, at in _slot_times(settings, _today(now))
        if confirmed_at < at <= now < at + GRACE
    ]


def next_digests(settings, now, done=()):
    """done lists today's completed slots. Each slot runs once per day."""
    found = []
    for slot, at in _slot_times(settings, _today(now)):
        if at <= now or slot in done:
            at += timedelta(days=1)
        if at.date().isoformat() <= settings["expires_on"]:
            found.append(dict(slot=slot, at=at))
    return sorted(found, key=lambda x: x["at"])


def push_text(events, digest=None):
    """Return (ASCII title, redacted body). HTTP headers cannot carry other characters."""
    count = len(events)
    updates = f"{count} update" + ("" if count == 1 else "s")
    if digest:
        subject = f"Kite {digest} digest: {updates}"
    elif count > 1:
        subject = f"Kite research: {updates}"
    elif events[0]["explicit"]:
        subject = "Kite research: trigger matched"
    else:
        subject = "Kite research update"
    lines = []
    for event in events[:5]:
        line = event["public_summary"] or (
            "A saved trigger matched."
            if event["explicit"]
            else LABELS.get(event["kind"], "Saved research updated.")
        )
        if len(event["links"]) > 1:
            shared = sum(
                not link["ref"].startswith(("holding:", "strategy:"))
                for link in event["links"]
            )
            if shared > 1:
                line += f" Linked to {shared} items."
        lines.append(line)
    if count > 5:
        lines.append(f"And {count - 5} more.")
    lines.append("Open /assistant?tab=workflows in Kite.")
    return subject, "\n".join(lines)


# Settings: preview, confirm, read and opt out


def _hash(value):
    return sha256(
        json.dumps(value, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _fingerprint(channel):
    """Bind consent to the recipient. Timing and strategy news can change independently."""
    target = dict(channel.destination or {})
    target.pop(PREFERENCES, None)
    return _hash([channel.provider, target, channel.secret_env])


def _matches(channel, settings):
    return (
        str(channel.id) == settings["channel_id"]
        and channel.provider == "ntfy"
        and bool(channel.enabled)
        and _fingerprint(channel) == settings.get("channel_fingerprint")
    )


def _visible(settings):
    """Consent internals stay on the server."""
    hidden = ("channel_fingerprint", "consent")
    return {k: v for k, v in settings.items() if k not in hidden}


def _channels(factory, db, owner):
    from backend.notifications.repository import SqlAlchemyNotificationRepository

    repo = SqlAlchemyNotificationRepository(factory)
    rows = repo.list_channels(owner, db=db)
    return repo, {str(c.id): c for c in rows if c.provider == "ntfy" and c.enabled}


def _describe(settings):
    channel = settings["channel_name"]
    quiet = settings["quiet"]
    digests = [f"{k} {v}" for k, v in settings["schedule"].items() if v]
    lines = ["Research updates appear in the app."]
    if channel:
        lines.append(
            f"ntfy channel “{channel}” gets short text without portfolio, journal or strategy details."
        )
        lines.append(
            {
                "none": "No pushes between digests.",
                "explicit": "Pushes when a trigger you created matches.",
                "all": "Pushes for every new or materially changed research event.",
            }[settings["interrupt"]]
        )
        lines.append(
            "Channel quiet hours also apply. Digests during quiet hours stay in the app. "
            "Queued pushes expire after 2 hours, when either quiet period starts or when you change these settings."
        )
    else:
        lines.append("Nothing is sent outside the app.")
    lines.append(
        "Digests: " + ", ".join(digests) + " IST. Empty digests are skipped."
        if digests
        else "No digests."
    )
    if quiet and channel:
        lines.append(
            f"Quiet hours {quiet['start']} to {quiet['end']} IST. Held pushes arrive together afterwards."
        )
    lines.append(f"Stops after {settings['expires_on']}. Safety alerts are unchanged.")
    return lines


def _sample(settings, now):
    from backend.notifications.message import build_run_message

    if not settings["channel_name"]:
        return None
    example = dict(
        kind="divergence",
        explicit=True,
        links=[1],
        public_summary="Example: NIFTY 50 above previous close · 13/50 advancing.",
    )
    digest = None
    if settings["interrupt"] == "none":
        digest = next(k for k, v in settings["schedule"].items() if v)
    subject, body = push_text([example], digest)
    subject, body = build_run_message(
        run_id=RUN_ID, text=body, subject=subject, fired_at=now, event_id="example"
    )
    return dict(subject=subject, body=body)


def preview(factory, owner, body: Settings, now):
    today = _today(now)
    if not today <= body.expires_on <= today + timedelta(days=366):
        raise ValueError("Choose an expiry from today to 366 days ahead")
    settings = body.model_dump(mode="json")
    with factory.begin() as db:
        settings["channel_name"] = settings["channel_fingerprint"] = None
        if body.channel_id:
            _, channels = _channels(factory, db, owner)
            if body.channel_id not in channels:
                raise ValueError("Choose one of your enabled ntfy channels")
            settings["channel_name"] = channels[body.channel_id].name
            settings["channel_fingerprint"] = _fingerprint(channels[body.channel_id])
        done = set(
            db.scalars(
                text(
                    "SELECT slot FROM assistant_delivery_digests WHERE owner=:owner AND day=:day"
                ),
                dict(owner=owner, day=today),
            )
        )
        version = db.scalar(
            text("SELECT version FROM assistant_delivery_settings WHERE owner=:owner"),
            dict(owner=owner),
        )
        record = dict(
            preview_id=uuid4().hex,
            version=version or 0,
            expires_at=now + timedelta(minutes=10),
        )
        db.execute(
            text(
                "DELETE FROM assistant_delivery_previews WHERE owner=:owner AND expires_at<=:now"
            ),
            dict(owner=owner, now=now),
        )
        db.execute(
            text("""
            INSERT INTO assistant_delivery_previews(owner,id,settings,version,expires_at)
            VALUES (:owner,:preview_id,CAST(:settings AS jsonb),:version,:expires_at)
        """),
            dict(record, owner=owner, settings=json.dumps(settings)),
        )
    return dict(
        record,
        settings=_visible(settings),
        channels=["in_app"] + (["ntfy"] if settings["channel_name"] else []),
        next_digests=next_digests(settings, now, done),
        description=_describe(settings),
        sample=_sample(settings, now),
    )


def confirm(factory, owner, preview_id, now):
    with factory.begin() as db:
        draft = (
            db.execute(
                text("""
            DELETE FROM assistant_delivery_previews WHERE owner=:owner AND id=:id AND expires_at>:now
            RETURNING settings,version
        """),
                dict(owner=owner, id=preview_id, now=now),
            )
            .mappings()
            .first()
        )
        if not draft:
            raise Stale
        new = draft["settings"]
        if new["expires_on"] < _today(now).isoformat():
            raise Stale
        if new["channel_id"]:
            channel = _channels(factory, db, owner)[1].get(new["channel_id"])
            if not channel or not _matches(channel, new):
                raise Stale
        # Versions restart after opt out. This value never repeats, so it ties
        # queued pushes to exactly one confirmation.
        new = {**new, "consent": preview_id}
        old = db.scalar(
            text(
                "SELECT settings FROM assistant_delivery_settings WHERE owner=:owner FOR NO KEY UPDATE"
            ),
            dict(owner=owner),
        )
        if draft["version"]:
            query = """
                UPDATE assistant_delivery_settings SET version=version+1,status='Ready',
                    settings=CAST(:settings AS jsonb),expires_on=:expires_on,confirmed_at=:now
                WHERE owner=:owner AND version=:version RETURNING version
            """
        else:
            query = """
                INSERT INTO assistant_delivery_settings(owner,settings,expires_on,confirmed_at)
                VALUES (:owner,CAST(:settings AS jsonb),:expires_on,:now)
                ON CONFLICT DO NOTHING RETURNING version
            """
        saved = db.scalar(
            text(query),
            dict(
                owner=owner,
                version=draft["version"],
                settings=json.dumps(new),
                expires_on=date.fromisoformat(new["expires_on"]),
                now=now,
            ),
        )
        if not saved:
            raise Stale
        if old and (bool(old["channel_id"]), old["interrupt"]) != (
            bool(new["channel_id"]),
            new["interrupt"],
        ):
            # Turning pushes on must not send a backlog. Pushes held by quiet hours stay due.
            db.execute(
                text("""
                UPDATE assistant_delivery_events SET pushed_revision=revision
                WHERE owner=:owner AND NOT (:loud AND (:everything OR explicit))
            """),
                dict(
                    owner=owner,
                    loud=bool(old["channel_id"]) and old["interrupt"] != "none",
                    everything=old["interrupt"] == "all",
                ),
            )
        if (
            old
            and any(new["schedule"].values())
            and not any(old["schedule"].values())
        ):
            # The first digest starts from now, not from the stored backlog.
            db.execute(
                text(
                    "UPDATE assistant_delivery_events SET digested_revision=revision WHERE owner=:owner"
                ),
                dict(owner=owner),
            )
    return listing(factory, owner, now)


def disable(factory, owner):
    with factory.begin() as db:
        # Events and digests cascade. Clearing previews prevents a later accidental opt-in.
        for table in ("previews", "settings"):
            db.execute(
                text(f"DELETE FROM assistant_delivery_{table} WHERE owner=:owner"),
                dict(owner=owner),
            )


def mark_read(factory, owner, event_id, revision):
    with factory.begin() as db:
        return (
            db.execute(
                text("""
            UPDATE assistant_delivery_events
            SET read_revision=GREATEST(read_revision,LEAST(revision,:revision))
            WHERE owner=:owner AND id=:id
        """),
                dict(owner=owner, id=event_id, revision=revision),
            ).rowcount
            == 1
        )


def listing(factory, owner, now):
    with factory() as db:
        params = dict(owner=owner)
        row = (
            db.execute(
                text("""
            SELECT version,settings,status,expires_on FROM assistant_delivery_settings WHERE owner=:owner
        """),
                params,
            )
            .mappings()
            .first()
        )
        events = (
            db.execute(
                text("""
            SELECT id,kind,summary,explicit,revision,revision>read_revision AS unread,updated_at,links
            FROM assistant_delivery_events WHERE owner=:owner ORDER BY updated_at DESC,id LIMIT 30
        """),
                params,
            )
            .mappings()
            .all()
        )
        unread = db.scalar(
            text("""
            SELECT count(*) FROM assistant_delivery_events
            WHERE owner=:owner AND revision>read_revision
        """),
            params,
        )
        digests = (
            db.execute(
                text("""
            SELECT id,slot,logical_at,total,items FROM assistant_delivery_digests
            WHERE owner=:owner AND total>0 ORDER BY logical_at DESC,id LIMIT 10
        """),
                params,
            )
            .mappings()
            .all()
        )
        channels = [
            dict(id=k, name=c.name) for k, c in _channels(factory, db, owner)[1].items()
        ]
    active = bool(row and row["expires_on"] >= _today(now))
    return dict(
        active=active,
        version=row["version"] if row else 0,
        status=row["status"] if active else "Expired" if row else "Off",
        settings=_visible(row["settings"]) if row else None,
        channels=channels,
        unread=unread,
        events=list(map(dict, events)),
        digests=[dict(d, title=d["slot"].capitalize() + " digest") for d in digests],
    )


# Event hooks


def _links(links):
    found = {}
    for link in links:
        href = str(link["href"])
        if (
            not href.startswith("/")
            or href.startswith("//")
            or "\\" in href
            or len(href) > 300
        ):
            raise ValueError("Links must be paths inside the app")
        ref = str(link["ref"])[:200]
        found[ref] = dict(
            ref=ref, label=redact_text(str(link["label"]))[:120], href=href
        )
    return found


def record(
    db,
    owner,
    *,
    event_key,
    kind,
    summary,
    material,
    observed_at,
    now,
    links=(),
    explicit=False,
    public_summary=None,
):
    """Group one event in the caller's transaction. Replays only merge links."""
    if not enabled():
        return None
    if observed_at.tzinfo is None or now.tzinfo is None:
        raise ValueError("Delivery times need a timezone")
    added = _links(links)
    # The key lock serialises against opt out without blocking a digest.
    active = db.scalar(
        text("""
        SELECT 1 FROM assistant_delivery_settings
        WHERE owner=:owner AND expires_on>=:today FOR KEY SHARE
    """),
        dict(owner=owner, today=_today(now)),
    )
    if not active:
        return None
    values = dict(
        owner=owner,
        id=_hash([owner, event_key])[:32],
        kind=str(kind)[:40],
        summary=redact_text(summary)[:500],
        public=redact_text(public_summary)[:300] if public_summary else None,
        material=_hash(material),
        links=json.dumps(list(added.values())[-MAX_LINKS:]),
        explicit=bool(explicit),
        observed=observed_at,
        now=now,
    )
    created = db.scalar(
        text("""
        INSERT INTO assistant_delivery_events
            (owner,id,kind,summary,public_summary,material,links,explicit,observed_at,updated_at)
        VALUES (:owner,:id,:kind,:summary,:public,:material,CAST(:links AS jsonb),:explicit,:observed,:now)
        ON CONFLICT DO NOTHING RETURNING id
    """),
        values,
    )
    if created:
        return created
    row = (
        db.execute(
            text("""
        SELECT material,links,explicit,observed_at FROM assistant_delivery_events
        WHERE owner=:owner AND id=:id FOR UPDATE
    """),
            values,
        )
        .mappings()
        .one()
    )
    merged = {link["ref"]: link for link in row["links"] if link["ref"] not in added}
    merged.update(added)
    values["links"] = json.dumps(list(merged.values())[-MAX_LINKS:])
    changed = observed_at > row["observed_at"] and values["material"] != row["material"]
    query = """
        UPDATE assistant_delivery_events SET links=CAST(:links AS jsonb),
            explicit=explicit OR :explicit,observed_at=GREATEST(observed_at,:observed)
    """
    if changed:
        query += ",revision=revision+1,summary=:summary,public_summary=:public,material=:material"
    if changed or (explicit and not row["explicit"]):
        query += ",updated_at=:now"
    db.execute(text(query + " WHERE owner=:owner AND id=:id"), values)
    return values["id"]


def _record_safely(db, job, build):
    """Delivery problems must never lose the research result being saved."""
    if not enabled():
        return None
    try:
        with db.begin_nested():
            return record(db, job["owner"], **build())
    except Exception as exc:
        log.warning("Delivery event not recorded (%s)", type(exc).__name__)
        return None


def _run_event(job, run_id, slot, result, now, material):
    recipe = job["recipe"]
    kind = recipe["kind"]
    saved = run_id is not None and recipe.get("retention") != 0
    ignored = {"title", "request", "schedule"} if kind in CATALOG_KINDS else set()
    identity = {k: v for k, v in recipe.items() if k not in ignored}
    if material is None:
        report = result.get("report")
        members = report.get("members") if isinstance(report, dict) else None
        # Each confirmed divergence is a new occurrence, even when the counts repeat.
        material = (
            slot.isoformat()
            if kind == "divergence"
            else [
                result["summary"],
                result.get("matched"),
                [m.get("symbol") for m in members or [] if isinstance(m, dict)],
            ]
        )
    title = str(recipe.get("title") or "Saved research")
    target = f"run={run_id}" if saved else f"workflow={job['id']}"
    return dict(
        event_key=["run", identity, _today(slot).isoformat()],
        kind=kind,
        summary=result["summary"]
        if saved
        else "Research finished. Its result was not saved.",
        public_summary=result["summary"] if saved and kind in PUBLIC_KINDS else None,
        material=material,
        observed_at=slot,
        now=now,
        explicit=kind == "divergence" or result.get("matched") is True,
        links=[
            dict(
                ref=f"workflow:{job['id']}",
                label=title,
                href=f"/alerts/screeners?workflow={job['id']}"
                if kind == "analysis"
                else "/assistant?tab=workflows&" + target,
            )
        ],
    )


def record_run(db, job, run_id, slot, result, now, *, material=None):
    """Hook for a scheduled run that produced a notice. run_id is None when it was not stored."""
    return _record_safely(
        db,
        job,
        lambda: _run_event(job, run_id, slot, result, now, material),
    )


def _watch_event(job, key, payload, now, extra=()):
    rule = job["rule"]
    skill = rule["skill"]
    event_key, material = [skill, key], key
    if skill == "breadth":
        event_key += [rule["scope"], rule["below"]]
    elif skill == "news":
        # One article can match several followed stocks. The summary includes the stock.
        material = payload["card"]["rows"][0]["value"]
    return dict(
        event_key=event_key,
        kind=skill,
        summary=payload["summary"],
        # News and event names are third-party text. News also reveals followed stocks.
        public_summary=payload["summary"] if skill == "breadth" else None,
        material=material,
        observed_at=now,
        now=now,
        explicit=True,
        links=[
            dict(
                ref=f"watch:{job['id']}",
                label=f"{rule['scope']} {skill} watch",
                href="/alerts",
            ),
            *extra,
        ],
    )


def record_watch(db, job, key, payload, now, extra=()):
    """Hook for a newly inserted watch notice."""
    return _record_safely(
        db, job, lambda: _watch_event(job, key, payload, now, extra)
    )


# Scheduler


def _mark(db, owner, column, rows):
    # Mark the revision that was read, so a concurrent change remains due.
    if rows:
        db.execute(
            text(f"""
            UPDATE assistant_delivery_events SET {column}=GREATEST({column},:revision)
            WHERE owner=:owner AND id=:id
        """),
            [dict(owner=owner, id=r["id"], revision=r["revision"]) for r in rows],
        )


def _push_deadline(settings, fired_at, channel=None):
    """Latest send time for a push queued at fired_at, or None if it must not be sent."""
    fired = fired_at.astimezone(IST)
    preferences = (channel.destination or {}).get(PREFERENCES, {}) if channel is not None else {}
    channel_quiet = None
    if preferences.get("quiet_from"):
        channel_quiet = dict(start=preferences["quiet_from"], end=preferences["quiet_to"])
    expires_on = date.fromisoformat(settings["expires_on"])
    limits = [
        fired + GRACE,
        datetime.combine(expires_on + timedelta(days=1), time(), IST),
    ]
    for quiet in (settings["quiet"], channel_quiet):
        if not quiet:
            continue
        if in_quiet(quiet, fired):
            return None
        start = datetime.combine(fired.date(), time.fromisoformat(quiet["start"]), IST)
        limits.append(start if start > fired else start + timedelta(days=1))
    return min(limits)


def push_deadline(factory, owner, channel, occurrence_key, fired_at):
    """Check stored consent for one queued push. Called by the notification worker.

    None means never send. This does not read feature flags, because the worker
    may run with a different environment from the app.
    """
    with factory() as db:
        settings = db.scalar(
            text("SELECT settings FROM assistant_delivery_settings WHERE owner=:owner"),
            dict(owner=owner),
        )
    if (
        not settings
        or not settings.get("consent")
        or not str(occurrence_key).startswith(
            f"hosted-run:{RUN_ID}:{settings['consent']}:"
        )
        or channel.owner_id != owner
        or not _matches(channel, settings)
    ):
        return None
    return _push_deadline(settings, fired_at, channel)


def _push(repo, db, owner, channel, rows, now, digest=None):
    name, consent = channel
    subject, body = push_text(rows, digest)
    repo.enqueue_run_notification(
        owner_id=owner,
        run_id=RUN_ID,
        channel_names=[name],
        text=body,
        subject=subject,
        # The outbox row and the marker commit together under the owner's lock.
        # The worker matches the prefix against the current confirmation.
        idempotency_key=f"{consent}:{uuid4().hex[:16]}",
        occurred_at=now,
        db=db,
    )
    _mark(db, owner, "pushed_revision", rows)


def _interrupt(repo, db, owner, channel, everything, now):
    rows = (
        db.execute(
            text("""
        SELECT id,revision,kind,public_summary,explicit,links FROM assistant_delivery_events
        WHERE owner=:owner AND pushed_revision<revision AND read_revision<revision
            AND updated_at>:cutoff AND (:everything OR explicit)
        ORDER BY explicit DESC,updated_at,id
    """),
            dict(owner=owner, everything=everything, cutoff=now - PENDING),
        )
        .mappings()
        .all()
    )
    if rows:
        _push(repo, db, owner, channel, rows, now)


def _digest(repo, db, owner, channel, slot, at, now):
    done = db.scalar(
        text(
            "SELECT 1 FROM assistant_delivery_digests WHERE owner=:owner AND slot=:slot AND day=:day"
        ),
        dict(owner=owner, slot=slot, day=at.date()),
    )
    if done:
        return
    rows = (
        db.execute(
            text("""
        SELECT id,revision,pushed_revision,read_revision,kind,summary,public_summary,explicit,links
        FROM assistant_delivery_events WHERE owner=:owner AND digested_revision<revision
        ORDER BY explicit DESC,jsonb_array_length(links) DESC,updated_at DESC,id
    """),
            dict(owner=owner),
        )
        .mappings()
        .all()
    )
    items = [
        {k: r[k] for k in ("id", "revision", "kind", "summary", "explicit", "links")}
        for r in rows[:MAX_ITEMS]
    ]
    db.execute(
        text("""
        INSERT INTO assistant_delivery_digests(owner,id,slot,day,logical_at,total,items)
        VALUES (:owner,:id,:slot,:day,:at,:total,CAST(:items AS jsonb))
    """),
        dict(
            owner=owner,
            id=uuid4().hex,
            slot=slot,
            day=at.date(),
            at=at,
            total=len(rows),
            items=json.dumps(items),
        ),
    )
    _mark(db, owner, "digested_revision", rows)
    fresh = [
        r for r in rows if max(r["pushed_revision"], r["read_revision"]) < r["revision"]
    ]
    if channel and fresh:
        _push(repo, db, owner, channel, fresh, now, slot)


def _deliver(factory, owner, now):
    with factory.begin() as db:
        row = (
            db.execute(
                text("""
            SELECT settings,confirmed_at,status FROM assistant_delivery_settings
            WHERE owner=:owner AND expires_on>=:today FOR NO KEY UPDATE SKIP LOCKED
        """),
                dict(owner=owner, today=_today(now)),
            )
            .mappings()
            .first()
        )
        if not row:
            return
        settings = row["settings"]
        status = "Ready"
        repo = channel = None
        if settings["channel_id"]:
            repo, channels = _channels(factory, db, owner)
            target = channels.get(settings["channel_id"])
            if (
                not target
                or not settings.get("consent")
                or not _matches(target, settings)
            ):
                status = "Channel unavailable"
            elif _push_deadline(settings, now, target) is not None:
                channel = target.name, settings["consent"]
        steps = []
        if channel and settings["interrupt"] != "none":
            everything = settings["interrupt"] == "all"
            steps.append((_interrupt, (channel, everything, now)))
        for slot, at in due_digests(settings, row["confirmed_at"], now):
            steps.append((_digest, (channel, slot, at, now)))
        for step, args in steps:
            try:
                # A failed step rolls back whole and is retried on the next tick.
                with db.begin_nested():
                    step(repo, db, owner, *args)
            except Exception as exc:
                log.warning("Delivery step failed (%s)", type(exc).__name__)
                status = "Push failed"
        if status != row["status"]:
            db.execute(
                text(
                    "UPDATE assistant_delivery_settings SET status=:status WHERE owner=:owner"
                ),
                dict(owner=owner, status=status),
            )


def _purge(factory, now):
    """Applies to every owner, including those whose settings have expired."""
    with factory.begin() as db:
        for table, column in (("events", "updated_at"), ("digests", "logical_at")):
            db.execute(
                text(f"DELETE FROM assistant_delivery_{table} WHERE {column}<:cutoff"),
                dict(cutoff=now - RETENTION),
            )


def tick(factory, now):
    """Queue due pushes and digests. The notification worker does the sending."""
    if not enabled():
        return
    try:
        _purge(factory, now)
    except Exception as exc:
        log.warning("Delivery cleanup unavailable (%s)", type(exc).__name__)
    with factory() as db:
        owners = list(
            db.scalars(
                text(
                    "SELECT owner FROM assistant_delivery_settings WHERE expires_on>=:today"
                ),
                dict(today=_today(now)),
            )
        )
    for owner in owners:
        try:
            _deliver(factory, owner, now)
        except Exception as exc:
            log.warning("Delivery unavailable (%s)", type(exc).__name__)


async def run(factory):
    while enabled():
        try:
            await asyncio.to_thread(tick, factory, datetime.now(timezone.utc))
        except Exception as exc:
            log.warning("Delivery check unavailable (%s)", type(exc).__name__)
        await asyncio.sleep(30)

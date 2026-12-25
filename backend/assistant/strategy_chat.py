"""Private strategy conversation. Only an explicit confirmation can save a note or watch."""

import asyncio
import json
import re
from datetime import date as Day
from hashlib import sha256
from types import SimpleNamespace
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from backend.assistant import (
    memory_learning,
    pi,
    preferences,
    store,
    strategy_ai,
    strategy_answers,
    strategy_context,
    strategy_monitor,
)
from backend.strategies.redaction import redact_text


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Literal["paper", "live", "dry_run"]
    version_id: str | None = Field(None, min_length=1, max_length=255)
    job_id: str | None = Field(None, min_length=1, max_length=255)
    evaluation_id: str | None = Field(None, min_length=1, max_length=255)
    date: Day | None = None


class Confirmation(Selection):
    message_id: UUID


class Question(Confirmation):
    model: str | None = Field(None, pattern=pi.MODEL_ID)
    question: str = Field(min_length=1, max_length=800)


def _context(factory, owner, sid, pick, entry=False):
    ctx = strategy_context.context(
        factory,
        owner,
        sid,
        pick.mode,
        store.now(),
        job_id=pick.job_id,
        version_id=pick.version_id,
        evaluation_id=pick.evaluation_id,
        day=pick.date,
        include_entry=entry,
    )
    scope = ctx["scope"]
    with factory() as db:
        strategy = strategy_context.setup(db, owner, sid)
        scheduled = strategy_monitor._schedule(
            db, owner, sid, strategy.account, pick.mode
        )
    if scheduled and not scope["version_id"]:
        scope.update(version_id=scheduled.version_id, version_number=scheduled.version)
    ctx["scheduled"] = scheduled
    return ctx


def _keys(ctx):
    s = ctx["scope"]
    key = [s["strategy_id"], s["mode"], s["version_id"]]
    memory = "setup-" + sha256(json.dumps(key).encode()).hexdigest()[:32]
    # Keep each decision and date isolated. Only approved notes follow a version across runs.
    thread = key + [s["job_id"], s["run_id"], s["evaluation_id"], s["day"]]
    return memory, sha256(json.dumps(thread).encode()).hexdigest()


def _display(row):
    return {
        k: row[k]
        for k in (
            "id",
            "question",
            "answer",
            "as_of",
            "sources",
            "engine",
            "suggestions",
            "preview",
        )
        if k in row
    }


def _watch_scope(ctx):
    scheduled = ctx["scheduled"]
    version = scheduled.version_id if scheduled else None
    return {"scope": dict(ctx["scope"], version_id=version)}


def history(factory, owner, sid, pick):
    ctx = _context(factory, owner, sid, pick)
    _, thread = _keys(ctx)
    rows = store.history(factory, "strategy:" + owner, thread)
    return dict(
        turns=[_display(r) for r in rows],
        monitor=strategy_monitor.current(factory, owner, _watch_scope(ctx)),
    )


_REMEMBER = re.compile(
    r"^(?:please )?(?:remember|make a note|save (?:a |this )?(?:note|lesson))\b[\s,:-]*(?:that\s+)?(.+)$",
    re.I | re.S,
)
_ACTION = re.compile(
    r"^(?:(?:please|can you|could you|now|go ahead and)\s+)*(?:buy|sell|execute|approve|reject|cancel|place|modify|flatten|close|square off|exit|trade|rebalance|deploy|start trading|pause trading|change (?:my |the )?(?:risk|stop|schedule))\b",
    re.I,
)
_HINTS = {
    "decision": ["What prevented a trade?", "What changed since entry?"],
    "entry": ["How much was due to theta versus IV?", "What is missing?"],
    "positions": ["Which holdings are losing momentum?"],
    "momentum": ["How did this strategy perform?"],
    "rules": ["Which settings applied to this run?"],
}


async def _reply(factory, owner, ctx, question, previous):
    key, _ = _keys(ctx)
    preview = None
    ai = False
    sources = []
    intent = "unsupported"
    save = _REMEMBER.fullmatch(question)
    if _ACTION.search(question):
        answer = "I can explain this setup, but I can’t trade, approve orders or change strategy settings."
    elif save:
        note = save[1].strip()
        if not preferences.enabled() or not ctx["scope"]["version_id"]:
            answer = "Saving notes requires memory and a selected strategy version."
        elif not 1 <= len(note) <= 500:
            answer = "Use 1 to 500 characters for a note."
        else:
            answer = "Save this note for this version and mode? Text stays local. If Hindsight is enabled, only approved topic labels are shared."
            preview = dict(kind="memory", label=note, action="save")
    else:
        try:
            preview = strategy_monitor.preview(question)
        except ValueError as exc:
            return dict(answer=str(exc), intent=intent, sources=[], engine="local")
        if preview:
            scheduled = ctx["scheduled"]
            if not scheduled and preview["action"] != "stop":
                return dict(
                    answer="No active schedule in this mode. Nothing was saved.",
                    sources=[],
                    engine="local",
                    intent=intent,
                )
            if scheduled:
                preview["version"] = scheduled.version_id
                preview["label"] = (
                    f"Scheduled version {scheduled.version}. " + preview["label"]
                )
            answer = (
                "Review this in-app monitoring rule. Nothing changes until you confirm."
            )
        else:
            prior = previous.get("intent") if previous else None
            name = ctx["scope"]["strategy_name"]

            def masked(value):
                return (
                    re.sub(re.escape(name), "_", value, flags=re.I) if name else value
                )

            intents, ai, general = await strategy_ai.plan(
                masked(question),
                prior,
                masked(previous["question"])
                if previous and prior not in (None, "unsupported", "memory")
                else None,
            )
            if (
                set(intents) & {"entry", "positions", "missing", "market"}
                and ctx["scope"]["run_id"]
            ):
                # Expensive fill reads only for relevant questions, pinned across the model wait.
                scope = ctx["scope"]
                pick = Selection(
                    mode=scope["mode"],
                    job_id=scope["job_id"],
                    version_id=scope["version_id"],
                    date=scope["day"],
                    evaluation_id=scope["evaluation_id"],
                )
                entry = await asyncio.to_thread(
                    _context, factory, owner, scope["strategy_id"], pick, True
                )
                if _keys(entry) != _keys(ctx):
                    raise HTTPException(
                        409, "The selected run changed. Refresh and ask again."
                    )
                ctx["since_entry"] = entry["since_entry"]
            intent = intents[0]
            sections = []
            for part in intents:
                if part == "memory":
                    sections.append("Saved research notes for this version and mode")
                elif part == "unsupported":
                    sections.append(
                        "I couldn’t answer that part from this setup’s records. Try asking why a trade was skipped or which holdings weakened."
                    )
                else:
                    result, labels = await asyncio.to_thread(
                        strategy_answers.answer,
                        factory,
                        owner,
                        ctx,
                        part,
                        question,
                        store.now(),
                    )
                    scheduled = ctx["scheduled"]
                    if (
                        part in ("rules", "settings", "decision")
                        and scheduled
                        and scheduled.version_id != ctx["scope"]["version_id"]
                    ):
                        result = (
                            f"Selected run v{ctx['scope']['version_number']}. The schedule now uses v{scheduled.version}.\n"
                            + result
                        )
                    sections.append(result)
                    sources.extend(labels)
            if general:
                sections.append("General AI context · " + general)
            sources = list(dict.fromkeys(sources))
            answer = "\n\n".join(sections)
            if intent not in ("unsupported", "missing") or "memory" in intents:
                notes = await memory_learning.recall(
                    factory,
                    owner,
                    key,
                    "derivatives" if intent == "entry" else "journal",
                )
                notes = [r["text"] for r in notes if r["scope"] == key]
                if notes:
                    answer += (
                        "\n\n"
                        + ("Your note · " if intent != "memory" else "")
                        + "\n".join(notes[: 5 if "memory" in intents else 1])
                    )
                    sources = [*sources, strategy_answers.MEMORY]
                elif "memory" in intents:
                    answer += (
                        "\nNo approved notes here yet. Type “Remember …” to add one."
                    )
    turn = dict(
        answer=redact_text(answer),
        sources=sources,
        intent=intent,
        engine="ai" if ai else "local",
        suggestions=_HINTS.get(intent, []),
    )
    if preview:
        turn["preview"] = preview
    return turn


async def ask(factory, owner, sid, body):
    if "\x00" in body.question or redact_text(body.question) != body.question:
        raise HTTPException(422, "Remove credentials or control characters")
    ctx = await asyncio.to_thread(_context, factory, owner, sid, body)
    _, thread = _keys(ctx)
    private = "strategy:" + owner
    stamp, existing = await asyncio.to_thread(
        store.reserve,
        factory,
        private,
        SimpleNamespace(message_id=body.message_id, thread_id=thread),
    )
    if not stamp:
        if existing and existing["question"] == body.question:
            return _display(existing)
        raise HTTPException(409, "Message in progress or already used")
    try:
        rows = await asyncio.to_thread(store.history, factory, private, thread)
        # Shortening the last answer needs no model and keeps its own data time.
        turn = strategy_answers.follow_up(body.question, rows)
        if turn:
            turn["suggestions"] = _HINTS.get(turn["intent"], [])
        else:
            async with asyncio.timeout(35):
                with pi.using(body.model):
                    turn = await _reply(
                        factory, owner, ctx, body.question, rows[-1] if rows else None
                    )
        turn.setdefault("as_of", ctx["as_of"].isoformat())
        turn.update(
            id=str(body.message_id),
            question=body.question,
            text=body.question,
            scope="strategy",
        )
        if not await asyncio.to_thread(
            store.finish, factory, private, body.message_id, stamp, turn
        ):
            raise HTTPException(409, "Conversation changed. Refresh and try again.")
        return _display(turn)
    except (Exception, asyncio.CancelledError) as exc:
        await asyncio.to_thread(store.finish, factory, private, body.message_id, stamp)
        if isinstance(exc, (asyncio.CancelledError, HTTPException)):
            raise
        raise HTTPException(
            503, "Strategy chat unavailable. Retry in a moment."
        ) from None


def confirm(factory, owner, sid, body):
    ctx = _context(factory, owner, sid, body)
    memory, thread = _keys(ctx)
    params = dict(owner="strategy:" + owner, thread=thread, id=str(body.message_id))
    with factory.begin() as db:
        db.execute(text("SET LOCAL lock_timeout='2s'"))
        row = db.execute(
            text("""
            SELECT id, payload FROM assistant_turns WHERE owner=:owner AND thread_id=:thread
            ORDER BY created_at DESC,id DESC LIMIT 1 FOR UPDATE
        """),
            params,
        ).first()
        if not row or row.id != params["id"] or not (row.payload or {}).get("preview"):
            raise HTTPException(409, "Preview changed or already confirmed")
        preview = row.payload["preview"]
        if preview["kind"] == "memory":
            if not preferences.enabled() or not ctx["scope"]["version_id"]:
                raise HTTPException(409, "Memory unavailable")
            memory_learning._lock(db, owner)
            memory_learning._insert(
                db, owner, "lesson", memory, preview["label"], row.id
            )
            message = "Saved to this strategy’s memory."
        else:
            try:
                target = _watch_scope(ctx)
                if preview.get("version") != target["scope"]["version_id"]:
                    raise HTTPException(409, "Scheduled version changed. Ask again.")
                message = strategy_monitor.apply_confirmed(
                    db, owner, target, preview["action"]
                )
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
        db.execute(
            text("""
            UPDATE assistant_turns SET payload=(payload - 'preview') ||
                jsonb_build_object('answer',CAST(:message AS text))
            WHERE owner=:owner AND thread_id=:thread AND id=:id
        """),
            dict(params, message=message),
        )
    return dict(
        message=message,
        monitor=strategy_monitor.current(factory, owner, _watch_scope(ctx)),
    )

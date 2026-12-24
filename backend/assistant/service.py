"""Build answers from verified public figures and label optional model interpretations."""

from datetime import datetime
import re
import asyncio
import time

from sqlalchemy import text

from backend.assistant import (
    analysis,
    analysis_parser,
    evidence,
    explanation,
    investigation,
    market_context,
    newsy,
    pi,
    preferences,
    recipes,
    session_questions,
    store,
    watches,
)
from backend.market import calendar, movers
from backend.market.market_hours import IST


def preview(intent):
    return dict(
        skill=intent.skill,
        scope="IN" if intent.skill == "events" else intent.scope,
        below=intent.below if intent.skill == "breadth" else None,
        results_only=intent.detail == "results",
    )


async def stock_news(intent, factory, owner):
    scope = intent.scope
    items = await newsy.fetch_news(scope)
    labels = await pi.labels(items)
    remember, note = await preferences.preference(factory, owner, scope)
    rows = []
    for item, label in zip(items, labels):
        stamp = datetime.fromisoformat(item["published_at"]).astimezone(IST)
        kind = {"results": "Possible results", "meeting": "Possible meeting"}.get(
            label, ""
        )
        rows.append(
            {
                "label": f"{stamp:%d %b %H:%M} IST" + (f" · {kind}" if kind else ""),
                "value": item["title"],
                "url": item["url"],
            }
        )
    warnings = [
        "Limited to matching headlines in a 24-hour Newsy sample. Verify against the original source."
    ]
    if note:
        warnings.append(note)
    if any(label is None for label in labels):
        warnings.append("Some headlines are unclassified.")
    if remember or intent.detail == "results":
        rows.sort(key=lambda row: not watches.published(row["value"]))
        count = sum(watches.published(r["value"]) for r in rows)
        summary = f"{count} likely results headlines for {scope}. Other matches are shown below them."
    else:
        summary = f"{len(items)} matching headlines for {scope} in this sample."
    return dict(
        title=f"{scope} news",
        rows=rows,
        as_of=store.now().isoformat(),
        source="Newsy",
        warnings=warnings,
        summary=summary
        if items
        else "No matching headlines in this sample. Coverage is limited.",
    )


def compare(card, prior):
    if (
        not prior
        or prior["warnings"]
        or card["warnings"]
        or prior["as_of"] >= card["as_of"]
    ):
        return "No earlier comparable observation is available. " + card["summary"]
    before = {r["label"]: r["value"] for r in prior["rows"]}
    after = {r["label"]: r["value"] for r in card["rows"]}
    if before.get("Priced") != after.get("Priced") or before.get(
        "Baseline"
    ) != after.get("Baseline"):
        return "Coverage or baseline changed. " + card["summary"]
    old = datetime.fromisoformat(prior["as_of"]).astimezone(IST)
    if old.date() != datetime.fromisoformat(card["as_of"]).astimezone(IST).date():
        return "No comparable snapshot from this session. " + card["summary"]
    delta = int(after["Advancing"]) - int(before["Advancing"])
    return (
        f"Advancing count changed by {delta:+d} since {old:%H:%M} IST. "
        + card["summary"]
    )


def _strategy_link(factory,owner,name):
    # Resolve only an exact, unambiguous name. Context and account checks run again on open.
    from backend.assistant.strategy_context import setup

    with factory() as db:
        ids = db.scalars(text("""
            SELECT id FROM strategies WHERE owner_id=:owner AND lower(name)=lower(:name) LIMIT 2
        """),dict(owner=owner,name=name)).all()
        if len(ids)!=1:
            return dict(answer="I need an exact, unique setup name. You can also open the setup in Strategies.")
        strategy = setup(db,owner,ids[0])
        return dict(strategy_id=strategy.id,answer=f"Open {strategy.name} to choose a run and review its decisions locally.")


FRESH_NOTE = " This is a fresh screen, so your earlier follow-up filters were not applied."


async def _screen(result, factory, values):
    try:
        recipe = analysis.validate(values)
    except ValueError as exc:
        return dict(result, answer=str(exc))
    sample = await analysis.evaluate(factory, recipe, store.now(), interactive=True)
    return dict(
        result,
        skill="analysis",
        scope="NIFTY",
        recipe=recipe,
        answer=sample.pop("summary"),
        **sample,
    )


def _last_analysis(history, scope):
    """The turn a local follow-up is about. Looks back only past refused follow-ups in this scope."""
    for turn in reversed(history):
        if turn.get("scope") != scope:
            break
        evidence_found = turn.get("recipe") or turn.get("reference")
        refused = not evidence_found and not turn.get("card") and (
            turn.get("skill") == "analysis"
            # A refused new screen is a change of subject, not a follow-up.
            or turn.get("analysis_gap")
            and analysis.needs_last_group(turn.get("text") or "", {})
        )
        if not refused:
            return turn if evidence_found or turn is history[-1] else {}
    return {}


async def _explain(message, kind, prior, started):
    if (
        prior.get("skill") == "investigation"
        and prior.get("card")
        and prior.get("scope") == message.scope
    ):
        return investigation.follow_up(message, kind, prior)
    return await explanation.follow_up(message, kind, prior, started)


async def answer(message, history, deps, factory, owner):
    started = time.monotonic()
    # An explanation adds no new evidence. Keep edits tied to the source card.
    history = [turn for turn in history if not turn.get("explains")]
    if not message.skill and (kind := explanation.wanted(message.text)):
        return await _explain(message, kind, history[-1] if history else {}, started)
    result = await _answer(message, history, deps, factory, owner, started)
    if result.get("explains"):
        return result
    return await explanation.enrich(message, result, started)


def _destination(question):
    """Offer existing controls. No provider receives names or chooses an action."""
    text = " ".join(question.casefold().split()).strip(" .?!")
    if re.fullmatch(r"(?:please )?(?:pause|resume|stop|disable|delete)(?: it| that| this)?", text):
        return dict(answer="Which alert or screener do you mean? Nothing changed. Select it in Alerts or Screeners.")
    if not re.match(
        r"^(?:(?:please|can you|could you) )*(?:show|list|view|open|manage|find|what|which|where|how many|"
        r"pause|resume|enable|disable|stop|archive|delete|remove|edit|change|update|turn off|turn on)\b", text
    ):
        return None
    for pattern, destination, label in (
        (r"rankings?", "rankings", "Rankings"),
        (r"screeners?|saved scans?", "screeners", "Screeners"),
        (r"scheduled reports?|workflows?|follows?|delivery settings|notifications?", "updates", "Reports and rules"),
        (r"alerts?", "alerts", "Alerts"),
    ):
        if re.search(rf"\b(?:{pattern})\b", text):
            return dict(open=destination, answer=f"Open {label} to review or change the saved items. Nothing changed.")
    return None


async def _answer(message, history, deps, factory, owner, started):
    recipe = None
    if message.skill is None:
        try:
            recipe = recipes.parse(message.text)
        except ValueError:
            pass
    result = {
        **message.model_dump(mode="json"),
        "created_at": store.now().isoformat(),
        "skill": "unsupported",
    }
    if not recipe and message.skill is None:
        if destination := _destination(message.text):
            return dict(result, **destination)
        if re.fullmatch(r"what changed[?.! ]*", message.text, re.I):
            return dict(result, answer="Which period should I compare? Try the last hour, or ask about the previous close.")
    if not recipe and re.search(r"\bstrateg(?:y|ies)\b",message.text,re.I):
        named = re.fullmatch(r"(?:ask about|explain|open|review) (?:my )?strategy[ :]+(.{1,180}?)\??",message.text,re.I)
        if named:
            return dict(result,**await asyncio.to_thread(_strategy_link,factory,owner,named[1]))
        return dict(result,answer="Type “Explain strategy” followed by the exact setup name, or open the strategy and choose Ask about this strategy.")
    # Private reviews are explicit local tools and never provider-selected.
    if not recipe and private_question(message.text):
        return dict(
            result,
            answer="Open local Ask Journal or Portfolio events in AI to review private records.",
        )
    # Public notices are matched and filtered here. The question never leaves the app.
    if not recipe and message.skill is None:
        if wanted := market_context.notice_request(message.text):
            card = await market_context.notices(deps, store.now(), *wanted)
            if card is None:
                name = market_context.NOTICES[wanted[0]]
                return dict(result, skill="notices", answer=f"{name}: source unavailable. Nothing was checked.")
            return dict(result, skill="notices", answer=card.pop("summary"), card=card)
        if day := session_questions.wanted(message.text):
            return dict(result, skill="sessions", **await session_questions.lookup(day, store.now()))
        if found := await investigation.answer(message, deps, factory, started):
            return dict(result, **found)
    # A user can change the symbol in the composer without starting a new
    # thread. Never reuse another scope's cohort, window or model topic.
    if history and history[-1].get("scope") != message.scope:
        history = []
    prior = history[-1] if history else {}
    # For local follow-ups only. The model still gets the previous turn.
    last = _last_analysis(history, message.scope)
    if not recipe and message.skill is None:
        refined = analysis.refine(message.text, last)
        if refined:
            # Keep the scope that was asked, so a refusal elsewhere never looks like a NIFTY turn.
            return dict(result, skill="analysis", **refined)
        try:
            parsed = analysis_parser.parse_question(
                # An edit starts from the screen itself, before any follow-up filters.
                message.text, last.get("reference") or last.get("recipe")
            )
        except ValueError as exc:
            return dict(result, answer=str(exc), analysis_gap=True)
        if parsed:
            # Right after a narrowed answer, a new period still means the whole screen.
            edits = last is prior and analysis.changes_period(message.text)
            if not edits and analysis.needs_last_group(message.text, last):
                return dict(result, skill="analysis", answer=analysis.GROUP_HELP)
            if message.scope != "NIFTY" and not re.search(
                r"\bnifty ?50\b", message.text, re.I
            ):
                return dict(
                    result,
                    answer="These screeners cover NIFTY 50. Select NIFTY or name the index explicitly.",
                )
            turn = await _screen(result, factory, parsed)
            # Only a narrowed answer has a reference, and only a finished screen has a card.
            if edits and last.get("reference") and turn.get("card"):
                turn["answer"] += FRESH_NOTE
            return turn
    if recipe and recipe["kind"] in recipes.SPECIALISTS:
        result.update(
            skill=recipe["kind"],
            scope=recipe.get("symbol", "NIFTY")
            if recipe["kind"] in ("derivatives", "company")
            else message.scope,
        )
        if recipe["schedule"] != "manual":
            if not watches.enabled():
                return dict(
                    result, answer="Scheduled workflows are disabled. Nothing saved."
                )
            return dict(
                result,
                workflow_request=recipe["request"],
                answer=f"{recipe['title']}. Review the workflow before saving. Nothing is active yet.",
            )
        if recipe["kind"] in ("exposure", "journal"):
            return dict(
                result,
                answer="Open local Ask Journal or Portfolio events in AI to review private records.",
            )
        sample = await recipes.evaluate(factory, owner, recipe, store.now())
        return dict(
            result,
            scope=recipe.get("symbol", "NIFTY"),
            answer=sample["summary"],
            card=sample["card"],
        )
    intent = (
        pi.Intent(skill="workflow", scope="NIFTY", workflow=message.text)
        if recipe and len(message.text) <= 300
        else await pi.parse(message, prior or None)
    )
    if not intent:
        return dict(
            result,
            answer="Couldn’t interpret that question. Select NIFTY brief, Breadth, News or Events for a direct check.",
        )
    if intent.skill == "explain":
        return await _explain(message, intent.angle, prior, started)
    if intent.skill == "analysis":
        if analysis.needs_last_group(message.text, last):
            return dict(result, skill="analysis", answer=analysis.GROUP_HELP)
        if message.scope != "NIFTY" and not re.search(r"\bnifty ?50\b", message.text, re.I):
            return dict(result, answer="Select NIFTY or name NIFTY 50 explicitly for this screener.")
        return await _screen(result, factory, dict(kind="analysis", **intent.analysis))
    if (
        message.skill is None
        and intent.skill in {"breadth", "nifty", "workflow"}
        and re.search(
            r"\b(?:hours?|hrs?|mins?|minutes?|ema|rsi)\b|\d+\s*[mh]\b",
            message.text,
            re.I,
        )
        and not recipe
    ):
        return dict(
            result,
            answer="I couldn't verify that interval or indicator. Try NIFTY 50 gainers over the last 60 minutes.",
        )
    scope = intent.scope
    if intent.skill in ("nifty", "workflow"):
        request = intent.workflow if intent.skill == "workflow" else "NIFTY 50 brief"
        try:
            recipe = recipes.parse(request)
        except ValueError:
            return dict(result, answer=recipes.HELP)
        if recipe["kind"] in recipes.SPECIALISTS:
            return dict(
                result, answer="Choose a local research tool in AI to run this check."
            )
        result.update(skill="nifty", scope="NIFTY")
        if intent.follow or recipe["schedule"] != "manual":
            if not watches.enabled():
                return dict(
                    result, answer="Scheduled workflows are disabled. Nothing saved."
                )
            result.update(workflow_request=request)
            return dict(
                result,
                answer=recipe["title"]
                + ". Review the workflow before saving. Nothing is active yet.",
            )
        if recipe["kind"] == "screen" and watches.enabled():
            result.update(
                workflow_request=recipe["request"].replace(
                    "rank ", "Every Friday after close rank ", 1
                )
            )
        sample = await recipes.evaluate(factory, owner, recipe, store.now())
        return dict(
            result,
            answer=sample["summary"],
            card=sample.get("card"),
            report=sample.get("report"),
        )
    if intent.skill == "unsupported":
        return dict(
            result,
            answer="I can check the NIFTY 50 brief, index breadth, stock news and India’s economic calendar. I can’t trade or recommend orders.",
        )
    if intent.skill == "news" and scope in watches.INDICES:
        return dict(
            result,
            answer="Which stock? Select a stock on Market or include its NSE symbol in the question.",
        )
    if intent.skill == "breadth" and scope not in watches.INDICES:
        return dict(result, answer="Choose NIFTY or BANKNIFTY for market breadth.")
    result.update(skill=intent.skill, scope=scope)
    previous = next(
        (
            t.get("card")
            for t in reversed(history)
            if t["skill"] == intent.skill and t["scope"] == scope and t.get("card")
        ),
        None,
    )
    try:
        if intent.skill == "breadth":
            data = await movers.get_movers(deps, watches.INDICES[scope][0])
            card = evidence.breadth_card(scope, data.to_envelope())
            if intent.detail == "changes":
                card["summary"] = compare(card, previous)
            if intent.detail in ("advances", "declines"):
                sign = 1 if intent.detail == "advances" else -1
                for stock in data.data["stocks"]:
                    pct = stock.get("change_pct")
                    if pct is not None and pct * sign > 0:
                        card["rows"].append(
                            dict(label=stock["symbol"], value=f"{pct:+.2f}%")
                        )
            card["rows"].append(
                dict(label="Quote freshness", value="Individual prices may be stored")
            )
        elif intent.skill == "events":
            data = await calendar.get_calendar(deps, countries="IN")
            card = evidence.events_card(data.to_envelope(), store.now())
        else:
            card = await stock_news(intent, factory, owner)
            if intent.detail == "changes" and previous:
                links = {row.get("url") for row in previous["rows"]}
                new = [row for row in card["rows"] if row["url"] not in links]
                card["summary"] = (
                    f"{len(new)} links absent from the previous sample. Coverage is limited."
                )
                for row in new:
                    row["label"] = "New · " + row["label"]
    except (ValueError, TimeoutError, movers.MarketSourceUnavailable):
        return dict(result, answer="Source unavailable. I couldn’t verify this check.")
    summary = card.pop("summary")
    if (
        watches.enabled()
        and not data_stale(card)
        and (intent.skill != "news" or card["rows"])
    ):
        result["watch"] = preview(intent)
        if intent.follow:
            summary += " Review the condition under Follow before saving. Nothing is active yet."
    elif intent.follow:
        summary += " This check cannot be followed right now. Nothing was saved."
    return dict(result, answer=summary, card=card)


def data_stale(card):
    return any("stale" in warning.lower() for warning in card["warnings"])


def private_question(value: str) -> bool:
    return bool(re.search(
        r"\b(journal|holdings|my holding|what did i know|what was known|i (?:bought|sold|lost|earned|made)|"
        r"did i (?:make|earn|lose|spend)|positions?|portfolio|trades?|orders?|setups?|account|my strategy|"
        r"p\s*&?\s*l|pnl|losses|my notes|my lessons?)\b",
        value,
        re.I,
    ))

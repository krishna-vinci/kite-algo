"""Build answers from verified public figures and label optional model interpretations."""

from datetime import datetime
from functools import partial
import re
import asyncio
import time

from backend.assistant import (
    agents,
    analysis,
    analysis_parser,
    evidence,
    explanation,
    investigation,
    local_tools,
    market_context,
    newsy,
    orchestrator,
    pi,
    preferences,
    price_history,
    recipes,
    session_questions,
    store,
    watches,
)
from backend.assistant.orchestrator import private_question  # noqa: F401  (kept for existing callers)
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
    with pi.using(message.model):
        turn = await _turn(message, history, deps, factory, owner)
    # Name a model only where one took part.
    if message.model and turn.get("explained_by") not in (None, "local"):
        turn.setdefault("model", message.model)
    return turn


def _base(message):
    return {
        **message.model_dump(mode="json", exclude={"model"}),
        "created_at": store.now().isoformat(),
        "skill": "unsupported",
    }


async def _delegate(message, reply, dialogue, deps, factory, owner, started, setup):
    """A model may name a private specialist. Its panel and scope come from the question alone."""
    turn = await orchestrator.delegate(message, reply, dialogue, deps, factory, owner, started)
    handed = [slug for slug in reply.agents if slug in agents.HANDOFF]
    if not handed:
        return turn
    local = local_tools.reply(message.text, store.now(), agent=handed[0], setup=setup)
    if tool := local.get("local_tool"):
        turn["local_tool"] = tool
        if tool.get("clarify"):
            turn["answer"] += "\n\n" + local["answer"]
    if len(handed) > 1:
        turn["answer"] += f"\n\nAsk {' and '.join(agents.NAMES[slug] for slug in handed[1:])} in a separate message."
    return turn


async def _turn(message, history, deps, factory, owner):
    started = time.monotonic()
    # Before any model or market card: “and yesterday?” after a private panel is private too.
    panel = local_tools.last(history) if not message.skill and history and history[-1].get("scope") == message.scope else None
    if panel and local_tools.follows(message.text, panel):
        setup = await asyncio.to_thread(local_tools.find_setup, factory, owner, message.text)
        result = local_tools.follow_up(message.text, store.now(), panel, setup)
        tool = result.get("local_tool")
        if tool and not setup and not tool.get("clarify") and tool["agent"] == panel["agent"]:
            # The browser may have selected a mode or setup. Only the reference is public.
            result["local_origin"] = history[-1].get("local_origin") or history[-1].get("message_id")
        return dict(_base(message), **result)
    # An explanation adds no new evidence. Keep edits tied to the source card.
    history = [turn for turn in history if not turn.get("explains")]
    # “Why?” after a conversational reply is about that reply, not about a market card.
    chatting = bool(history) and history[-1].get("skill") == "conversation"
    if not message.skill and not chatting and (kind := explanation.wanted(message.text)):
        return await _explain(message, kind, history[-1] if history else {}, started)
    result = await _answer(message, history, deps, factory, owner, started)
    if (result.get("explains") or result.get("local_tool") or result["skill"] == "conversation"
            or result.get("agents") == ["screener", "news"]):
        return result
    if result.get("agents"):
        dialogue = orchestrator.dialogue(history, message.scope)
        if spoken := await orchestrator.speak(message, result, dialogue, started):
            return dict(result, **spoken)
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
    # “What is a screener?” or “show me how alerts work” is a question, not a request for the saved list.
    if re.search(r"\bhow (?!many\b)|\b(?:mean|work|works)\b", text) or (
        re.match(r"(?:what|which|how many)\b", text)
        and not re.search(
            r"\b(?:my|mine|do i|i have|have i|i['’]ve|saved|active|paused|running|enabled|disabled|archived)\b", text
        )
    ):
        return None
    for pattern, destination, label in (
        (r"rankings?", "rankings", "Rankings"),
        (r"screeners?|saved scans?", "screeners", "Screeners"),
        (r"scheduled reports?|schedules?|automations?|workflows?|follows?|delivery settings|notifications?", "updates", "Reports and rules"),
        (r"alerts?", "alerts", "Alerts"),
    ):
        if re.search(rf"\b(?:{pattern})\b", text):
            return dict(open=destination, answer=f"Open {label} to review or change the saved items. Nothing changed.")
    return None


async def _historical(result, message, deps, factory, owner):
    ask = agents.Ask(message.text, message.scope, deps, factory, owner)
    check = await agents.run("market_candles", ask, 22)
    if isinstance(check, agents.Missing):
        return dict(result, answer=check.reason)
    return dict(result, skill="conversation", answer=check.summary, card=check.card, agents=["research"])


# Keep the exact validated screen (including user windows) for the dependent news lookup.
_WITH_NEWS = re.compile(
    r"\s+(?:and|with|plus|also)\s+(?:(?:what|any|their|show|check|related|relevant|recent|the|latest)\s+)*"
    r"(?:news|headlines)(?: came out| for (?:them|those stocks)| in the last 24 hours)?[ ?.\!]*$", re.I,
)


def _news_window(recipe):
    """The screen and its headlines cover different periods. Say so, and never offer one as the cause of the other."""
    if recipe["analysis"] == "movement":
        covers = f"{', '.join(map(str, recipe['windows']))} minutes"
    else:
        covers = f"{recipe['lookback']} sessions"
    return (
        f"The screen covers {covers} up to its own cutoff. Headlines cover the last 24 hours, "
        "so they may fall outside that window and don’t show why a stock moved."
    )


async def _screen_news(result, factory, parsed):
    turn = await _screen(result, factory, parsed)
    card = turn.get("card")
    if not card:
        turn["answer"] += " I need the screen results before I can match headlines."
        return turn
    # The rows have already been filtered. Never broaden a zero-match screen to the index.
    symbols = [r[0] for r in card.get("table", {}).get("rows", []) if r and r[0]]
    if not symbols:
        turn["answer"] += " No stocks were available to check for news."
        return turn
    try:
        async with asyncio.timeout(10):
            news, summary = await agents.screen_news(symbols)
    except Exception:
        summary = "News could not be checked. Retry when Newsy is available."
        card["warnings"].append(summary)
    else:
        card["rows"].extend([dict(label="Newsy · last 24 hours", value=summary), *news["rows"]])
        card["warnings"].extend(news["warnings"])
        card["source"] += " · Newsy"
        if news["rows"]:
            note = _news_window(parsed)
            card["warnings"].append(note)
            summary += " " + note
    turn["answer"] += " " + summary
    # The saved definition describes the screen. News is an extra read for this turn.
    turn["agents"] = ["screener", "news"]
    return turn


async def _answer(message, history, deps, factory, owner, started):
    earlier, recipe = history, None
    if message.skill is None:
        try:
            recipe = recipes.parse(message.text)
        except ValueError:
            pass
    result = _base(message)
    if not recipe and message.skill is None:
        previous = history[-1] if history and history[-1].get("scope") == message.scope else {}
        if alert := local_tools.alert(message.text, previous.get("local_tool")):
            return dict(result, **alert)
        if destination := _destination(message.text):
            if destination.get("open") in (None, "alerts", "updates") and watches.enabled():
                destination["local_tool"] = dict(agent="automation", action="list")
                if destination.get("open"):
                    destination["answer"] = "Your saved checks are listed here. Nothing changed."
            return dict(result, **destination)
        if re.fullmatch(r"what changed[?.! ]*", message.text, re.I):
            # Part of the conversation, so “the last hour” can answer it.
            return dict(
                result,
                skill="conversation",
                answer="Which period should I compare? Try the last hour, or ask about the previous close.",
            )
    setup = None
    if not recipe and re.search(r"\bstrateg(?:y|ies)\b", message.text, re.I):
        setup = await asyncio.to_thread(local_tools.find_setup, factory, owner, message.text)
        named = re.match(r"(?:ask about|explain|open|review) (?:my )?strategy[ :]+", message.text, re.I)
        if setup or named or not orchestrator.general_strategy(message.text):
            panel = local_tools.reply(message.text, store.now(), agent="strategy", setup=setup)
            if setup and setup.id and panel.get("local_tool"):
                panel["strategy_id"] = setup.id
            return dict(result, **panel)
    # Private reviews are explicit local tools and never provider-selected.
    if not recipe and re.search(r"\bmy (?:next |current |saved )?sips?\b", message.text, re.I):
        return dict(result, open="strategies", answer="Check the SIP schedule in Strategies. Assistant schedules only cover research and alerts.")
    if not recipe and orchestrator.private(message.text):
        # “Setup” can name one without the word strategy.
        setup = await asyncio.to_thread(local_tools.find_setup, factory, owner, message.text)
        agent = "strategy" if setup and setup.distinctive else None
        return dict(result, **local_tools.reply(message.text, store.now(), agent=agent, setup=setup))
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
        if not orchestrator.conceptual(message.text):
            if problem := agents.scope_gap(message.text):
                return dict(result, answer=problem)
            if re.search(price_history.DATE, message.text):
                if orchestrator.sensitive(message.text):
                    return dict(result, answer=orchestrator.SENSITIVE)
                if re.search(r"\b(?:breadth|advanced?|gainers?|decliners?|constituents?|stocks|members|contribut\w*)\b", message.text, re.I):
                    return dict(result, answer="Dated breadth and contributions require the historical constituents and session closes. I can check individual NSE prices for those dates.")
                if re.search(r"\b(?:news|headlines?|events?|straddles?|options?|earnings|results|filings?)\b", message.text, re.I):
                    return dict(result, answer="I need a dated snapshot for that request. The price history tool only covers NSE candles. For an archived pair use NIFTY straddle YYYY-MM-DD STRIKE.")
                if not re.search(r"\b(?:open(?:ing)?|close|closed|closing|price[s]?|candles?|returns?|ohlc|ema|rsi|low|high|compare)\b", message.text, re.I):
                    return dict(result, answer="For a specific past date I can check NSE price bars. Name the ticker and the price or indicator you want.")
                return await _historical(result, message, deps, factory, owner)
            if price_history.requested(message.text, message.scope):
                if orchestrator.sensitive(message.text):
                    return dict(result, answer=orchestrator.SENSITIVE)
                return await _historical(result, message, deps, factory, owner)
            if (suffix := _WITH_NEWS.search(message.text)) and (message.scope == "NIFTY" or re.search(r"\bnifty\b", message.text, re.I)):
                try:
                    screen = analysis_parser.parse_question(message.text[:suffix.start()].rstrip(", ?"))
                except ValueError as exc:
                    return dict(result, answer=str(exc))
                if screen:
                    return await _screen_news(result, factory, screen)
        if found := await investigation.answer(message, deps, factory, started):
            return dict(result, **found)
    # A user can change the symbol in the composer without starting a new
    # thread. Never reuse another scope's cohort, window or model topic.
    if history and history[-1].get("scope") != message.scope:
        history = []
    prior = history[-1] if history else {}
    # For local follow-ups only. The model still gets the previous turn.
    last = _last_analysis(history, message.scope)
    gap = None
    if not recipe and message.skill is None and not orchestrator.conceptual(message.text):
        # After a conversational reply, “those” means what was just discussed.
        refined = None if prior.get("skill") == "conversation" else analysis.refine(message.text, last)
        if refined:
            # Keep the scope that was asked, so a refusal elsewhere never looks like a NIFTY turn.
            return dict(result, skill="analysis", **refined)
        try:
            parsed = analysis_parser.parse_question(
                # An edit starts from the screen itself, before any follow-up filters.
                message.text, last.get("reference") or last.get("recipe")
            )
        except ValueError as exc:
            gap, parsed = str(exc), None
            if gap != analysis_parser.UNVERIFIED:
                return dict(result, answer=gap, analysis_gap=True)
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
            agent = "portfolio" if recipe["kind"] == "exposure" else "journal"
            return dict(result, **local_tools.reply(message.text, store.now(), agent=agent))
        sample = await recipes.evaluate(factory, owner, recipe, store.now())
        return dict(
            result,
            scope=recipe.get("symbol", "NIFTY"),
            answer=sample["summary"],
            card=sample["card"],
        )
    routed = None
    # Conversation comes first. Exact checks and chosen tools do not need it.
    if not recipe and message.skill is None and not pi._direct_check(message):
        if orchestrator.sensitive(message.text):
            return dict(result, answer=orchestrator.SENSITIVE)
        # A setup's own name is private, even without the word strategy.
        setup = setup or await asyncio.to_thread(local_tools.find_setup, factory, owner, message.text)
        if setup and setup.distinctive:
            return dict(result, **local_tools.reply(message.text, store.now(), agent="strategy", setup=setup))
        dialogue = orchestrator.dialogue(earlier, message.scope)
        reply = await orchestrator.lead(message, dialogue, started)
        if reply and not reply.agents:
            return dict(result, skill="conversation", answer=reply.answer, model=reply.model)
        if gap:
            # A screen with a condition nobody verified. Ask again rather than drop the condition.
            return dict(result, answer=gap, analysis_gap=True)
        if not reply and (missing := await orchestrator.unavailable(message.model)):
            return dict(result, answer=missing)
        if reply:
            routed = partial(_delegate, message, reply, dialogue, deps, factory, owner, started, setup)
            if reply.reads or len(reply.agents) > 1 or reply.agents[0] not in orchestrator.CLASSIFIED:
                return dict(result, **await routed())
            result.update(agents=list(reply.agents), model=reply.model)
    if recipe and len(message.text) <= 300:
        intent = pi.Intent(skill="workflow", scope="NIFTY", workflow=message.text)
    elif routed:
        # A single specialist may hold a typed request, such as a sector screen or a follow rule.
        try:
            intent = await asyncio.wait_for(pi.parse(message, prior or None), 9)
        except TimeoutError:
            intent = None
    else:
        intent = await pi.parse(message, prior or None)
    if routed and (
        not intent
        or intent.skill not in orchestrator.CLASSIFIED[reply.agents[0]]
        or intent.skill == "news" and intent.scope in watches.INDICES
        or intent.skill == "explain" and prior.get("skill") != "investigation" and not explanation.facts(prior)
        or not intent.follow and orchestrator.other_period(intent.skill, message.text)
    ):
        return dict(result, **await routed())
    if not intent or intent.skill == "unsupported":
        return dict(result, answer=orchestrator.failed(message.model))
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
        if routed:
            return dict(result, **await routed())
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
            if routed:
                return dict(result, **await routed())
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

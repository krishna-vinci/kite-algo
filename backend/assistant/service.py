"""Turn public, validated evidence into answers. Model output never reaches the UI verbatim."""

from datetime import datetime
import re

from backend.assistant import evidence, newsy, pi, preferences, recipes, store, watches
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


async def answer(message, history, deps, factory, owner):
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
    # Private reviews are explicit local tools and never provider-selected.
    if not recipe and re.search(
        r"\b(journal|holdings|my holding|what did i know|what was known|i (?:bought|sold|lost|earned)|positions?|portfolio|trades?|orders?|setups?|account|my strategy|p\s*&?\s*l|pnl|losses|my notes|my lessons?)\b",
        message.text,
        re.I,
    ):
        return dict(
            result,
            answer="Open local Ask Journal or Portfolio events in AI to review private records.",
        )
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
        else await pi.parse(message, history[-1] if history else None)
    )
    if not intent:
        return dict(
            result,
            answer="Couldn’t interpret that question. Select NIFTY brief, Breadth, News or Events for a direct check.",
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

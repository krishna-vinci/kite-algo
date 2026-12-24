"""Public India events and broker notices for display, never watch inputs."""

import asyncio
from datetime import date, datetime, timedelta
import re

from backend.market.market_hours import IST
from backend.market.sources import zerodha

NOTICES = {
    "bulletin": "Zerodha broker bulletins",
    "circulars": "Exchange circulars on Zerodha",
    "disclosures": "Zerodha past broker incidents",
}
NOTICES_SHOWN = 10
# The whole question must fit. Anything else keeps its existing route.
_NOTICE = re.compile(
    r"(?:please )?(?:(?:show|list|get|see)(?: me)? |(?:are there )?any |what are )?"
    r"(?:the )?(?:latest |recent )?(?P<first>today['’]?s )?"
    r"(?:(?P<bulletin>(?:zerodha|broker) (?:broker )?(?:bulletins?|notices?))"
    r"|(?P<circulars>(?:zerodha )?exchange circulars?|zerodha circulars?)"
    r"|(?P<disclosures>zerodha (?:disclosures?|(?:broker )?incidents?(?: (?:archive|history))?)"
    r"|broker incident archive))"
    r"(?P<middle>(?: for)? today)?"
    r"(?: (?:about|on|for|mentioning) (?P<term>[\w&./-]{1,40}(?: [\w&./-]{1,40}){0,3}?))?"
    r"(?P<last> today)?",
    re.I,
)
# Dates, schedules, conditions and private words are never title words.
_NOT_TITLE = re.compile(
    r"\b(?:today|yesterday|tomorrow|tonight|now|(?:hour|day|week|month|year)s?|daily|weekly|monthly"
    r"|every|each|morning|evening|this|last|past|next|since|before|after|until|from|to"
    r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day|mon|tue|wed|thu|fri|sat"
    r"|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
    r"|when\w*|if|and|or|not|me|my|alert\w*|notif\w*|remind\w*|monitor|track|watch|follow"
    r"|(?:19|20)\d\d|\d+(?:st|nd|rd|th))\b|\d[/.-]\d|^sun$",
    re.I,
)


def notice_request(text):
    """(feed, title words or None, today only) for an explicit notice question, else None."""
    text = " ".join(text.split()).rstrip("?.! ")
    match = _NOTICE.fullmatch(text) if len(text) <= 160 else None
    if not match or _NOT_TITLE.search(match["term"] or ""):
        return None
    feed = next(name for name in NOTICES if match[name])
    return feed, match["term"], any(match[key] for key in ("first", "middle", "last"))


async def _read(deps, feed):
    try:
        async with asyncio.timeout(5):
            return await zerodha.get_feed(deps, feed)
    except Exception:
        # The two feeds and the rest of the briefing degrade independently.
        return None


async def notices(deps, now, feed, term, today_only):
    """Filter one cached public feed by title, locally. None when it cannot be read."""
    result = await _read(deps, feed)
    today = now.astimezone(IST).date()
    sample = {}
    for item in result.data if result else ():
        day, title = date.fromisoformat(item["day"]), " ".join(item["title"].split())
        if title and day <= today:
            sample.setdefault((day, title.casefold()), (day, title, item["url"]))
    if not sample:
        return None
    items = sorted(sample.values(), key=lambda item: item[0], reverse=True)
    stamp = datetime.fromisoformat(result.as_of).astimezone(IST)
    # A copy taken before midnight, fresh or stale, says nothing about today.
    too_early = today_only and stamp.date() < today
    word = re.compile(rf"(?<![\w&]){re.escape(term)}(?![\w&])", re.I) if term else None
    found = [
        item
        for item in items
        if not too_early
        and (not word or word.search(item[1]))
        and (not today_only or item[0] == today)
    ]
    filters = "; ".join(filter(None, [
        f"title mentions “{term}”" if term else "",
        f"published today, {today:%d %b} IST" if today_only else "",
    ]))
    summary = (
        f"{NOTICES[feed]}: {len(found)} of {len(items)} titles in the "
        f"{'stale ' if result.stale else ''}copy retrieved {stamp:%d %b %H:%M} IST"
    )
    summary += f" ({filters})." if filters else "."
    if len(found) > NOTICES_SHOWN:
        summary += f" Showing the newest {NOTICES_SHOWN}."
    if not found:
        summary += " This is not an all-clear. Only these titles were checked."
    if too_early:
        summary = (
            f"{NOTICES[feed]}: today’s notices, {today:%d %b} IST, were not checked. "
            f"The available copy was retrieved {stamp:%d %b %H:%M} IST, before today."
        )
    warnings = [
        f"Titles only, published {items[-1][0]:%d %b %Y} to {items[0][0]:%d %b %Y} IST. "
        "Older or unlisted items are not covered, and effective dates may differ."
    ]
    if feed == "disclosures":
        warnings.append(
            "Past incidents at Zerodha as a broker. Not live service status or company disclosures."
        )
    if result.stale:
        warnings.append(f"Stale copy. Last retrieved {stamp:%d %b %H:%M} IST.")
    # The cache's own note only repeats that the copy is stale. Anything else is a separate problem.
    if any("serving last good value from" not in warning for warning in result.warnings):
        warnings.append("The source reported a problem, so this sample may be incomplete.")
    return dict(
        title=NOTICES[feed],
        source="Zerodha",
        as_of=stamp.isoformat(),
        rows=[
            dict(label=f"Published {day:%d %b %Y}", value=title, url=url)
            for day, title, url in found[:NOTICES_SHOWN]
        ],
        warnings=warnings,
        summary=summary,
    )


async def snapshot(deps, now):
    today = now.astimezone(IST).date()
    events, notices = await asyncio.gather(_read(deps, "india"), _read(deps, "bulletin"))
    rows, warnings, timestamps = [], [], []
    for result, kind, name in (
        (events, "event", "India calendar"),
        (notices, "bulletin", "Broker bulletins"),
    ):
        if result is None:
            warnings.append(f"{name} unavailable.")
            continue
        stamp = datetime.fromisoformat(result.as_of).astimezone(IST)
        timestamps.append(stamp)
        if result.stale:
            warnings.append(f"{name} stale. Last retrieved {stamp:%d %b %H:%M} IST.")
        seen = set()
        for item in result.data:
            day = date.fromisoformat(item["day"])
            title = " ".join(item["title"].split())
            key = (day, title.casefold())
            if not title or key in seen:
                continue
            if kind == "event":
                if not today <= day <= today + timedelta(days=1):
                    continue
                label = f"{item['importance']} · {day:%d %b} · Time unconfirmed"
            else:
                if not today - timedelta(days=6) <= day <= today:
                    continue
                label = f"Published {day:%d %b}"
            seen.add(key)
            rows.append(dict(kind=kind, day=day.isoformat(), label=label, value=title, url=item["url"]))
    rows.sort(key=lambda row: (
        row["kind"] != "event",
        row["day"] if row["kind"] == "event" else "",
        row["label"].startswith("Medium"),
    ))
    return dict(
        title="India events and broker notices",
        source="Zerodha",
        as_of=min(timestamps).isoformat() if timestamps else None,
        rows=rows,
        warnings=warnings,
    )


def brief_rows(card, day, agenda):
    """Keep the precise calendar when both sources name the same release."""
    covered = {
        " ".join(row["label"].casefold().split())
        for row in (agenda or {}).get("rows", [])
        if row["value"].startswith(day)
    }
    covered.update((agenda or {}).get("timed_names", ()))
    events, bulletins = [], []
    for row in card["rows"]:
        if row["kind"] == "event":
            if row["day"] != day or row["value"].casefold() in covered:
                continue
            events.append(row)
        else:
            bulletins.append(row)
    for row in events[:3] + bulletins[:3]:
        yield dict(label="Zerodha · " + row["label"], value=row["value"], url=row["url"])

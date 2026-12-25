"""Read-only NIFTY 50 investigations that combine up to three existing public checks.

The provider picks tools from detected topics, then comments on facts built here. It never sees
the question. Its prose is checked, labelled and kept apart from the figures.
"""

import asyncio
from copy import deepcopy
from datetime import datetime
import re
import time

from backend.assistant import analysis, analysis_parser, evidence, explanation, pi, store, watches
from backend.market import movers

TITLES = {
    "breadth": "Previous-close breadth",
    "movement": "Last 60 minutes",
    "technicals": "Daily technicals",
}
TOOLS = tuple(TITLES)
DEFAULT = ["breadth", "movement"]
# Fact types from explanation.facts in order of preference, with a row label unique to each check.
FACTS = {
    "breadth": {"breadth": "Participation", "balance": "Balance"},
    "movement": {
        "breadth": "60m participation", "prior_contrast": "60m index", "index": "60m index",
        "points": "60m points", "point_adds": "60m added", "point_drags": "60m removed",
        "risers": "60m risers", "fallers": "60m fallers", "day_contrast": "60m vs day",
    },
    "technicals": {
        "ema_alignment": "Daily EMAs", "rsi": "Daily RSI", "ema_position": "Close vs EMAs",
        "point_adds": "30-session added", "point_drags": "30-session removed", "rsi_range": "RSI range",
    },
}
# Left out when the fuller fact is present.
FULLER = {"index": "prior_contrast", "risers": "point_adds", "fallers": "point_drags"}
LEADS = ("Participation", "60m participation", "60m index", "Daily EMAs", "Daily RSI")
MOVED = ("60m added", "60m removed", "60m risers", "60m fallers")
FOLLOW = {
    "drivers": MOVED,
    "offsets": MOVED,
    "breadth": ("Participation", "Balance", "60m participation", "Daily EMAs"),
    "contrast": ("Participation", "60m participation", "60m index", "60m vs day"),
}
# Seconds. The two "by" limits count from the start of the 45-second turn.
PLAN_SECONDS, SYNTH_SECONDS, TOOLS_BY, DONE_BY = 6, 12, 28, 41

HELP = (
    "I can investigate NIFTY 50 breadth versus the previous close, movement and estimated contributions "
    "over the last 60 minutes, and daily EMA 8/16/50 with RSI 14. Leave out other stocks, sectors, periods and conditions."
)
ASK = r"\binvestigate\b|\bdeep ?dive\b"
# Requests that belong to the existing routes.
OTHER = (
    r"\b(?:buy|sell|should i|recommend\w*|advice|predict\w*|forecast\w*|tomorrow|will|"
    r"every|each|morning|weekly|alert\w*|notif\w*|remind\w*|monitor\w*|schedul\w*|whenever|"
    r"(?:tell me|let me know) (?:when|if)|news|headlines?|results?|earnings|events?|calendar|circulars?|"
    r"bulletins?|options?|straddles?|expiry|derivatives?|futures?|f&o|open interest)\b"
)
WINDOW = r"(?:(?:last|past) )?(?:60 (?:mins?|minutes?|m)|1 (?:hours?|hrs?|h))\b"
DURING = r"(?:in|over|for|during) (?:the )?"
EMAS = r"(?:8|16|50)\b(?:(?:,? and | ?[,/&] ?| )(?:8|16|50)\b)*"
TOPICS = {
    # Movement first, so an intraday trend is not read as the daily one.
    "movement": (
        rf"\b(?:(?:trends? {DURING})?{WINDOW}(?: trends?\b)?|(?:intraday(?: trends?)?|movers?|movements?|drove|"
        r"driv(?:e|es|en|ing|ers?)|contribut\w*|leaders?|leadership|leading|laggards?|lagging|"
        r"drag(?:s|ged|ging)?|gainers?|losers?)\b)"
    ),
    "breadth": r"\b(?:breadth|participat\w*|broad(?:ly)?(?: based)?|narrow(?:ly)?|advancers?|decliners?)\b",
    "technicals": (
        rf"\b(?:daily )?(?:{EMAS}(?: (?:day|period))? emas?|emas?(?: {EMAS})?|"
        r"14(?: (?:day|period))? rsi|rsi(?: 14)?|technicals?|trends?)\b"
    ),
}
# Every other word must be one of these, so no condition is dropped silently.
WORDS = set("""
    investigate deep dive deepdive nifty niftyfifty index market markets stock stocks share shares
    members constituents names point points price prices session trading
    a about action against all also an and any are as at be been behind being but by can compare compared
    could day daily did do does doing during feel feeling feels for from give going happened happening has
    have help here how i if in into is isnt it its just like look looking looks me more most much of
    ok okay on or over overall please previous close really relative right seem seems show so still tell than
    that the there these they this though to today todays top biggest today us versus vs was we were what
    whats where whether which while why with yet you
    green red up down higher lower rise rises rising rose fall falls falling fell flat mixed choppy sluggish
    soft heavy quiet healthy weak weaker weakness strong stronger strength positive negative
    move moves moved moving drop dropped dropping rally rallying gain gained gains gaining lost losing now
""".split())

BANNED = re.compile(
    # Numbers and addresses.
    r"\.\w|\b(?:one(?!-sided)|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|"
    r"forty|fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?|dozens?|half|third|thirds|quarters?|"
    r"doubl\w*|tripl\w*|twice|percent\w*|https?|www|"
    # Advice.
    r"buy\w*|sell\w*|should|must|recommend\w*|advi[sc]\w*|consider\w*|hold|exit\w*|trades?|traders?|"
    r"positions?|targets?|stop\w*|invest\w*|avoid\w*|"
    # Forecasts.
    r"will|would|may|might|could|likely|unlikely|expect\w*|forecast\w*|predict\w*|tomorrow|soon|upcoming|"
    r"outlook|continu\w*|poised|set to|next|potential\w*|signal\w*|"
    # Causes.
    r"because|caus\w*|due|drove|driv\w*|owing|thanks|therefore|hence|thus|explain\w*|result\w*|"
    r"led to|leading to|trigger\w*|spark\w*|reflect\w*)\b",
    re.I,
)
# A capital elsewhere must be a name from the cited facts. These may open a sentence.
STARTERS = set("""
    a across advancers advances advancing against alignment although among an at both breadth broad broader but by
    closing compared concentrated contributions contributors daily decliners declines declining despite
    downward estimated even fallers falling few fewer for gainers gains however in index intraday it its large
    larger last latest leadership listed longer longer-term losers losses many market meanwhile mixed momentum
    more most movement moves narrow negative no not on only over overall participation point points positive
    previous price prices recent risers rising separately several short shorter some stocks still strength strong
    technical technicals the there these they this though together trend trends upward versus weak weakness
    while with within yet
""".split())


def wanted(question, scope):
    """The checks named in an investigation, [] when open-ended or None for another route.

    Raises ValueError when it asks for something these checks do not cover.
    """
    text = analysis_parser._normalize(question)
    text = re.sub(r"\b(?:under|below|beneath) the (?:surface|hood)\b", " ", text)
    if not re.search(ASK, text) or re.search(OTHER, text):
        return None
    named = re.search(r"\bnifty(?:fifty)?\b", text)
    if scope != "NIFTY" and not named:
        return None
    rest, topics = text, []
    for tool, pattern in TOPICS.items():
        rest, count = re.subn(pattern, " ", rest)
        if count:
            topics.append(tool)
    if "technicals" in topics:
        rest = re.sub(r"\b(?:(?:last|past) )?30 (?:sessions?|days?)\b", " ", rest)
    unknown = set(re.findall(r"[^\W_]+", rest)) - WORDS
    if not named and (unknown or not topics and not re.search(r"\b(?:market|index)\b", text)):
        return None
    if scope != "NIFTY" and "niftyfifty" not in text:
        raise ValueError("Select NIFTY or name NIFTY 50 explicitly for an investigation.")
    for pattern, reason in analysis_parser.UNSUPPORTED:
        if re.search(pattern, text):
            raise ValueError(f"{reason}. {HELP}")
    if re.search(rf"\bintraday (?:technicals?|emas?|rsi)\b|\b(?:technicals?|emas?|rsi) {DURING}{WINDOW}", text):
        raise ValueError(f"EMA and RSI use completed daily closes only. {HELP}")
    if unknown:
        raise ValueError(f"I can’t cover every part of that investigation. {HELP}")
    if (
        "movement" in topics
        and re.search(r"\b(?:todays?|daily|day)\b", rest)
        and not re.search(rf"\bintraday\b|\b{WINDOW}", text)
    ):
        raise ValueError("Drivers cover the last 60 completed minutes, not the whole day. Ask about the last hour instead.")
    return [tool for tool in TOOLS if tool in topics]


async def _request(seconds, kind, **values):
    try:
        data = await asyncio.wait_for(pi.request(kind, **values), seconds)
    except Exception:  # An optional extra must never lose the figures.
        return {}
    return data if isinstance(data, dict) else {}


async def _plan(topics):
    """Keep every named check. The provider may only add to them."""
    if len(topics) == len(TOOLS):
        return topics
    data = await _request(PLAN_SECONDS, "plan_research", topics=topics)
    tools = data.get("tools")
    if (
        set(data) != {"tools"}
        or not isinstance(tools, list)
        or not all(isinstance(t, str) and t in TOOLS for t in tools)
        or len(set(tools)) != len(tools)
    ):
        tools = []
    chosen = [t for t in TOOLS if t in topics or t in tools]
    return chosen if topics or len(chosen) > 1 else DEFAULT


async def _check(tool, limit, deps, factory, started):
    """One check as a card with its facts and time, or the reason it is unavailable."""
    reason = None
    try:
        async with asyncio.timeout(TOOLS_BY - (time.monotonic() - started)):
            if tool == "breadth":
                data = await movers.get_movers(deps, watches.INDICES["NIFTY"][0])
                card = evidence.breadth_card("NIFTY", data.to_envelope())
            else:
                recipe = analysis.validate(dict(kind="analysis", analysis=tool))
                sample = await analysis.evaluate(factory, recipe, store.now(), interactive=True)
                card, reason = sample.get("card"), sample.get("summary")
    except TimeoutError:
        return dict(reason="It did not finish in time.")
    except Exception:  # One failed source must not lose the others.
        return dict(reason="The source could not be read.")
    if not card:
        return dict(reason=reason or "No verified result.")
    found = explanation.facts(dict(skill="breadth" if tool == "breadth" else "analysis", card=card))
    kinds = {kind for kind, _ in found}
    chosen = [
        fact for name in FACTS[tool] for fact in found
        if fact[0] == name and FULLER.get(name) not in kinds
    ][:limit]
    cutoff = analysis._cutoff(card)
    if not chosen or not cutoff:
        return dict(reason="It has no usable figures or time.")
    return dict(card=card, facts=chosen, cutoff=cutoff, stale=explanation._stale(card))


def _plain(text, cited):
    """Whether model prose is short and free of numbers, uncited names, advice, forecasts and causes."""
    body = re.sub(r"\bnifty 50\b", "NIFTY", text, flags=re.I)
    if not 10 <= len(text) <= 160 or not re.fullmatch(r"[A-Za-z&.,'’ -]+", body) or BANNED.search(body):
        return False
    known = {"NIFTY", "Nifty", "EMA", "EMAs", "RSI", *re.findall(r"\b[A-Z][A-Z&-]+", cited)}
    for sentence in re.split(r"(?<=\.) +", body):
        for place, word in enumerate(re.findall(r"[A-Za-z&][A-Za-z&'’-]*", sentence)):
            word = re.sub(r"['’]s?$", "", word)
            if word == word.lower() or word in known:
                continue
            if place or word[1:] != word[1:].lower() or word.split("-")[0].lower() not in STARTERS:
                return False
    return True


async def _interpret(sent, started):
    """Checked (text, cited rows) pairs. One bad line rejects the reply, as lines may qualify each other."""
    budget = min(SYNTH_SECONDS, DONE_BY - (time.monotonic() - started))
    if len(sent) < 2 or budget < 1:
        return []
    ids = {f"f{n}": fact for n, fact in enumerate(sent, 1)}
    data = await _request(
        budget, "synthesise",
        facts=[dict(id=i, type=kind, text=text, tool=tool) for i, (tool, kind, text) in ids.items()],
    )
    lines = data.get("lines")
    if set(data) != {"lines"} or not isinstance(lines, list) or not 1 <= len(lines) <= 3:
        return []
    checked = []
    for line in lines:
        if not isinstance(line, dict) or set(line) != {"text", "refs"}:
            return []
        text, refs = line["text"], line["refs"]
        if (
            not isinstance(text, str)
            or not isinstance(refs, list)
            or not 2 <= len(refs) <= 3
            or not all(isinstance(r, str) and r in ids for r in refs)
            or len(set(refs)) != len(refs)
            or not _plain(text.strip(), " ".join(ids[r][2] for r in refs))
        ):
            return []
        labels = dict.fromkeys(FACTS[ids[r][0]][ids[r][1]] for r in refs)
        checked.append((text.strip().rstrip("."), ", ".join(labels)))
    return checked


def _say(rows, labels):
    """The chosen figures from the card, each check introduced once with its time."""
    parts, title = [], None
    for row in rows:
        label, value = row.get("label"), str(row.get("value"))
        if label in TITLES.values():
            missing = value.startswith("Unavailable")
            title = None if missing else f"{label} ({value})."
            if missing:
                parts.append(f"{label} unavailable.")
        elif label in labels:
            if title:
                parts.append(f"{title} {value}")
            elif parts:
                parts[-1] += f" {value}"
            else:
                parts.append(value)
            title = None
    return "\n\n".join(parts)


def _stock_table(tool, card):
    """Keep only public comparison columns for the local chart and Markdown export."""
    table = card.get("table") or {}
    columns = table.get("columns") or []
    fields = {
        "movement": ("Stock", "60m %", "Day %", "Est. points"),
        "technicals": ("Symbol", "Close", "EMA 8", "EMA 16", "EMA 50", "RSI 14", "Points (30)"),
    }.get(tool)
    if not fields or fields[0] not in columns:
        return None
    names = [field for field in fields if field in columns]
    indexes = [columns.index(name) for name in names]
    rows = [[row[i] for i in indexes] for row in table.get("rows", []) if len(row) == len(columns)]
    return dict(columns=names, rows=rows) if rows and len(names) > 1 else None


async def answer(message, deps, factory, started):
    """Turn fields for an investigation, or None when the question is for another route."""
    try:
        topics = wanted(message.text, message.scope)
    except ValueError as exc:
        return dict(answer=str(exc))
    if topics is None:
        return None
    tools = await _plan(topics)
    # At most two breadth facts, so all checks together stay within twelve.
    limit = 5 if len(tools) == len(TOOLS) else 6
    checks = await asyncio.gather(*(_check(tool, limit, deps, factory, started) for tool in tools))

    rows, warnings, sent, cards = [], [], [], []
    table, table_time = None, None
    for tool, check in zip(tools, checks):
        title = TITLES[tool]
        if "card" not in check:
            rows.append(dict(label=title, value=f"Unavailable. {check['reason']}"))
            continue
        cards.append(check["card"])
        if table is None:
            table = _stock_table(tool, check["card"])
            if table:
                table_time = check["card"]["as_of"]
        stale = ", stale or stored prices" if check["stale"] else ""
        rows.append(dict(label=title, value=check["cutoff"] + stale))
        rows += [dict(label=FACTS[tool][kind], value=text) for kind, text in check["facts"]]
        warnings += [f"{title} · {warning}" for warning in check["card"]["warnings"]]
        if tool == "breadth":
            warnings.append(f"{title} · Individual prices may be stored.")
        if not stale:
            sent += [(tool, kind, text) for kind, text in check["facts"]]
    turn = dict(skill="investigation", scope="NIFTY")
    if not cards:
        reasons = " ".join(f"{row['label']}. {row['value']}" for row in rows)
        return dict(turn, answer=f"No check could be verified. {reasons}")

    lines = await _interpret(sent, started)
    label = f"{pi.brand()} interpretation"
    if not lines:
        warnings.append(f"No {label} is available. The figures do not depend on it.")
    times = [datetime.fromisoformat(card["as_of"]) for card in cards]
    if len(set(times)) > 1:
        warnings.append("Each check shows its own time. The stock table has its own cutoff." if table
                        else "Each check shows its own time. The card uses the earliest cutoff.")
    summary = _say(rows, LEADS)
    if lines:
        if pi.MODEL.get():
            turn["model"] = pi.MODEL.get()
        text, labels = lines[0]
        summary = f"{label}\n{text}. Based on {labels}.\n\n{summary}"
    result_card = dict(
        title="NIFTY 50 investigation",
        source=" · ".join(dict.fromkeys(card["source"] for card in cards)),
        as_of=table_time or min(times).isoformat(),
        warnings=warnings,
        rows=rows,
    )
    if table:
        result_card["table"] = table
    return dict(turn, answer=summary, card=result_card)


def follow_up(message, kind, prior):
    """Answer from the figures already on the investigation card. Reads nothing and calls no provider."""
    card = prior["card"]
    labels = FOLLOW.get(kind, LEADS)
    if any(row.get("label") in labels for row in card["rows"]):
        text = _say(card["rows"], labels)
        if kind == "drivers":
            text += " This shows what moved, not why."
    else:
        text = "This investigation has no figures for that."
    return dict(
        message.model_dump(mode="json", exclude={"model"}),
        created_at=store.now().isoformat(),
        skill="investigation",
        answer=text,
        card=deepcopy(card),
        explained_by="local",
        explains=True,
    )

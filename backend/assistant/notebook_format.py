"""Notebook template format, a local parser for it and samples of its public market sections."""

import asyncio
import logging
import re
import uuid
from datetime import date

from backend.assistant import briefs, evidence, notebook_changes as changes, recipes
from backend.market import calendar
from backend.market.deps import get_market_deps

log = logging.getLogger(__name__)

MARKET = {
    "breadth": "Breadth",
    "leaders": "Leaders",
    "events": "India events",
    "low40": "Near 40-session low",
}
# Each period review and the only schedule that fits it.
PERIODS = {"day": "close", "week": "weekly", "month": "monthly", "year": "yearly"}
SCHEDULES = ("manual", "morning", "close", "weekly", "monthly", "yearly")
FIELDS = {"kind", "title", "sections", "schedule"}
MAX_INSTRUCTION = 800
LEADER_WINDOW = changes.WINDOW
SHOWN = changes.SHOWN
CHANGES_NEED = "Changes only needs breadth, leaders or the 40-session low."

HELP = (
    "Name NIFTY 50 breadth, leaders, India events or stocks near the 40-session low, "
    "or ask for a day, week, month or year review."
)


def validate(recipe):
    if (
        not isinstance(recipe, dict)
        or set(recipe) - {"changes_only"} != FIELDS
        or recipe["kind"] != "notebook"
    ):
        raise ValueError("Check the notebook title, sections and schedule.")
    title, sections, schedule = recipe["title"], recipe["sections"], recipe["schedule"]
    title = " ".join(title.split()) if isinstance(title, str) else ""
    if not 1 <= len(title) <= 100 or not title.isprintable():
        raise ValueError("Use a title of 1 to 100 characters.")
    if not isinstance(schedule, str) or schedule not in SCHEDULES:
        raise ValueError("Choose manual, morning, close, weekly, monthly or yearly.")
    if (
        not isinstance(sections, list)
        or not sections
        or not all(
            isinstance(s, str) and (s in MARKET or s in PERIODS) for s in sections
        )
        or len(set(sections)) != len(sections)
    ):
        raise ValueError("Choose one to four different sections.")
    periods = [s for s in sections if s in PERIODS]
    if periods:
        if len(sections) != 1:
            raise ValueError("A period review needs its own template.")
        if schedule not in ("manual", PERIODS[periods[0]]):
            raise ValueError(
                f"A {periods[0]} review runs manually or on the {PERIODS[periods[0]]} schedule."
            )
    only = recipe.get("changes_only", False)
    if type(only) is not bool:
        raise ValueError("Turn changes only on or off.")
    if only and not set(sections) & set(changes.SECTIONS):
        raise ValueError(CHANGES_NEED)
    result = dict(
        kind="notebook", title=title, sections=list(sections), schedule=schedule
    )
    # Absent when off, so saved recipes keep their shape.
    return dict(result, changes_only=True) if only else result


# Local fallback when model interpretation is unavailable.

SECTIONS = {
    "breadth": r"breadth|participation|advance[ /-]*decline\w*|a/d(?: ratio)?|advanc(?:e|es|ers|ing)|declin(?:e|es|ers|ing)",
    "leaders": (
        r"leaders?|leadership|leading|laggards?|lagging|contribut\w*|drivers?|driving|drags?|dragging|"
        r"movers?|gainers?|losers?"
    ),
    "events": (
        r"(?:economic |macro |market )*(?:events?|calendar)|(?:economic|macro)(?: data)?(?: releases?)?|"
        r"rbi|cpi|gdp|inflation"
    ),
    "low40": (
        r"40[ -]?(?:trading )?(?:day|session)s?[ -]lows?|40d lows?|lows? ?40|lows|"
        r"(?:near|nearest|close to|closest to|recent) (?:the |their )?low"
    ),
}
_ANY = "|".join(SECTIONS.values())
EXCLUDED = (
    r"(?:without|exclud(?:e|ing)|except(?: for)?|omit(?:ting)?|skip(?:ping)?|leav(?:e|ing) out|minus|no|not|"
    r"(?:don't|do not) (?:include|show|want|need|add))"
    rf"(?: (?:the|any|india|indian|market|nifty(?: 50)?))* (?:{_ANY})(?: (?:and|or) (?:{_ANY}))*"
)
# Requests with no matching section. Order matters, as each match is removed from the text.
UNAVAILABLE = (
    (
        r"(?:(?!40\b)\d+|all)[ -]?(?:trading )?(?:day|session|week|month|year|time)s?[ -](?:highs?|lows?)|"
        r"40[ -]?(?:day|session)s?[ -]highs?|highs",
        "Only distance from the 40-session low is available, not highs or other periods.",
    ),
    (
        r"(?:quarterly |company )?(?:earnings|results?|dividends?|ipos?|fundamentals?)(?: (?:calendar|events?|dates?))?",
        "Company results and corporate events are not available in notebooks.",
    ),
    (
        # A bare "us" is usually a pronoun, so it needs a market word after it.
        r"us(?: (?:economic|macro|markets?|events?|calendar|data|cues))+|"
        r"(?:u\.s\.|american|global|world|foreign|china|chinese|europe\w*|fed|fomc)"
        r"(?: (?:economic|macro|markets?|events?|calendar|data|cues))*|"
        r"dow(?: jones)?|nasdaq|s&p(?: 500)?|gift nifty|sgx nifty|crude(?: oil)?|oil|gold|silver|usd|dollar|rupee|"
        r"currenc(?:y|ies)|forex|crypto\w*|bitcoin|bonds?|yields?",
        "Global markets, commodities, currencies and events outside India are not available.",
    ),
    (r"news\w*|headlines?|announcements?", "News is not available in notebooks."),
    (
        r"twitter|tweets?|reddit|youtube|bloomberg|reuters|moneycontrol|tradingview|screener(?:\.in)?|"
        r"https?://\S+|www\.\S+|websites?",
        "Outside sources cannot be added.",
    ),
    (
        r"fiis?|diis?|fpis?|(?:institutional |fund )?flows?",
        "FII and DII flows are not available.",
    ),
    (
        r"options?(?: chains?)?|open interest|oi|pcr|max pain|straddles?|strangles?|implied volatility|iv|"
        r"(?:india )?vix|futures?|derivatives?|f&o|expiry",
        "Options, futures and volatility data are not available in notebooks.",
    ),
    (
        r"\d* ?(?:rsi|emas?|sma|macd|vwap|moving averages?)(?: ?\d+)?|volumes?|technicals?|indicators?|"
        r"supports?|resistances?|charts?",
        "Indicators, volumes and custom charts are not available in notebooks.",
    ),
    (
        r"nifty ?(?:next ?50|bank|100|200|500|mid ?cap\w*|small ?cap\w*)|bank ?nifty|fin ?nifty|sensex|"
        r"mid ?caps?|small ?caps?|sector(?:s|al|wise)?(?: rotation)?",
        "Market sections cover the whole NIFTY 50 only, not other indices or sectors.",
    ),
    (
        r"buy|sell|recommend\w*|advice|predict\w*|forecast\w*|outlook|targets?|trade ideas?",
        "Recommendations and forecasts are not provided.",
    ),
    (
        r"holdings?|portfolio|positions?|orders|margins?|account",
        "Holdings, positions, orders and account data are not notebook sections.",
    ),
)
DELIVERY = r"e-?mail(?:ed)?|telegram|whatsapp|sms|slack|discord|texts?|push|notif\w*|alerts?|remind\w*"
CONDITION = (
    r"if|unless|whenever|only when|(?:more|less|fewer|greater|higher|lower) than(?: \d+%?)?|"
    r"(?:above|below|over|under|at least|at most) \d+%?(?![ -]?(?:trading )?(?:day|session))|threshold"
)
CHANGES = (
    r"material(?:ly)?|significant(?:ly)?|chang(?:e|es|ed|ing)|differen(?:t|ces?)|compar\w*|versus|vs|since|"
    r"yesterday(?:'s)?|(?:previous|prior) (?:day|session|close|run)|last (?:run|note|session)"
)
SINCE = (
    r"(?:since|from|vs|versus) (?:yesterday(?:'s(?: close)?)?|"
    r"(?:the )?(?:previous|prior|last) (?:trading |market )?(?:day|session|close))"
)
_CHANGED = r"(?:(?:material|significant) )?(?:changes|what(?:'s| has)? changed)"
CHANGES_ONLY = (
    rf"(?:only|just) (?:(?:show|include|report) )?(?:me )?(?:the )?{_CHANGED}|"
    rf"{_CHANGED}(?: {SINCE})? only(?! (?:when|if)\b)"
)
NEGATED_CHANGES = rf"(?:not|don't|do not|no|never|without)(?: (?:show|include|want|report|me)){{0,2}} (?:{CHANGES_ONLY})"
CLOCK = (
    r"(?:(?:at|by|around) )?(?:\d{1,2}(?:[:.]\d{2})? ?(?:am|pm|ist|hrs)|\d{1,2}:\d{2}|noon|midnight|"
    r"(?:the |every |each )?afternoons?)(?: ist)?"
)
ODD_TIMING = (
    r"hourly|(?:every|each) (?:\d+ |few |other |half )?(?:min|mins|minutes?|hours?)|"
    r"every (?:\d+|other|second|two|three|few) (?:days?|weeks?|months?|sessions?)|"
    r"quarterly|(?:every|each) quarter|fortnightly|bi-?weekly|(?:twice|\d+ times) (?:a|per) (?:day|week|month)|"
    r"tomorrow|once"
)
WEEKDAY = r"(?:(?:every|each|on) )?(?:mon|tues|wednes|thurs|satur|sun)days?"
LIVE = r"live|real[ -]?time|intraday|(?:right )?now|current(?:ly)?|latest"
CADENCES = {
    "morning": (
        r"(?:(?:every|each|in the) )?(?:(?:trading |market |week)?day )?mornings?|"
        r"(?:before|at) (?:the )?(?:markets? )?open(?:s|ing)?|pre[ -]?(?:market|open)"
    ),
    "weekly": (
        r"weekly|(?:every|each|once a|per) week|(?:(?:every|each|on) )?fridays?|"
        r"(?:at )?(?:the )?end of (?:the |each |every )?week|(?:(?:every|each|on) )?(?:the )?week[ -]?ends?"
    ),
    "monthly": (
        r"monthly|(?:every|each|once a|per) month|(?:at )?(?:the )?end of (?:the |each |every )?month|month[ -]?end"
    ),
    "yearly": (
        r"yearly|annual(?:ly)?|(?:every|each|once a|per) year|"
        r"(?:at )?(?:the )?end of (?:the |each |every )?year|year[ -]?end"
    ),
    "close": (
        r"(?:(?:every|each) (?:trading )?(?:day )?)?(?:after|at|on) (?:the )?(?:daily )?(?:markets? )?clos(?:e|es|ing)|"
        r"(?:every|each|daily) close|post[ -]?(?:market|close)|"
        r"(?:at )?(?:the )?end of (?:the |each |every )?(?:trading |market )?day|eod|"
        r"(?:(?:every|each|in the) )?(?:evenings?|nights?)|nightly|tonight"
    ),
    "daily": r"daily|(?:every|each) (?:trading |market |week)?day|weekdays|everyday",
}
RECORDS = r"journal\w*|diary|trades|lessons?|mistakes?|p ?& ?l|pnl"
REVIEW = (
    r"reviews?|recap|reflect\w*|retrospectives?|look back|"
    r"my (?:trading )?(?:day|week|month|year)"
)
OVERVIEW = r"overview|summary|brief|recap|wrap|report|snapshot|update|notebook|template"
EVERYTHING = r"everything|all (?:(?:the|four|market) )*sections|full (?:market )?(?:notebook|report|brief)"
FILLER = set(
    """
    a an the this that these those it its and or but of in on at to for from with within by as is are was be
    i i'd i'm im me my we us our you your want need would like could can please let lets let's
    show give get send tell make create build add include including includes set setup up put prepare generate summarize summarise
    save saved run runs keep write have has do does did what what's which where how when whats
    notebook notebooks note notes template templates page report reports brief summary summaries overview recap wrap
    snapshot snapshots update updates section sections format review reviews reflect reflection retrospective look
    back everything all full market markets nifty index india indian nse stock stocks share shares names members
    company companies trading day days session sessions week weeks month months year years today today's tonight
    top biggest main key each every their there them they near nearest close closest distance than
    last past previous whole period also plus then just only about around over during through any some my
    schedule scheduled manual manually demand automatic automatically no not without except
    ready quick short simple basic local private own new daily weekly monthly yearly 50 fifty
""".split()
)


def _title(text):
    """An explicit name, and the text without it."""
    for pattern in (
        r"\b(?:called|titled|named|(?:call|name|title) it)\s+[\"“]([^\"”]{1,100})[\"”]",
        r"\b(?:called|titled|named|(?:call|name|title) it)\s+([^,.\"“]{1,100}?)"
        r"(?=\s+(?:with|every|each|at|after|before|on|that|covering|showing|including|using)\b|[,.]|$)",
    ):
        if match := re.search(pattern, text, re.I):
            return match[1].strip(), text[: match.start()] + " , " + text[match.end() :]
    return "", text


def requested_changes(instruction):
    """Even when only the model understood the section, the user must opt in."""
    _, said = _title(" ".join(instruction.casefold().replace("’", "'").split()))
    said = re.sub(rf"\b(?:{NEGATED_CHANGES})\b", "", said)
    return bool(re.search(rf"\b(?:{CHANGES_ONLY})\b", said))


async def suggest(instruction):
    """Propose a format. Everything it cannot represent is listed in gaps."""
    if (
        not isinstance(instruction, str)
        or not 1 <= len(instruction.strip()) <= MAX_INSTRUCTION
    ):
        raise ValueError(f"Describe the notebook in 1 to {MAX_INSTRUCTION} characters.")
    title, said = _title(" ".join(instruction.split()))
    said = re.sub(
        r"\b([ap])\.m\b\.?", r"\1m", " ".join(said.casefold().replace("’", "'").split())
    )
    text, gaps = said, []

    def take(pattern):
        """Blank out every match, keeping positions. Returns the matches."""
        nonlocal text
        pattern = rf"(?<![\w&])(?:{pattern})(?![\w&])"
        found = list(re.finditer(pattern, text))
        text = re.sub(pattern, lambda m: " " * len(m[0]), text)
        return found

    def says(pattern):
        return re.search(rf"\b(?:{pattern})\b", said)

    excluded = {
        name
        for match in take(EXCLUDED)
        for name, pattern in SECTIONS.items()
        if re.search(rf"\b(?:{pattern})\b", match[0])
    }
    for pattern, gap in UNAVAILABLE:
        if take(pattern):
            gaps.append(gap)
    unavailable = bool(gaps)
    take(NEGATED_CHANGES)
    only = bool(take(CHANGES_ONLY))
    if only:
        take(SINCE)
    if take(DELIVERY):
        gaps.append("Notes are saved in the app only. Nothing is sent elsewhere.")

    # Timing
    clock = take(CLOCK)
    if clock:
        gaps.append(
            "Exact clock times cannot be set. Morning and close follow the market session."
        )
    odd = take(ODD_TIMING)
    weekday = take(WEEKDAY)
    if weekday:
        gaps.append(
            "Weekly runs follow the Friday close. Another weekday cannot be chosen."
        )
    cadences = {
        name: found[0].start()
        for name, pattern in CADENCES.items()
        if (found := take(pattern))
    }
    if weekday:
        cadences.setdefault("weekly", weekday[0].start())
    daily = cadences.pop("daily", None) is not None
    if cadences.keys() & {"weekly", "monthly", "yearly"}:
        cadences.pop("close", None)  # "Every Friday after close" is one schedule.
    order = sorted(cadences, key=cadences.get)
    schedule = order[0] if order else "manual"
    if len(order) > 1:
        gaps.append(f"Only one schedule fits a template. Kept {schedule}.")
    elif not order and daily:
        schedule = (
            "morning" if any(re.search(r"\dam|\d am", m[0]) for m in clock) else "close"
        )
        gaps.append(
            f"Daily was set to {schedule}. Morning and close are both available."
        )
    if odd:
        gaps.append(f"“{odd[0][0]}” is not an available schedule. Set to {schedule}.")

    if take(CHANGES):
        gaps.append(
            "Changes are compared with the previous trading session only."
            if only
            else "Material changes are not compared here. Ask for changes only to compare with the previous session."
        )
    if take(CONDITION):
        gaps.append("Conditions and thresholds are not applied.")
    live = take(LIVE) or says("today(?:'s)?")

    # Sections
    records = take(RECORDS)
    places = {}
    for name, pattern in SECTIONS.items():
        if found := take(pattern):
            places[name] = found[0].start()
    sections = sorted(places, key=places.get)
    if "leaders" in places:
        take(
            rf"{LEADER_WINDOW}[ -]?(?:trading )?(?:day|session)s?"
        )  # The window already used.
    if take(EVERYTHING) and not records:
        sections += [
            name for name in MARKET if name not in sections and name not in excluded
        ]
    about_market = says("markets?|nifty")
    if (
        not sections
        and not records
        and not unavailable
        and about_market
        and says(OVERVIEW)
    ):
        sections = [
            name for name in ("breadth", "leaders", "events") if name not in excluded
        ]
        if sections:
            gaps.append("No sections were named, so common ones are suggested.")
    nouns = list(dict.fromkeys(re.findall(r"\b(day|week|month|year)(?:s|'s)?\b", text)))
    if not sections:
        if not records and (about_market or not says(REVIEW)):
            raise ValueError(" ".join([HELP, *gaps]))
        if not nouns and says("today(?:'s)?"):
            nouns = ["day"]
        fits = {value: key for key, value in PERIODS.items()}
        period = nouns[0] if nouns else fits.get(schedule)
        if not period:
            raise ValueError(
                " ".join(["Choose a day, week, month or year for the review.", *gaps])
            )
        if len(nouns) > 1:
            gaps.append(f"A template covers one period. Kept {period}.")
        if schedule not in ("manual", PERIODS[period]):
            schedule = PERIODS[period]
            gaps.append(f"A {period} review can only be scheduled as {schedule}.")
        if says(r"(?:last|previous|past|prior) (?:trading )?(?:day|week|month|year)"):
            gaps.append("An earlier period cannot be chosen in a template.")
        sections = [period]
    else:
        if records:
            gaps.append(
                "Journal reviews need their own day, week, month or year template."
            )
        prices = [name for name in sections if name != "events"]
        if prices and (live or set(nouns) - {"day"}):
            gaps.append(
                "Market sections use the last completed session, not live prices or a chosen period."
            )
        if "leaders" in sections:
            gaps.append(
                f"Leaders rank estimated index points over {LEADER_WINDOW} sessions, not one-day gainers."
            )
        if "events" in sections and says("rbi|cpi|gdp|inflation"):
            gaps.append(
                "Events list the India calendar and cannot be limited to one release."
            )
        if "low40" in sections and not says(r"40d?|low ?40"):
            gaps.append("Lows use the 40-session low.")

    if only and not set(sections) & set(changes.SECTIONS):
        only = False
        gaps.append(CHANGES_NEED)
    elif only and schedule in ("weekly", "monthly", "yearly"):
        gaps.append(
            "Changes compare the last two closes, not the time since the last note."
        )

    unused = []
    for word in re.findall(r"[^\W_]+(?:['&.-][^\W_]+)*", text):
        word = word.removesuffix("'s")
        if word not in FILLER and word not in unused:
            unused.append(word[:30])
    if unused:
        more = f" and {len(unused) - 8} more" if len(unused) > 8 else ""
        gaps.append(f"These words were not used. {', '.join(unused[:8])}{more}.")

    if not title or not title.isprintable():
        title = (
            f"{sections[0].title()} review"
            if sections[0] in PERIODS
            else ", ".join(MARKET[s] for s in sections)
        )
    recipe = validate(
        dict(
            kind="notebook",
            title=title,
            sections=sections,
            schedule=schedule,
            changes_only=only,
        )
    )
    return dict(recipe=recipe, gaps=list(dict.fromkeys(gaps)))


# Samples. Each builder returns (question, answer, card, gap) with card None when unavailable.


def _number(value, form, suffix=""):
    return "Unknown" if value is None else format(value, form) + suffix


def _card(report, now, title, rows, warnings, columns, table):
    if report.get("pending_close"):
        warnings = [*warnings, "The latest close is still incomplete."]
    return dict(
        title=f"{title} · {report['as_of']} close",
        as_of=now.isoformat(),
        source="Kite · NSE",
        warnings=warnings,
        rows=rows,
        table=dict(columns=columns, rows=table),
    )


def _breadth(report, now):
    question = "NIFTY 50 breadth at the last close"
    advancing = report["breadth"]["advancing"]
    known, up = advancing["known"], advancing["count"]
    if not known:
        return (
            question,
            None,
            None,
            "Breadth unavailable. No stock has a verified daily change.",
        )
    moves = sorted(
        (
            (m["symbol"], m["change_pct"])
            for m in report["members"]
            if m["change_pct"] is not None
        ),
        key=lambda move: (-move[1], move[0]),
    )
    down = sum(change < 0 for _, change in moves)
    index = report["index_change_pct"]
    answer = f"{up} of {known} NIFTY 50 stocks advanced and {down} declined at the {report['as_of']} close."
    if index is not None:
        answer += f" The index moved {index:+.2f}%."
    gap = (
        f"Breadth is partial. {50 - known} of 50 stocks have no verified daily change."
        if known < 50
        else None
    )
    rows = [
        dict(label="Index close", value=_number(report["index_close"], ",.2f")),
        dict(label="Index change", value=_number(index, "+.2f", "%")),
        dict(label="Advancing", value=f"{up}/{known}"),
        dict(label="Declining", value=f"{down}/{known}"),
        dict(label="Unchanged", value=f"{max(known - up - down, 0)}/{known}"),
    ]
    table = [[symbol, round(change, 2)] for symbol, change in moves]
    return (
        question,
        answer,
        _card(
            report,
            now,
            "NIFTY 50 breadth",
            rows,
            [gap] if gap else [],
            ["Stock", "Day %"],
            table,
        ),
        gap,
    )


def _leaders(report, now):
    question = f"NIFTY 50 leaders over {LEADER_WINDOW} sessions"
    info = report["attribution"][LEADER_WINDOW]
    if info["status"] != "complete":
        return (
            question,
            None,
            None,
            (
                f"Leaders unavailable. {info['covered_sessions']} of {LEADER_WINDOW} sessions have "
                "complete closes and weights."
            ),
        )

    def names(rows):
        return (
            ", ".join(f"{row['symbol']} {row['points']:+.1f}" for row in rows) or "None"
        )

    added, removed = names(info["leaders"]), names(info["laggards"])
    baseline = next(
        (m.get("factor_date") for m in report["members"] if m.get("factor_date")), None
    )
    warnings = [
        "Points are estimates from prior closes and free-float weights"
        + (f" dated {baseline}." if baseline else ".")
        + " Later factor changes may be missing.",
        "Corporate-action adjustments are unverified.",
    ]
    rows = [
        dict(label="Index move", value=_number(info["index_move"], "+,.1f", " pts")),
        dict(label="Added most", value=added),
        dict(label="Removed most", value=removed),
        dict(label="Not attributed", value=_number(info["residual"], "+,.1f", " pts")),
    ]
    points = sorted(
        ((s, p) for s, p in info["points"].items() if p is not None),
        key=lambda item: (-item[1], item[0]),
    )
    answer = (
        f"Estimated points over {LEADER_WINDOW} sessions to {report['as_of']}. "
        f"Added most, {added}. Removed most, {removed}."
    )
    return (
        question,
        answer,
        _card(
            report,
            now,
            f"NIFTY 50 leaders, {LEADER_WINDOW} sessions",
            rows,
            warnings,
            ["Symbol", f"Points ({LEADER_WINDOW})"],
            [[s, round(p, 2)] for s, p in points],
        ),
        None,
    )


def _low40(report, now):
    question = "NIFTY 50 stocks nearest their 40-session low"
    ranked = recipes.screen(
        report,
        recipes.validate(
            dict(kind="screen", schedule="manual", sort="above_low_40d_pct")
        ),
    )
    members, unknown = ranked["members"], ranked["unknown"]
    if not members:
        return (
            question,
            None,
            None,
            "Near 40-session low unavailable. No stock has 40 verified sessions.",
        )
    gap = (
        f"40-session lows are partial. {unknown} stocks lack 40 verified sessions."
        if unknown
        else None
    )
    nearest = [(m["symbol"], m["above_low_40d_pct"]) for m in members]
    answer = (
        f"Nearest the 40-session low at the {report['as_of']} close, "
        + ", ".join(f"{symbol} {pct:.1f}% above" for symbol, pct in nearest[:3])
        + "."
    )
    return (
        question,
        answer,
        _card(
            report,
            now,
            "Near 40-session low",
            [
                dict(label=symbol, value=f"{pct:.2f}% above")
                for symbol, pct in nearest[:SHOWN]
            ],
            ["Corporate-action adjustments are unverified.", *([gap] if gap else [])],
            ["Symbol", "Close", "Above low %"],
            [
                [m["symbol"], m["close"], round(m["above_low_40d_pct"], 2)]
                for m in members
            ],
        ),
        gap,
    )


BUILDERS = {"breadth": _breadth, "leaders": _leaders, "low40": _low40}


async def _report(factory, now):
    """The verified close report, or why there is none."""
    try:
        return await asyncio.to_thread(briefs.calculate, factory, now), None
    except ValueError:
        return (
            None,
            "No verified close report yet. Check the calendar and dated NIFTY coverage.",
        )
    except Exception as exc:  # A failed read must not lose the events section.
        log.warning("Notebook close report unavailable (%s)", type(exc).__name__)
        return None, "Stored market history could not be read."


async def _previous(factory, report, now):
    """The close report just before this one, or why there is none."""
    try:
        day = date.fromisoformat(report["as_of"])
        return await asyncio.to_thread(changes.previous, factory, day, now), None
    except ValueError as exc:
        return None, str(exc)
    except Exception as exc:  # A failed read must not lose the events section.
        log.warning("Previous close report unavailable (%s)", type(exc).__name__)
        return None, "The previous close report could not be read."


async def _events(now):
    question = "Upcoming India economic events"
    try:
        async with asyncio.timeout(10):
            result = await calendar.get_calendar(get_market_deps(), countries="IN")
        card = evidence.events_card(result.to_envelope(), now)
        answer = card["summary"]
        card = {
            key: card[key] for key in ("title", "as_of", "source", "warnings", "rows")
        }
    except Exception as exc:  # A failed source must not lose the other sections.
        log.warning("Notebook events unavailable (%s)", type(exc).__name__)
        return (
            question,
            None,
            None,
            "India events unavailable. The calendar could not be read.",
        )
    stale = any("stale" in warning.lower() for warning in card["warnings"])
    return (
        question,
        answer,
        card,
        "India events come from a stale copy." if stale else None,
    )


async def evaluate(factory, owner, recipe, now):
    """A sample of the market sections. Reads public data only, so the owner is never used."""
    recipe = validate(recipe)
    sections = recipe["sections"]
    if sections[0] in PERIODS:
        raise ValueError("Period reviews use local records, not market sections.")
    wanted = [name for name in sections if name in BUILDERS]

    async def skip():
        return None

    close, events = await asyncio.gather(
        _report(factory, now) if wanted else skip(),
        _events(now) if "events" in sections else skip(),
    )
    report, reason = close or (None, None)
    gaps = (
        [f"{', '.join(MARKET[name] for name in wanted)} unavailable. {reason}"]
        if reason
        else []
    )
    pending = bool(report and report.get("pending_close"))
    if pending:
        gaps.append(f"The {report['as_of']} close is still incomplete.")
    only = recipe.get("changes_only", False)
    earlier, same, shown = None, {}, []
    if only and report:
        earlier, reason = await _previous(factory, report, now)
        if reason:
            names = ", ".join(MARKET[name] for name in wanted)
            gaps.append(f"{names} not compared. {reason}")
    thread, snapshots = str(uuid.uuid4()), []
    for name in sections:
        if name == "events":
            question, answer, card, gap = events
            if only and card:
                question += " (unfiltered)"
                card = dict(card, title=f"{card['title']} · unfiltered")
        elif report and (earlier or not only):
            detail = None
            if only:
                changed, detail = changes.compare(name, earlier, report)
                if changed is None:
                    gaps.append(f"{MARKET[name]} not compared. {detail}")
                    continue
                if not changed:
                    same[name] = detail
                    continue
            try:
                question, answer, card, gap = BUILDERS[name](report, now)
            except (KeyError, TypeError, ValueError, IndexError):
                gaps.append(f"{MARKET[name]} unavailable. Incomplete report fields.")
                continue
            if detail and card:
                since = earlier["as_of"]
                answer = f"Changed since the {since} close. {detail}. {answer}"
                row = dict(label=f"Change since {since}", value=detail)
                card = dict(card, rows=[row, *card["rows"]])
        else:
            continue
        if gap:
            gaps.append(gap)
        if card:
            shown.append(name)
            snapshots.append(
                dict(
                    message_id=str(uuid.uuid4()),
                    thread_id=thread,
                    text=question,
                    scope="IN" if name == "events" else "NIFTY",
                    answer=answer,
                    created_at=now.isoformat(),
                    skill="notebook",
                    card=card,
                )
            )
    if only:
        parts = []
        if moved := [MARKET[name] for name in wanted if name in shown]:
            parts.append(f"Changed, {', '.join(moved)}.")
        if same:
            kept = ", ".join(f"{MARKET[name]} ({same[name]})" for name in same)
            parts.append(f"No material changes in {kept}.")
        if missed := [
            MARKET[name] for name in wanted if name not in shown and name not in same
        ]:
            parts.append(f"No result for {', '.join(missed)}.")
        if "events" in shown:
            parts.append("India events are unfiltered.")
        if earlier:
            parts.append(
                f"Compared the {report['as_of']} close with {earlier['as_of']}."
            )
        summary = f"{recipe['title']} · {' '.join(parts)}"
        return dict(
            summary=summary, snapshots=snapshots, gaps=gaps, pending_close=pending
        )
    summary = (
        f"{recipe['title']} · {len(snapshots)} of {len(sections)} sections available."
    )
    if report:
        summary += f" Prices are from the {report['as_of']} close."
    return dict(summary=summary, snapshots=snapshots, gaps=gaps, pending_close=pending)

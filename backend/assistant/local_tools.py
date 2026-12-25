"""Private specialists in general chat. Choose a panel and its scope from the user's own words.

Only the setup name and authorization are checked here. This module never calls a model. A turn stores only which panel to show and the
scope that was stated. The browser asks the existing private endpoints and keeps the answer there.
"""

from datetime import date, datetime, timedelta
import re
from typing import NamedTuple

from fastapi import HTTPException
from sqlalchemy import text

from backend.assistant import agents, explanation, newsy, orchestrator, watches
from backend.market.market_hours import IST

OPEN = {"strategy": "strategies", "automation": "updates", "journal": "tools", "portfolio": "tools"}
SAYS = {
    "strategy": "This setup’s records stay local.",
    "journal": "Ask Journal checks recorded trades locally.",
    "portfolio": "Portfolio checks live exposure locally. Use Ask Journal for recorded trades.",
}
REFINE = {
    "strategy": "It answers about one run in one mode. Name practice or live, and use Journal for results over other dates.",
    "journal": (
        "Say practice or live, with today, yesterday, this week, last week, the last N days (up to 93) "
        "or a date such as 2026-01-05. “What did I know” also needs a time such as 10:15."
    ),
    "portfolio": "It covers current holdings only, not other dates.",
}
NOT_PORTFOLIO = (
    "Portfolio covers the current live account only and has no P&L. Journal is offered instead. "
    "It covers recorded practice or live trades, not current holdings or unrealised gains. Say what to review there."
)
NOT_READ = "Pending orders, margins and balances can’t be read here. Journal covers recorded trades. Say what to review there."
NO_DRY_RUN = "Dry runs have no trades. Choose practice or live."
NO_ACTION = "I can’t place, change or cancel orders, or start and stop a strategy. Nothing changed."

_MODES = {
    "paper": r"paper|practi[cs]e|simulat(?:ed|ion)|virtual",
    "live": r"live(?! (?:prices?|markets?|data|quotes?|news|charts?|ticks?)\b)|real[ -]money",
    "dry_run": r"dry[ -]?runs?",
}
_ANY_MODE = "|".join(_MODES.values())
_NOT_MODE = re.compile(
    rf"\b(?:not|no|non|without|except|excluding|instead of|rather than)[ -](?:(?:my|the|in|a) )*(?:{_ANY_MODE})\b", re.I
)
_DAY = r"\d{4}-\d{2}-\d{2}"
_RANGE = re.compile(rf"\b(?:from|between) ({_DAY}) (?:to|and|until|through) ({_DAY})\b", re.I)
_NAMED = re.compile(
    rf"\b(?:(today|yesterday|this week|this month|last month)|(last week)|(?:last|past|previous) (\d{{1,4}}) days?|({_DAY}))\b",
    re.I,
)
_CLOCK = re.compile(r"\b(?:at|by|as of)\s+(\d{1,2}:\d{2})(?:\s*([ap]m))?\b", re.I)  # as in journal_review.window
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?|(?:in|last|\d) may|may \d+)"
)
# Any other wording about time. It is asked about, never dropped.
_OTHER = re.compile(
    rf"\b(?:{_MONTH}|q[1-4]|weeks?|months?|quarters?|years?|weekend|all[ -]time|overall|lifetime|ever|so far|"
    r"recent(?:ly)?|lately|20\d\d|\d{1,2}(?:st|nd|rd|th)|\d{1,2}/\d{1,2})\b"
    r"|\b(?:since|before|after|until|till|between|except|excluding|ago)\b"
    r"(?! (?:all |the |its |my |recorded )*(?:costs?|charges|fees|entry|exit|entering|exiting|fills?|decision|"
    r"(?:it|we|i) (?:entered|exited))\b)",
    re.I,
)
_KNEW = re.compile(r"\b(?:know|known|knew|as of)\b", re.I)
_MINUTES = re.compile(r"\b\d+[ -]?(?:m|mins?|minutes?|h|hrs?|hours?)\b", re.I)

_RESULTS = re.compile(
    r"\b(?:p\s*&?\s*l|pnl|profit\w*|loss(?:es)?|lost|earn(?:ed|ing)?|returns?|gain(?:ed|s)?|how much (?:did|have|am)|"
    r"(?:up|down) (?:today|by|so far))\b",
    re.I,
)
_UNREAD = re.compile(r"\b(?:(?:open|pending|working) orders?|margins?|balance|funds|buying power)\b", re.I)
_ACTION = re.compile(
    r"\W*(?:(?:please|can you|could you|now|go ahead and|just) )*(?:buy|sell|cancel|place|modify|close|exit|square off|execute|"
    r"approve|reject|deploy|start|stop|pause|resume|enable|disable)\b"
    r"(?![ -](?:rules?|reasons?|conditions?|criteria|logic|settings?|plan|price|time|signals?|decisions?|loss)\b)",
    re.I,
)
_SCHEDULE = re.compile(
    r"\b(?:alert|notify|remind|warn|ping) me\b|\b(?:tell|let) me (?:know )?(?:if|when|whenever)\b|\b(?:schedule|automate)\b"
    r"|\b(?:every|each) (?:\d+ )?(?:minutes?|hours?|day|morning|evening|week|month|(?:mon|tues|wednes|thurs|fri)day)\b"
    r"|\b(?:set up|create|add|make) (?:an? |the )?(?:\w+ ){0,2}(?:alert|reminder|rule|report|check)\b",
    re.I,
)
_QUESTION = re.compile(r"\W*(?:what|which|why|how|when|did|does|do|is|are|was|were)\b", re.I)
_DOMAINS = (
    ("strategy", r"strateg(?:y|ies)|setups?"),
    ("portfolio", r"holdings?|portfolio|exposure"),
    ("journal", r"journal"),
)
_HELD = r"positions?|i (?:own|hold|have \d+)|i(?:['’]m| am) (?:holding|long|short)"

# Setup names made only of these words are also ordinary market language.
_ORDINARY = re.compile(
    r"\b(?:nifty|bank ?nifty|bank|options?|long|short|bull|bear|calls?|puts?|iron|condors?|fly|straddles?|strangles?|"
    r"spreads?|butterfly|covered|calendar|momentum|breakouts?|trends?|following|intraday|daily|weekly|monthly|expiry|"
    r"theta|delta|neutral|mean|reversion|rsi|emas?|vwap|breadth|scalp\w*|swing|hedg\w*|strategy|setup|paper|live|test|"
    r"the|an?|and|of|markets?|stocks?|news|events?|reports?|brief|alerts?|portfolio|journal)\b",
    re.I,
)
_COMPANIES = {name.casefold() for symbol, names in newsy.ALIASES.items() for name in (symbol, *names)}


class Setup(NamedTuple):
    id: str | None  # only when one authorized setup matches
    distinctive: bool  # not a company or ordinary market words
    rest: str  # the question without the name, which may contain "live" or a period


def find_setup(factory, owner, question):
    """The saved setup named in a question, or None. Names are compared here and never sent anywhere."""
    if not factory:
        return None
    from backend.assistant.strategy_context import setup

    with factory() as db:
        ids, rest, found = {}, question, []
        for row in db.execute(text("SELECT id, name FROM strategies WHERE owner_id=:owner"), dict(owner=owner)):
            if (row.name or "").strip():
                ids.setdefault(row.name.strip().casefold(), []).append(row.id)
        for name in sorted(ids, key=len, reverse=True):
            rest, count = re.subn(rf"(?<!\w){re.escape(name)}(?!\w)", " _ ", rest, flags=re.I)
            if count:
                found.append(name)
        if not found:
            return None
        chosen = None
        if len(found) == 1 and len(ids[found[0]]) == 1:
            try:
                chosen = setup(db, owner, ids[found[0]][0]).id
            except HTTPException:
                pass  # not authorized here, so the panel asks
    distinctive = any(
        name not in _COMPANIES and re.search(r"[^\W\d_]", _ORDINARY.sub(" ", name)) for name in found
    )
    return Setup(chosen, distinctive, rest)


def _mode(question):
    """(mode, unclear). Two modes or “not live” never become one."""
    found = [mode for mode, pattern in _MODES.items() if re.search(rf"\b(?:{pattern})\b", question, re.I)]
    if len(found) == 1 and not _NOT_MODE.search(question):
        return found[0], False
    return None, bool(found)


def _window(question, now, base=None):
    """(journal fields or None, unclear). `base` supplies the day for a follow-up that states only a time."""
    from backend.assistant import journal_review, strategy_analyst

    today, found = now.astimezone(IST).date(), []
    try:
        for match in _RANGE.finditer(question):
            found.append(dict(period="range", from_date=date.fromisoformat(match[1]), date=date.fromisoformat(match[2])))
        rest = _RANGE.sub(" ", question)
        for name, last_week, days, day in _NAMED.findall(rest):
            if last_week:
                monday = today - timedelta(days=today.weekday() + 7)
                found.append(dict(period="range", from_date=monday, date=monday + timedelta(days=6)))
            elif day:
                found.append(dict(period="day", date=date.fromisoformat(day)))
            else:
                found.append(strategy_analyst._period(name, days, today))
        rest = _NAMED.sub(" ", rest)
        clocks = _CLOCK.findall(rest)
        rest = _CLOCK.sub(" ", rest)
        if len(found) > 1 or len(clocks) > 1 or agents.PERIOD.search(rest) or _OTHER.search(rest):
            return None, True
        if not clocks and _KNEW.search(rest):
            return None, True  # the journal needs a cutoff time for this
        if not found and not clocks:
            return None, False
        fields = found[0] if found else {k: v for k, v in (base or {}).items() if k != "as_of"}
        fields = {k: v.isoformat() if isinstance(v, date) else v for k, v in fields.items() if v is not None}
        for clock, half in clocks:
            when = datetime.strptime(clock + half, "%I:%M%p") if half else datetime.strptime(clock, "%H:%M")
            fields["as_of"] = when.strftime("%H:%M")
        # The journal's own limits decide: no future dates and at most 93 days.
        journal_review.window(journal_review.JournalQuery(mode="paper", **fields), now)
        return fields, False
    except ValueError:
        return None, True


def _domain(question):
    return next((agent for agent, words in _DOMAINS if re.search(rf"\b(?:{words})\b", question, re.I)), None)


def _schedules(question):
    return bool(_SCHEDULE.search(question)) and not _QUESTION.match(question)


def agent_for(question):
    """The specialist for a question already known to be private."""
    domain = _domain(question)
    if domain == "strategy":
        return domain  # its own chat also previews monitoring rules
    if _schedules(question):
        return "automation"
    return domain or ("portfolio" if re.search(rf"\b(?:{_HELD})\b", question, re.I) else "journal")


def automation(question):
    if not watches.enabled():
        return dict(open="updates", answer="Saved checks are turned off. Nothing was created or changed.")
    drafting = _schedules(question)
    return dict(
        agents=["automation"],
        open="updates",
        answer="Review this check before saving it. Nothing was created or changed."
        if drafting else "Your saved checks are listed here. Nothing was changed.",
        local_tool=dict(agent="automation", action="draft" if drafting else "list"),
    )


def reply(question, now, *, agent=None, setup=None, prior=None):
    """Turn fields for one private specialist. Every value comes from the question or the turn before it."""
    agent = agent or agent_for(question)
    if _ACTION.match(question):
        return dict(open=OPEN[agent], answer=NO_ACTION)
    if agent == "automation":
        return automation(question)
    words = setup.rest if setup else question
    stated, clarify = _mode(words)
    note = None
    if agent == "portfolio" and (stated in ("paper", "dry_run") or _RESULTS.search(words)):
        agent, note = "journal", NOT_PORTFOLIO
    prior = prior if prior and prior["agent"] == agent else {}
    mode = stated or (None if clarify else prior.get("mode"))
    tool = dict(agent=agent)
    today = dict(period="day", date=now.astimezone(IST).date().isoformat())

    if agent == "journal":
        dates, unclear = _window(words, now, prior.get("journal"))
        if not unclear and (dates := dates or prior.get("journal")):
            tool["journal"] = dict(dates)
        clarify |= unclear or bool(prior.get("clarify") and "journal" not in tool)
        if mode == "dry_run":
            mode, note = None, NO_DRY_RUN
        if _UNREAD.search(words):
            note = NOT_READ
    elif agent == "strategy":
        if sid := setup.id if setup else prior.get("strategy_id"):
            tool["strategy_id"] = sid
        dates, unclear = _window(_MINUTES.sub(" ", words), now)
        # The strategy chat itself reads “today” and “last N days”. Any other date would show the latest run.
        covered = not dates or dates == today or (
            "as_of" not in dates and re.search(r"\b\d+ days?\b", words, re.I)
        )
        clarify |= unclear or not covered or bool(prior.get("clarify") and not (stated or dates))
    else:
        dates, unclear = _window(words, now)
        clarify |= unclear or dates not in (None, today)

    if mode:
        tool["mode"] = mode
    answer = SAYS[agent]
    if clarify or note:
        tool["clarify"] = True
        answer = note or f"{answer} {REFINE[agent]}"
    else:
        missing = [
            label for label, needed in (
                ("the setup", agent == "strategy" and "strategy_id" not in tool),
                ("practice or live", agent != "portfolio" and not mode),
            ) if needed
        ]
        if missing:
            answer += f" Choose {' and '.join(missing)}."
    return dict(agents=[agent], open=OPEN[agent], answer=answer, local_tool=tool)


# Follow-ups.

_RECORD = (
    r"(?:entry|entries|entered|exit(?:s|ed)?|fills?|filled|skipped|reject(?:ed|ions?)?|refus(?:ed|als?)|decisions?|"
    r"slippage|drawdown|charges|lots?|legs?|versions?|settings|trades?|positions?|p\s*&?\s*l|pnl|profits?|loss(?:es)?)"
)
_MONEY = r"(?:profit\w*|loss(?:es)?|lost|losing|winning|earned|made money)"
_THE_RECORD = re.compile(rf"\b(?:the|that|this|those|these|its) (?:[\w&]+ ){{0,2}}{_RECORD}\b", re.I)
_POINTS = re.compile(r"\b(?:it|that|those|these|them|they|ones)\b", re.I)
_ASKS = re.compile(
    r"\?|\b(?:why|which|what|how|when|where|who|did|does|was|were|show|list|explain|compare)\b", re.I
)
_MARKET = re.compile(
    r"\b(?:nifty|bank ?nifty|sensex|markets?|breadth|sectors?|index|indices|stocks?|shares?|gainers?|losers?|rsi|emas?)\b",
    re.I,
)
_NEWS = re.compile(r"\b(?:news|headlines?|events?|calendar|rbi)\b", re.I)
_SMALL = set("""
    and or but also what about how in on for the only just same now again show me instead please then vs at by as of
    mode account with is was did do i it that those them s
""".split())


def last(history):
    """The panel shown by the turn just before this one. An older one is no longer the subject."""
    tool = history[-1].get("local_tool") if history else None
    return tool if isinstance(tool, dict) and tool.get("agent") in agents.HANDOFF else None


def _only_scope(question):
    """“And yesterday?” or “what about live?”: a period or mode and nothing else."""
    rest = question
    for pattern in (_RANGE, _NAMED, _CLOCK, agents.PERIOD, re.compile(rf"\b(?:{_MONTH}|{_ANY_MODE})\b", re.I)):
        rest = pattern.sub(" ", rest)
    return rest != question and not set(re.findall(r"[a-z]+", rest.lower())) - _SMALL


def follows(question, prior):
    """Whether this continues the private panel. A new public question does not."""
    pointing = bool(_THE_RECORD.search(question) or _POINTS.search(question))
    if prior["agent"] == "automation" and _ACTION.match(question):
        return False  # “pause it” already has its own reply
    if explanation.wanted(question) or _only_scope(question):
        return True
    if _ACTION.match(question):
        return pointing
    if _THE_RECORD.search(question):
        return True
    if orchestrator.conceptual(question) or (
        orchestrator.private_question(question) and not orchestrator.private(question)
    ):
        return False
    if re.search(r"\b(?:my|mine|our)\b", question, re.I) and not pointing:
        return False  # a complete private request starts with its own scope
    if _MARKET.search(question) or agents.mentioned(question):
        return False
    if prior["agent"] != "portfolio" and _NEWS.search(question):
        return False
    return bool(
        re.search(rf"\b(?:{_RECORD}|{_MONEY})\b", question, re.I)
        or _POINTS.search(question) and _ASKS.search(question)
    )


def follow_up(question, now, prior, setup=None):
    """The same panel with its stated scope, changed only by what this question states."""
    return reply(question, now, agent=_domain(question) or prior["agent"], setup=setup, prior=prior)

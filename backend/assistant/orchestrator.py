"""The conversation. A model talks and may name specialists. This file decides what they read.

Only the current public question, earlier public turns of the same thread and scope, and checked
public evidence are sent. Replies are text: nothing here can trade, save or change anything.
"""

import asyncio
import json
import re
import time
from typing import NamedTuple

from backend.assistant import agents, pi, watches
from backend.market.returns import ALLOWED_PERIODS

# Seconds. The "by" limits count from the start of the 45-second turn.
LEAD, READS_BY, NOTE, NOTE_BY, FINAL, DONE_BY = 14, 27, 8, 33, 11, 41
MAX_AGENTS, MAX_PAIRS, MAX_ANSWER, MAX_BYTES = 3, 6, 6000, 15000
# One of these alone may be a typed request, such as a sector screen or a follow rule.
CLASSIFIED = {
    "market": {"breadth", "events", "analysis", "explain"},
    "news": {"news", "events", "explain"},
    "screener": {"analysis", "explain"},
    "automation": {"workflow", "news", "events", "breadth"},
}
SPOKEN = {
    "breadth": ("breadth", None), "news": ("headlines", None), "events": ("events", None),
    "nifty": ("brief", None), "analysis": ("movement", "NIFTY 50 screener result"),
}
PUBLIC = {
    "conversation", "breadth", "news", "events", "nifty", "analysis", "investigation",
    "sessions", "notices", "company", "derivatives",
}
SENSITIVE = (
    "That message looks like it contains a credential or personal identifier, so it was not sent to a model. "
    "Remove it and ask again."
)


class Reply(NamedTuple):
    answer: str
    agents: tuple
    model: str
    reads: tuple[str, ...] = ()
    periods: tuple[str, ...] = ()


# What may leave the app.

_NOUN = (
    r"(?:journal|holdings?|positions?|portfolio|trades?|orders?|setups?|account|p\s*&?\s*l|pnl|losses|notes|"
    r"lessons?|strateg(?:y|ies))\b"
)
_PRIVATE = re.compile(
    r"\b(journal|holdings|my holding|what did i know|what was known|"
    r"i (?:bought|sold|lost|earned|made|own|hold|invested|shorted|have \d+)|i(?:['’]m| am) (?:holding|long|short)|"
    r"did i (?:make|earn|lose|spend)|positions?|portfolio|trades?|orders?|setups?|account|my strategy|"
    r"(?:my|our) (?:[\w-]+ ){0,2}(?:profits?|loss(?:es)?|gains?|returns?|earnings|performance|balance|margin|funds|exposure)|"
    r"p\s*&?\s*l|pnl|losses|my notes|my lessons?)\b",
    re.I,
)
_GENERAL = re.compile(
    r"\bwhat(?:['’]s| is| are| does| do| can you)\b|\b(?:explain|define|describe|teach|compare|tell me about)\b"
    r"|\bhow (?:do|does|can|could|should|would|to)\b|\b(?:why|when) (?:do|does|is|are|should|would)\b"
    r"|\bdifference between\b|\b(?:can|could|do|are|will|would) you\b",
    re.I,
)
# A question about the assistant itself may say "my portfolio" without describing it.
_CAPABILITY = re.compile(
    r"\b(?:what|how) (?:else )?(?:can|could|do|would) you (?:do|help|work|handle|use|see|access|support|protect|store)\b"
    r"|\b(?:can|do|are) you (?:able to )?(?:access|see|read|store|share|have access)\b",
    re.I,
)
# Records, not ideas: something owned, pointed at, dated or named.
_OWNED = re.compile(
    r"\b(?:my|mine|our|ours)\b|\bi['’](?:m|ve|d)\b|\b(?:did|have|had|was|am|were) (?:i|we)\b"
    r"|\bdo (?:i|we) (?:have|own|hold)\b"
    r"|\b(?:i|we) (?:bought|sold|lost|earned|made|have|had|hold|own|held|did|was|am|entered|exited|placed|invested|shorted)\b"
    rf"|\b(?:the|this|that|these|those|open|current|pending|recent|latest|last|executed|saved|live|paper) {_NOUN}"
    r"(?! (?:types?|book|flow|sizing|size|management|matching)\b| (?:of|on|for) an?\b)"
    r"|(?:^|\b(?:please|you|and) )(?:show|list|open|view|review|summari[sz]e|analy[sz]e|check|pull|fetch|get)\b"
    r"|\b(?:today(?!['’]?s market)|yesterday|currently|now|(?:this|last) (?:week|month|year))\b"
    r"|\bstrateg(?:y|ies) (?:is |are )?(?:doing|running|active|paused|live|enabled|losing|winning|status)\b"
    r"|\b(?:setup|strategy|account)[ :]+[\"“]?(?-i:[A-Z0-9])|\d{4}",
    re.I,
)
_TERMS = re.compile(
    r"\b(?:covered calls?|iron condors?|butterfl(?:y|ies)|straddles?|strangles?|(?:bull|bear|call|put|credit|debit|"
    r"calendar|ratio)(?: (?:call|put))? spreads?|collars?|protective puts?|mean reversion|momentum|delta neutral)\b",
    re.I,
)
# A capital inside a sentence may start a saved setup's name.
_NAME = re.compile(
    r"(?<=[a-z,] )(?!(?:I|NIFTY|Nifty|BANKNIFTY|NSE|BSE|RSI|EMA|IV|VIX|ATM|OTM|ITM|CE|PE|OI|PCR|VWAP|MACD|India|Indian)\b)[A-Z]"
)
_IDENTIFIER = re.compile(r"[\w.+-]+@[\w-]+\.\w|\b[A-Z]{5}\d{4}[A-Z]\b|(?<![\d,.])\d{9,}\b")
_CONCEPT = re.compile(
    r"\bwhat (?:do|does) .+ mean\b|\bwhat(?:['’]s| is| are) (?:meant by|the (?:difference|meaning|definition|purpose|formula)\b|an? )"
    r"|\bhow (?:do|does|is|are|can|should|would|to) .*\b(?:work|works|calculated|computed|differ|used|use|help|helps|"
    r"interpret|interpreted|read|affect|affects)\b"
    r"|^(?:please |can you |could you )?(?:explain|define|describe|teach me|help me understand)\b|\bdifference between\b",
    re.I,
)


def private_question(value: str) -> bool:
    return bool(_PRIVATE.search(value))


def _general(text):
    if _CAPABILITY.search(text):
        text = re.sub(rf"\bmy (?={_NOUN})", "a ", text, flags=re.I)
    return bool(_GENERAL.search(text)) and not _OWNED.search(text)


def private(text):
    """Whether a question is about the user's own records. “What is a limit order?” is not."""
    return private_question(text) and not _general(text)


def general_strategy(text):
    """A strategy idea. Anything that may name or describe a saved setup stays local."""
    text = _TERMS.sub("option", text)
    if _NAME.search(text):
        return False
    if _general(text):
        return True
    return not _OWNED.search(text) and bool(
        re.search(r"\bstrategies\b|\ban? (?:[\w-]+ ){0,3}strategy\b", text, re.I)
    )


def conceptual(text):
    """Asks what something means, with no period. The screen parser must not claim or refuse it."""
    return bool(_CONCEPT.search(text)) and not agents.PERIOD.search(text)


def sensitive(text):
    from backend.strategies.redaction import redact_text

    return bool(_IDENTIFIER.search(text)) or redact_text(text) != text


def dialogue(history, scope):
    """Earlier public turns in this scope, oldest first. Private and refused turns are left out."""
    pairs = []
    for turn in reversed(history):
        if turn.get("scope") not in (scope, "IN"):  # India events have no instrument
            break
        user, reply = turn.get("text"), turn.get("answer")
        if (
            turn.get("skill") not in PUBLIC
            # A reply that handed off to a private specialist stays out as a whole.
            or turn.get("local_tool")
            or {"strategy", "portfolio", "journal"} & set(turn.get("agents") or ())
            or not (isinstance(user, str) and isinstance(reply, str) and user and reply)
            or private(user)
            or sensitive(user)
            or sensitive(reply)
        ):
            continue
        pairs.append(dict(user=user[:800], assistant=reply[:1000]))
        if len(pairs) == MAX_PAIRS:
            break
    return pairs[::-1]


# Talking to the model.

# Claiming an action is never true here, because no model reply can start one.
_ACTED = re.compile(
    r"(?<![Ii]f )(?<!uppose )\bI(?:['’]ve| have)? (?:just |now |already )?(?:placed|bought|sold|executed|created|saved|scheduled|cancell?ed|"
    r"activated|deleted|set up)\b"
)
_LIVE = re.compile(r"\b(?:today|currently|right now|at the moment|as of now|this morning|latest)\b", re.I)
_FIGURE = re.compile(r"₹ ?\d|\d{1,3}(?:,\d{2,3})+|\d+\.\d+|\d+ ?%|\b\d{5,}\b")


def _numbers(text):
    text = re.sub(r"\bnifty ?50\b", "NIFTY", text, flags=re.I)
    text = re.sub(r"(?m)^\s*\d+[.)]\s+", "", text)  # list markers
    return {float(n.replace(",", "")) for n in re.findall(r"\d+(?:,\d{2,3})*(?:\.\d+)?", text)}


def _said(text, history):
    return " ".join([text, *(value for pair in history for value in pair.values())])


def _unsourced(answer, known):
    """A live market figure stated without any evidence."""
    allowed = _numbers(known)
    return any(
        _LIVE.search(sentence) and _FIGURE.search(sentence) and _numbers(sentence) - allowed
        for sentence in re.split(r"(?<=[.!?])\s+|\n", answer)
    )


def _left(seconds, by, started):
    return min(seconds, by - (time.monotonic() - started))


def _fit(values):
    """Stay within the internal request limit. The oldest turns go first, then the end of the evidence."""
    def large():
        return len(json.dumps(values).encode()) > MAX_BYTES

    while large() and values["history"]:
        values["history"].pop(0)
    while large() and any(item["summary"] for item in values.get("evidence", ())):
        for item in values["evidence"]:
            item["summary"] = item["summary"][: len(item["summary"]) * 3 // 4]


async def converse(text, scope, seconds, *, history=(), evidence=(), agent=None, available=()):
    """Only the lead and one explicit continuation can select public reads."""
    if seconds < 1:
        return None
    values = dict(text=text, scope=scope, history=[dict(pair) for pair in history])
    if evidence:
        values["evidence"] = [dict(item) for item in evidence]
    if agent:
        values["agent"] = agent
    if available:
        values["available"] = list(available)
    _fit(values)
    try:
        data = await asyncio.wait_for(pi.request("converse", **values), seconds)
    except Exception:  # A model failure is reported, never raised.
        return None
    if not isinstance(data, dict):
        return None
    answer, slugs, model = data.get("answer"), data.get("agents"), data.get("model")
    if "reads" in data:
        calls = data["reads"]
        if (
            slugs != [] or answer != "" or not isinstance(calls, list)
            or not 1 <= len(calls) <= MAX_AGENTS - len(evidence)
            or not all(isinstance(name, str) and name in available and name in agents.PUBLIC for name in calls)
            or len(set(calls)) != len(calls)
            or not isinstance(model, str) or pi.MODEL.get() not in (None, model)
        ):
            return None
        periods = data.get("periods", [])
        if not isinstance(periods, list) or len(periods) > len(ALLOWED_PERIODS) or bool(periods) != ("market_returns" in calls):
            return None
        if not all(isinstance(p, str) and p in ALLOWED_PERIODS for p in periods) or len(set(periods)) != len(periods):
            return None
        return Reply("", tuple(dict.fromkeys(agents.PUBLIC[name] for name in calls)), model, tuple(calls), tuple(periods))
    if (
        not isinstance(answer, str)
        or len(answer) > MAX_ANSWER
        or not isinstance(slugs, list)
        or not all(isinstance(slug, str) and slug in agents.NAMES for slug in slugs)
        or len(set(slugs)) != len(slugs)
        or len(slugs) > MAX_AGENTS
        or not isinstance(model, str)
        or pi.MODEL.get() not in (None, model)  # never accept a silent switch
        or slugs and (evidence or agent)
        or not slugs and (not answer.strip() or _ACTED.search(answer))
    ):
        return None
    return Reply(answer.strip(), tuple(slugs), model)


async def lead(message, history, started):
    """The first reply: an answer, or up to three specialists. None when the model fails."""
    reply = await converse(message.text, message.scope, _left(LEAD, DONE_BY, started), history=history, available=agents.PUBLIC)
    if reply and not reply.agents and _unsourced(reply.answer, _said(message.text, history)):
        # Read the figure instead of repeating one that has no source.
        return Reply("", ("market" if message.scope in watches.INDICES else "research",), reply.model)
    return reply


async def _interpret(message, seconds, evidence, *, history=(), agent=None):
    """Prose about supplied evidence. Any number that is not in it rejects the prose."""
    reply = await converse(message.text, message.scope, seconds, history=history, evidence=evidence, agent=agent)
    known = " ".join(item["summary"] for item in evidence)
    if reply and agents.HISTORICAL in known and _LIVE.search(reply.answer):
        return None
    return reply if reply and not _numbers(reply.answer) - _numbers(known) else None


async def unavailable(model):
    """Why a chosen model did not reply, when it is no longer offered."""
    if not model:
        return None
    caps = await pi.request("status")
    if not caps or model in pi.models(caps):
        return None
    return f"{model} isn’t available right now. I haven’t switched models. Choose another one and send this again."


def failed(model):
    return f"I couldn’t get a usable reply from {model or 'the chat model'}, so this isn’t answered. Please try again in a moment."


# Delegation.

def other_period(skill, text):
    """Whether an existing tool would answer for a period the question did not ask about."""
    name = SPOKEN.get(skill, (None, None))[0]
    stated = agents.periods(text)
    if not stated or name not in ("breadth", "headlines", "brief"):
        return False
    return not any(re.fullmatch(agents.COVERS[name][0], period) for period in stated)


async def _native(message, reply, history, ask, started):
    """Two batches at most, three public reads total. No background or private tools."""
    checks, seen = [], set()
    plan = reply
    answer = None
    for batch in range(2):
        seen.update(plan.reads)
        deadline = READS_BY if not batch else NOTE_BY
        checks.extend(await asyncio.gather(*(
            agents.run(name, ask, _left(deadline, deadline, started), periods_requested=plan.periods) for name in plan.reads
        )))
        found = [c for c in checks if isinstance(c, agents.Finding)]
        if not found:
            break
        facts = [dict(agent=agents.PUBLIC[c.name], summary=c.digest) for c in found]
        remaining = [n for n in agents.PUBLIC if n not in seen] if not batch and len(seen) < MAX_AGENTS else []
        candidate = await converse(
            message.text, message.scope, _left(FINAL, DONE_BY, started),
            history=history, evidence=facts, available=remaining,
        )
        if candidate and candidate.reads:
            if candidate.model != reply.model or len(seen) + len(candidate.reads) > MAX_AGENTS:
                break
            plan = candidate
            continue
        known = " ".join(item["summary"] for item in facts)
        if (candidate and candidate.model == reply.model and not _numbers(candidate.answer) - _numbers(known)
                and not (agents.HISTORICAL in known and _LIVE.search(candidate.answer))):
            answer = candidate.answer
        break
    missing = [f"{agents.TITLES[c.name]} unavailable. {c.reason}" for c in checks if isinstance(c, agents.Missing)]
    turn = dict(skill="conversation", agents=list(dict.fromkeys(agents.PUBLIC[c.name] for c in checks)), model=reply.model)
    if found:
        turn["card"] = agents.merge(found)
        if not answer:
            turn["card"]["warnings"].append("No usable model interpretation. Showing verified results.")
    verified = [answer] if answer else [f"{c.title}: {c.summary}" for c in found]
    return dict(turn, answer="\n\n".join([*verified, *missing]))


async def delegate(message, reply, history, deps, factory, owner, started):
    """Run each specialist's own checks once, let each read its own evidence, then answer from all of it."""
    ask = agents.Ask(message.text, message.scope, deps, factory, owner)
    if reply.reads:
        return await _native(message, reply, history, ask, started)
    plan = {slug: agents.choose(slug, ask) for slug in reply.agents if slug in agents.ALLOWED}
    names = list(dict.fromkeys(name for reads in plan.values() for name in reads))
    results = await asyncio.gather(
        *(agents.run(name, ask, _left(READS_BY, READS_BY, started)) for name in names)
    )
    checks = dict(zip(names, results))

    evidence, notes, missing = [], [], []
    for slug, reads in plan.items():
        own = [checks[name] for name in reads if isinstance(checks[name], agents.Finding)]
        if own:
            share = agents.MAX_DIGEST // len(own)
            evidence.append(dict(agent=slug, summary="\n".join(item.digest[:share] for item in own)))
        # A check for another period is only worth a mention when nothing else answered.
        missing += [
            item for item in (checks[name] for name in reads)
            if isinstance(item, agents.Missing) and not (own and item.period)
        ]
    missing = list(dict.fromkeys(missing))
    notes += [f"{agents.TITLES[item.name]} unavailable. {item.reason}" for item in missing]
    handed = [slug for slug in reply.agents if slug in agents.HANDOFF]
    notes += [f"{agents.NAMES[slug]}: {agents.HANDOFF[slug]}" for slug in handed]

    turn = dict(skill="conversation", agents=list(reply.agents), model=reply.model)
    if len(handed) == 1:
        turn["open"] = {"strategy": "strategies", "automation": "updates"}.get(handed[0], "tools")
    found = [item for item in results if isinstance(item, agents.Finding)]
    if not found:
        if missing and not handed and all(item.period for item in missing):
            options = "; ".join(agents.COVERS[item.name][1] for item in missing)
            answer = f"I don’t have a verified check for “{missing[0].period}”. I can use {options}. Which should I check?"
            return dict(turn, answer=answer)
        return dict(turn, answer="\n\n".join(notes))

    card = agents.merge(found)
    if len(evidence) > 1:
        readings = await asyncio.gather(*(
            _interpret(message, _left(NOTE, NOTE_BY, started), [item], agent=item["agent"]) for item in evidence
        ))
        sent = [
            dict(item, summary=item["summary"] + (f"\nSpecialist reading: {note.answer[:500]}" if note else ""))
            for item, note in zip(evidence, readings)
        ]
        final = await _interpret(message, _left(FINAL, DONE_BY, started), sent, history=history)
    else:
        final = await _interpret(
            message, _left(FINAL, DONE_BY, started), evidence, history=history, agent=evidence[0]["agent"]
        )
    if final:
        answer = final.answer
    else:
        answer = "\n\n".join(f"{item.title}: {item.summary}" for item in found)
        card["warnings"] = [*card["warnings"], "No usable model interpretation. The figures do not depend on it."]
    return dict(turn, answer="\n\n".join([answer, *notes]), card=card)


async def speak(message, result, history, started):
    """Put one existing tool's verified answer into words. None keeps the tool's own summary."""
    name, title = SPOKEN.get(result.get("skill"), (None, None))
    card = result.get("card")
    # Wording about saving or following a check must stay exact.
    if not name or not card or re.search(r"\bNothing (?:is|was)\b", result["answer"]):
        return None
    if name in ("breadth", "headlines"):
        title = card["title"]  # built from the scope alone
    facts = agents.digest(name, card, result["answer"], title)
    if not facts:
        return None
    slug = result["agents"][0]
    reply = await _interpret(
        message, _left(FINAL, DONE_BY, started), [dict(agent=slug, summary=facts)], history=history, agent=slug
    )
    return dict(answer=reply.answer, model=reply.model) if reply else None

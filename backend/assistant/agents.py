"""Specialist agents. Each has a fixed list of read-only public checks, chosen here and never by a model.

Private work (strategy, portfolio, journal) and saved rules are handed to local panels. See local_tools.
"""

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import re
from typing import Any

from backend.assistant import analysis, briefs, evidence, explanation, investigation, newsy, store, watches
from backend.assistant import price_history
from backend.market import movers
from backend.market.market_hours import IST

NAMES = dict(
    market="Market", news="News", options="Options", screener="Screener", research="Research",
    strategy="Strategy", portfolio="Portfolio", journal="Journal", automation="Automation",
)
ALLOWED = {
    "market": ("breadth", "movement", "events"),
    "news": ("headlines", "events"),
    "options": ("straddle",),
    "screener": ("movement", "technicals"),
    "research": ("company", "brief"),
}
# Public reads allowed to Pi. Ownership here also labels evidence for the response.
PUBLIC = {name: slug for slug, names in ALLOWED.items() for name in names}
PUBLIC.update(movement="market", market_candles="research", market_returns="research")
HANDOFF = {
    "strategy": "saved setups stay in this app. Nothing was read here.",
    "portfolio": "holdings and positions stay in this app. Nothing was read here.",
    "journal": "trade records stay in this app. Nothing was read here.",
    "automation": "saved checks are managed inside this app. Nothing was created or changed.",
}
TITLES = dict(
    breadth="Market breadth", movement="NIFTY 50 over the last 60 minutes", technicals="NIFTY 50 daily technicals",
    headlines="Headlines", events="India events", straddle="NIFTY options", company="Company research",
    brief="NIFTY 50 close", market_candles="Historical prices", market_returns="Period returns",
)
# The periods each check answers for, and how to say it. Anything else is asked about, never substituted.
COVERS = {
    "market_candles": (r".*", "the requested historical bars"),
    "market_returns": (r".*", "the requested return periods"),
    "breadth": (r"today|this session|1 ?d(?:ay)?", "the change since the previous close"),
    "movement": (
        r"(?:(?:last|past|previous) )?(?:(?:1 ?)?(?:h|hr|hour)|60 ?(?:m|mins?|minutes?))",
        "the last 60 completed minutes",
    ),
    "technicals": (r"today|(?:last|previous) (?:session|day)", "EMA 8/16/50 and RSI 14 on completed daily closes"),
    "headlines": (r"today|(?:(?:last|past) )?(?:24 ?(?:h|hrs?|hours?)|(?:1 ?)?day)", "headlines from the last 24 hours"),
    "events": (r"today|tomorrow|next 2 days", "India events for the next two days"),
    "straddle": (r"today|this session", "the latest archived NIFTY option pair"),
    "company": (
        r"today|(?:last|previous) (?:session|day)|(?:this|last|previous) quarter|20 ?(?:days?|sessions?)",
        "the latest close, quarter and 24-hour headlines",
    ),
    "brief": (r"today|(?:last|previous) (?:session|day)", "the last completed close"),
}
_UNIT = r"(?:m|mins?|minutes?|h|hrs?|hours?|d|days?|sessions?|weeks?|months?|quarters?|years?)"
_COUNT = r"(?:\d+|few|couple of|two|three|four|five|ten|fifteen|thirty|half(?: an)?)"
PERIOD = re.compile(
    rf"\b(?:(?:last|past|previous|this|next|coming)[ -](?:{_COUNT}[ -]?)?{_UNIT}|\d+[ -]?{_UNIT}"
    r"|today|yesterday|tomorrow|ytd|year to date"
    r"|since (?:the )?(?:open|morning|budget|election|\d+\w*|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*)"
    r"|(?:last |next )?(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b",
    re.I,
)
_EVENTS = r"\b(?:events?|calendar|rbi|policy|inflation|cpi|gdp|macro\w*|econom\w*|releases?|budget)\b"
_TECHNICAL = r"\b(?:rsi|emas?|technicals?|trend\w*|averages?|oversold|overbought|daily)\b"
_MOVING = r"\b(?:mov\w+|gain\w*|los(?:ers?|ing|t)|hour|intraday|volatil\w*|contribut\w*|drag\w*|ris\w+|fall\w*)\b"
_OTHER_INDEX = r"\b(?:sensex|fin ?nifty|mid ?caps?|small ?caps?|nasdaq|dow jones|s&p)\b"
# Capitals that are not NSE symbols.
_CAPS = set("""
    NIFTY NIFTY50 NIFTY-50 BANKNIFTY BANK NSE BSE MCX RSI EMA EMAS SMA MACD VWAP VIX RBI SEBI GDP CPI WPI PMI IPO ETF ETFS FII FIIS DII DIIS
    INR USD USA FED IST ATM OTM ITM PCR EPS ROE ROCE PAT EBITDA YOY QOQ AND NOT THE FOR WHY HOW WHAT PLEASE OHLC OHLCV
""".split())
_FACTS = {"breadth": "breadth", "movement": "analysis", "technicals": "analysis"}
MAX_DIGEST = 1500
HISTORICAL = (
    "Historical snapshot. State the exact date and source. "
    "Avoid relative terms such as latest, currently, today or right now."
)


class Gap(Exception):
    """A plain reason a check cannot answer. Safe to show."""


@dataclass(frozen=True)
class Ask:
    text: str
    scope: str
    deps: Any
    factory: Any
    owner: str


@dataclass(frozen=True)
class Finding:
    name: str
    title: str
    card: dict
    summary: str
    digest: str


@dataclass(frozen=True)
class Missing:
    name: str
    reason: str
    period: str | None = None  # set when the question asks for a period this check does not cover


def periods(text):
    return [" ".join(m[0].lower().replace("-", " ").split()) for m in PERIOD.finditer(text)]


def mentioned(text):
    """NSE symbols named in the question. The reads verify them."""
    found = []
    for symbol, names in newsy.ALIASES.items():
        words = "|".join(re.escape(word) for word in (symbol, *names))
        # Lower-case "reliance" and "lt" are ordinary words.
        if any(m[0] not in ("reliance", "lt") for m in re.finditer(rf"(?<!\w)(?:{words})(?!\w)", text, re.I)):
            found.append(symbol)
    if text != text.upper():
        known = _CAPS | {name.upper() for names in newsy.ALIASES.values() for name in names}
        found += [w for w in re.findall(r"(?<![\w&])[A-Z][A-Z0-9&-]{2,19}(?![\w&])", text) if w not in known]
    return list(dict.fromkeys(found))


def scope_gap(text):
    if re.search(r"\bnifty[ -]?(?:(?!50\b)\d+|next\s*\d+|midcap\w*|smallcap\w*)\b", text, re.I):
        if re.search(r"\b(?:ema|sma|rsi|cross(?:es|ing|over)?)\b", text, re.I):
            return ("Chat can’t scan that index for a technical rule. The scan needs a verified universe and "
                    "consecutive completed candles for its members. In Screeners, select the matching universe "
                    "if available and review the rule there. I haven’t run or saved a scan.")
        return "I need verified members and prices for that index. Breadth covers NIFTY 50 and Bank Nifty only."
    if re.search(r"\bnifty (?:it|pharma|auto|metal|energy|fmcg|fin service|psu|realty|financial)\b", text, re.I):
        return ("I need the constituents of that sector index. To check a subset of NIFTY 50 instead, "
                "name it explicitly, for example ‘NIFTY 50 IT stocks’.")
    if re.search(r"\b(?:iv|implied volatility)[ -]?(?:rank|percentile)\b", text, re.I):
        return ("I can’t verify IV rank or percentile. It needs a comparable history for the same "
                "instrument and expiry convention. A single archived IV reading can’t supply that history.")
    if re.search(r"\b(?:pcr|put[ /-]call ratio|max pain)\b", text, re.I):
        return ("Chat needs a complete option chain for the requested expiry to calculate that. "
                "The archived ATM window covers only nearby strikes.")
    if re.search(r"\bstrangles?\b", text, re.I):
        return ("The archived options check covers same-strike straddles only. A strangle requires separate "
                "call and put strikes, the expiry, a time window and matching quotes for both legs.")


def _index(ask):
    text = ask.text.lower()
    if reason := scope_gap(ask.text):
        raise Gap(reason)
    rest = re.sub(r"\b(?:bank ?nifty|nifty bank)\b", " ", text)
    if re.search(r"\bnifty(?:50)?\b", rest):
        return "NIFTY"
    if rest != text:
        return "BANKNIFTY"
    if re.search(_OTHER_INDEX, text):
        raise Gap("Only NIFTY 50 and BANKNIFTY are covered.")
    if ask.scope in watches.INDICES:
        return ask.scope
    if re.search(r"\b(?:markets?|index|indices|breadth|sentiment)\b", text):
        return "NIFTY"
    raise Gap("Name NIFTY or BANKNIFTY for a market check.")


def _symbols(ask):
    found = mentioned(ask.text)
    if found or ask.scope in watches.INDICES or re.search(r"\b(?:bank ?)?nifty\b", ask.text, re.I):
        return found
    return [ask.scope]


def choose(slug, ask):
    """Which of an agent's own checks this question needs."""
    technical, moving = (bool(re.search(p, ask.text, re.I)) for p in (_TECHNICAL, _MOVING))
    company = bool(_symbols(ask))
    if slug == "market":
        try:
            movement = _index(ask) == "NIFTY"
        except Gap:
            movement = False
    else:
        movement = moving or not technical
    needed = dict(
        events=bool(re.search(_EVENTS, ask.text, re.I)),
        movement=movement,
        technicals=technical or not moving,
        company=company,
        brief=not company,
    )
    return [name for name in ALLOWED[slug] if needed.get(name, True)]


async def _breadth(ask):
    scope = _index(ask)
    data = await movers.get_movers(ask.deps, watches.INDICES[scope][0])
    card = evidence.breadth_card(scope, data.to_envelope())
    return card, card.pop("summary")


async def _screen(ask, kind):
    if _index(ask) != "NIFTY":
        raise Gap("This check covers NIFTY 50 only.")
    recipe = analysis.validate(dict(kind="analysis", analysis=kind))
    sample = await analysis.evaluate(ask.factory, recipe, store.now(), interactive=True)
    if not sample.get("card"):
        raise Gap(sample.get("summary") or "No verified result.")
    return sample["card"], sample["summary"]


async def _movement(ask):
    return await _screen(ask, "movement")


async def _technicals(ask):
    text = ask.text.lower()
    stated = re.findall(r"\b(emas?|rsi)[ -]?(\d+)", text)
    if any(int(n) not in ((14,) if name == "rsi" else (8, 16, 50)) for name, n in stated) or re.search(
        r"\b(?:macd|vwap|sma|adx|bollinger|supertrend)\b", text
    ):
        raise Gap("Daily technicals here use EMA 8/16/50 and RSI 14 only.")
    return await _screen(ask, "technicals")


async def screen_news(members):
    now = store.now()
    items = await newsy.member_headlines(members, now, with_symbols=True)
    return _news_card(items, f"{len(members)} screened stocks", now)


async def _headlines(ask):
    now, symbols = store.now(), _symbols(ask)
    if len(symbols) == 1:
        items, about = await newsy.fetch_news(symbols[0]), symbols[0]
    else:
        about = ", ".join(symbols[:5])
        if not symbols:
            name = watches.INDICES[_index(ask)][0]
            members, _ = await ask.deps.constituents(movers.SOURCE_LISTS[name])
            symbols, about = [row["tradingsymbol"] for row in members], f"{name} members"
            if not symbols:
                raise Gap("The index members could not be read.")
        items = await newsy.member_headlines(symbols if about.endswith("members") else symbols[:5], now, with_symbols=True)
    return _news_card(items, about, now)


def _news_card(items, about, now):
    rows = [
        dict(
            label=" · ".join(filter(None, [
                f"{datetime.fromisoformat(item['published_at']).astimezone(IST):%d %b %H:%M} IST",
                ", ".join(item.get("symbols", [])),
            ])),
            value=item["title"],
            url=item["url"],
        )
        for item in items
    ]
    count = "1 matching headline" if len(rows) == 1 else f"{len(rows) or 'No'} matching headlines"
    summary = f"{count} for {about} in a limited 24-hour sample. No other company was checked."
    return dict(
        title=f"{about} news",
        source="Newsy",
        as_of=now.isoformat(),
        rows=rows,
        warnings=["Limited headline sample. Verify each claim against the original source."],
    ), summary


async def _events(ask):
    from backend.assistant import specialists

    now = store.now()
    rows, warnings = await specialists.events(now)
    if not rows and any("unavailable" in warning.lower() for warning in warnings):
        raise Gap("The India calendar could not be read.")
    summary = f"{len(rows) - 1} upcoming India events listed." if rows else "No upcoming India events listed."
    return dict(
        title=TITLES["events"], source="India economic calendar", as_of=now.isoformat(), rows=rows, warnings=warnings
    ), summary


async def _straddle(ask):
    from backend.assistant import derivatives

    text = re.sub(r"\bnifty ?50\b", "nifty", ask.text.lower())
    if re.search(r"\bbank ?nifty\b", text) or ask.scope != "NIFTY" and not re.search(r"\bnifty\b", text):
        raise Gap("Only the archived NIFTY option chain is available.")
    if re.search(r"\d{4}", text):
        raise Gap("For an exact pair, ask “NIFTY straddle YYYY-MM-DD STRIKE”. No other pair is substituted.")
    result = await derivatives.analyze(ask.factory, ask.owner, {}, store.now())
    if result["metrics"]["premium"] is None:
        raise Gap("No current NIFTY option pair is archived.")
    return result["card"], result["summary"]


async def _company(ask):
    from backend.assistant import specialists

    symbols = _symbols(ask)
    if len(symbols) != 1:
        raise Gap(f"One company at a time. Which first: {', '.join(symbols[:5])}?")
    # The company report reads public tables and feeds only.
    result = await specialists.analyze(ask.factory, ask.owner, dict(kind="company", symbol=symbols[0]), store.now())
    if not result["card"]["rows"]:
        raise Gap(f"No verified data for {symbols[0]}.")
    return result["card"], result["summary"]


async def _brief(ask):
    if not re.search(r"\b(?:nifty|markets?|index|stocks|close|checklist)\b", ask.text, re.I):
        raise Gap("Which company? Select it or include its NSE symbol.")
    if _index(ask) != "NIFTY":
        raise Gap("The close report covers NIFTY 50 only.")
    now = store.now()
    try:
        report = await asyncio.to_thread(briefs.calculate, ask.factory, now)
    except ValueError:
        raise Gap("No verified close report yet.") from None
    summary = briefs.summary(report)
    return dict(
        title=TITLES["brief"], source="NSE · Screener", as_of=now.isoformat(),
        rows=[dict(label=f"Close {report['as_of']}", value=summary)], warnings=[],
    ), summary


def _instruments(ask):
    symbols = mentioned(ask.text)
    text = ask.text.lower()
    bank = re.search(r"\b(?:bank ?nifty|nifty bank)\b", text)
    if bank:
        symbols.append("NIFTY BANK")
        text = text.replace(bank[0], " ")
    if re.search(r"\bnifty(?:[ -]?50)?\b", text):
        symbols.append("NIFTY 50")
    if not symbols and ask.scope not in watches.INDICES:
        symbols.append(ask.scope)
    if not 1 <= len(symbols) <= 3:
        raise Gap("Name one to three NSE tickers, for example INFY and TCS.")
    return symbols


async def _returns(ask, periods_requested):
    try:
        return await price_history.period_returns(ask.deps, _instruments(ask), ask.text, periods_requested, ask.factory)
    except price_history.Unavailable as exc:
        raise Gap(str(exc)) from None


async def _history(ask):
    try:
        return await price_history.report(ask.deps, _instruments(ask), ask.text, store.now(), ask.factory)
    except ValueError as exc:
        raise Gap(str(exc)) from None


READS = dict(
    market_candles=_history, market_returns=_returns,
    breadth=_breadth, movement=_movement, technicals=_technicals, headlines=_headlines,
    events=_events, straddle=_straddle, company=_company, brief=_brief,
)


def digest(name, card, summary, title=None):
    """The public evidence a model may see. Screens send checked facts, never a title or a formula column."""
    cutoff = analysis._cutoff(card)
    if name == "market_returns" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", card.get("as_of") or ""):
        cutoff = f"the {card['as_of']} close IST"
    parts = [f"{title or TITLES[name]}. " + (f"As of {cutoff}." if cutoff else "Time not known.")]
    stamp = evidence._parse_iso(card.get("as_of"))
    if explanation._stale(card) or (stamp and stamp.astimezone(IST).date() < store.now().astimezone(IST).date()):
        parts.append(HISTORICAL)
    if name in _FACTS:
        facts = explanation.facts(dict(skill=_FACTS[name], card=card))
        if not facts:
            return ""
        parts += [text for _, text in facts]
    else:
        # A news summary can depend on a saved preference, so only its public rows are used.
        parts.append(
            "Limited 24-hour headline sample. Claims are unverified and no other company was checked."
            if name == "headlines" else summary
        )
        parts += [f"{row['label']}: {row['value']}" for row in card["rows"][:20]] or ["No rows."]
        if name in ("company", "straddle") and card["warnings"]:
            parts.append("Limits: " + " ".join(card["warnings"][:4]))
    return "\n".join(parts)[:MAX_DIGEST]


async def run(name, ask, seconds, *, periods_requested=()):
    """One check, or the reason it is missing. Never raises for a failed source."""
    if reason := scope_gap(ask.text):
        return Missing(name, reason)
    if name == "straddle" and not re.search(r"\b(?:straddles?|atm|at[ -]the[ -]money)\b", ask.text, re.I):
        return Missing(name, "I can check an archived NIFTY ATM straddle. Name that pair or supply an expiry and strike.")
    if name != "market_candles" and re.search(price_history.DATE, ask.text):
        return Missing(name, "This check cannot read a specific historical date. I need dated source data for that session.")
    pattern, coverage = COVERS[name]
    stated = periods(ask.text)
    other = [p for p in stated if not re.fullmatch(pattern, p)]
    if other and len(other) == len(stated):
        return Missing(name, f"It covers {coverage}, not “{other[0]}”.", other[0])
    try:
        async with asyncio.timeout(max(seconds, 0)):
            if name == "market_returns":
                card, summary = await READS[name](ask, periods_requested)
            else:
                card, summary = await READS[name](ask)
        if other:
            note = f"“{other[0]}” was not checked here. This covers {coverage}."
            card, summary = dict(card, warnings=[*card["warnings"], note]), f"{summary} {note}"
        title = card["title"] if name in ("breadth", "headlines", "market_candles") else TITLES[name]
        sent = digest(name, card, summary, title)
        if not sent:
            return Missing(name, "It has no usable figures.")
        if other:
            sent = f"{note}\n{sent}"[:MAX_DIGEST]
        return Finding(name, title, card, summary, sent)
    except Gap as exc:
        return Missing(name, str(exc))
    except TimeoutError:
        return Missing(name, "It did not finish in time. Retry with a smaller range or fewer symbols.")
    except Exception:  # One failed source must not lose the others.
        return Missing(name, "The source could not be read. Retry when the feed is available.")


def merge(findings):
    """One evidence card. A single check keeps its own card unchanged."""
    if len(findings) == 1:
        return deepcopy(findings[0].card)
    rows, warnings, times, table, table_time = [], [], [], None, None
    for item in findings:
        card = item.card
        rows.append(dict(label=item.title, value=analysis._cutoff(card) or "Time not known"))
        rows += card["rows"][:12]
        warnings += [f"{item.title} · {warning}" for warning in card["warnings"]]
        if stamp := evidence._parse_iso(card.get("as_of")):
            times.append(stamp)
        if table is None and (table := investigation._stock_table(item.name, card)):
            table_time = card["as_of"]
    if len(set(times)) > 1:
        warnings.append("Each check shows its own time.")
    result = dict(
        title="Evidence checked",
        source=" · ".join(dict.fromkeys(item.card["source"] for item in findings)),
        as_of=table_time or (min(times).isoformat() if times else None),
        rows=deepcopy(rows),
        warnings=warnings,
    )
    return dict(result, table=table) if table else result

"""One bounded analysis definition for chat, on-demand samples and saved checks."""

import asyncio
from datetime import datetime, timedelta
from functools import reduce
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.assistant import intraday, technicals
from backend.market.market_hours import IST


# Every saveable filter: its screener type, its name, the values it needs and the test they must pass.
# "RSI" and "EMAs" stand for the recipe's own columns. Lower-case names are unrounded cohort values.
FILTERS = {
    "day_up": ("movement", "up versus previous close", ("day_pct",), lambda day: day > 0),
    "day_down": ("movement", "down versus previous close", ("day_pct",), lambda day: day < 0),
    "rising_faster": ("movement", "rising faster", ("Motion",), lambda state: state == "rising faster"),
    "falling_faster": ("movement", "falling faster", ("Motion",), lambda state: state == "falling faster"),
    "reversed_up": ("movement", "reversed up", ("Motion",), lambda state: state == "reversed up"),
    "reversed_down": ("movement", "reversed down", ("Motion",), lambda state: state == "reversed down"),
    "volatility_up": (
        "movement", "more volatile", ("volatility_pct", "prior_volatility_pct"), lambda now, before: now > before
    ),
    "ema_stack": ("technicals", "bullish EMA alignment", ("EMA alignment",), lambda state: state == "Up"),
    "above_emas": ("technicals", "above all EMAs", ("Close", "EMAs"), lambda close, *emas: close > max(emas)),
}
# No stock can pass two from the same group.
EXCLUSIVE = (
    {"day_up", "day_down"},
    {"rising_faster", "falling_faster", "reversed_up", "reversed_down"},
)


def filter_spec(token):
    if token in FILTERS:
        return FILTERS[token]
    if m := re.fullmatch(r"rsi_(gt|lt)_(0|[1-9]\d?|100)", token):
        level = int(m[2])
        if m[1] == "gt":
            return "technicals", f"RSI above {level}", ("RSI",), lambda value: value > level
        return "technicals", f"RSI below {level}", ("RSI",), lambda value: value < level
    raise ValueError("Unknown screener filter.")


class Analysis(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    kind: Literal["analysis"]
    analysis: Literal["movement", "technicals"]
    sector: str | None = Field(
        None, min_length=1, max_length=60, pattern=r"^[\w &./()-]+$"
    )
    windows: list[Annotated[int, Field(ge=1, le=300)]] = Field(
        default=[60], min_length=1, max_length=5
    )
    include_daily: bool = False
    direction: Literal["all", "gainers", "losers"] = "all"
    emas: list[Annotated[int, Field(ge=2, le=200)]] = Field(
        default=[8, 16, 50], min_length=1, max_length=5
    )
    rsi: int = Field(14, ge=2, le=100)
    lookback: int = Field(30, ge=1, le=50)
    formulas: dict[Annotated[str, Field(max_length=32)], str] = Field(
        default_factory=dict, max_length=6
    )
    schedule: Literal["manual", "interval", "morning", "close", "weekly"] = "manual"
    minutes: int = Field(5, ge=5, le=60)
    retention: Literal[0, 7, 30, 90] = 0
    placement: Literal["draft", "mine"] = "draft"
    title: str = Field("", max_length=200)
    consecutive: Literal[1] = 1
    filters: list[str] = Field(default_factory=list, max_length=4)


def validate(values):
    try:
        r = Analysis.model_validate(values)
    except ValidationError as exc:
        field = ".".join(map(str, exc.errors()[0]["loc"]))
        raise ValueError(f"Check {field} in the screener definition.") from None
    if len(set(r.windows)) != len(r.windows) or len(set(r.emas)) != len(r.emas):
        raise ValueError("Use distinct periods.")
    if r.include_daily and r.analysis != "movement":
        raise ValueError("Daily columns can only be added to an intraday screen.")
    chosen = set(r.filters)
    for token in chosen:
        kind = filter_spec(token)[0]
        if not r.include_daily and kind != r.analysis:
            raise ValueError("Choose filters that match the screener type.")
    low = max((int(t[7:]) for t in chosen if t.startswith("rsi_gt_")), default=-1)
    high = min((int(t[7:]) for t in chosen if t.startswith("rsi_lt_")), default=101)
    if (
        len(chosen) != len(r.filters)
        or low >= high or low >= 100 or high <= 0
        or r.direction == "gainers" and chosen & {"falling_faster", "reversed_down"}
        or r.direction == "losers" and chosen & {"rising_faster", "reversed_up"}
        or any(len(chosen & group) > 1 for group in EXCLUSIVE)
        or "ema_stack" in chosen and len(r.emas) < 2
    ):
        raise ValueError("These filters are unknown, repeated or do not fit together in this screener.")
    if r.analysis == "movement":
        if r.schedule not in ("manual", "interval") or r.formulas:
            raise ValueError(
                "Use manual or intraday checks. Formulas require daily technicals."
            )
        label = f"{r.direction if r.direction != 'all' else 'movement'} · " + ", ".join(
            f"{n}m" for n in r.windows
        )
    else:
        if r.schedule == "interval" or r.direction != "all":
            raise ValueError(
                "Daily technicals use completed sessions and include all selected stocks."
            )
        technicals.validate_formulas(
            r.formulas,
            {
                "close",
                "return_pct",
                "points",
                "weight_pct",
                f"rsi{r.rsi}",
                *(f"ema{n}" for n in r.emas),
            },
        )
        label = (
            f"EMA {'/'.join(map(str, r.emas))} · RSI {r.rsi} · {r.lookback} sessions"
        )
    if r.include_daily:
        label += f" · daily EMA {'/'.join(map(str, r.emas))} · RSI {r.rsi}"
    names = [filter_spec(f)[1] for f in r.filters]
    r.title = r.title or " · ".join(filter(None, ["NIFTY 50", r.sector, label, *names]))[:200]
    recipe = r.model_dump()
    if not r.include_daily:
        del recipe["include_daily"]
    if not r.filters:
        # An unfiltered recipe keeps the shape it was always saved in.
        del recipe["filters"]
    return recipe


def select_members(members, sector):
    if not sector:
        return members
    sector = sector.casefold()
    if sector in {"bank", "banks", "banking"} and not any(
        (m.get("sector") or "").casefold() == "bank" for m in members
    ):
        if any(m.get("in_bank") is None for m in members):
            raise ValueError("Dated NIFTY Bank membership unavailable.")
        selected = [m for m in members if m["in_bank"]]
    else:
        aliases = {
            "it": "information technology",
            "tech": "information technology",
            "technology": "information technology",
            "banks": "bank",
            "banking": "bank",
            "fmcg": "fast moving consumer goods",
            "metals": "metals & mining",
            "metal": "metals & mining",
            "telecom": "telecommunication",
            "energy": "oil gas & consumable fuels",
            "health care": "healthcare",
            "financials": "financial services",
            "auto": "automobile and auto components",
        }
        if any(not m.get("sector") for m in members):
            raise ValueError("Sector classification is incomplete for this session.")
        selected = [
            m
            for m in members
            if aliases.get(m["sector"].casefold(), m["sector"].casefold())
            == aliases.get(sector, sector)
        ]
    if not selected:
        raise ValueError("No dated members for that sector. Check the sector name.")
    return selected


def _filtered(recipe, sample):
    """Only the stocks that pass every filter. Without the evidence, refuse rather than show a wider list."""
    card, table = sample["card"], sample["card"]["table"]
    columns, listed = table["columns"], table["rows"]
    members = {m["symbol"]: m for m in sample.get("cohort", [])}
    own = {"RSI": [f"RSI {recipe['rsi']}"], "EMAs": [f"EMA {n}" for n in recipe["emas"]]}
    checks = []
    for token in recipe["filters"]:
        _, label, needs, test = filter_spec(token)
        names = [name for need in needs for name in own.get(need, [need])]
        answers = []
        for row in listed:
            # The first column of a name is the built-in one. A formula may repeat it later.
            known = members.get(row[0], {})
            values = [row[columns.index(name)] if name in columns else known.get(name) for name in names]
            answers.append(None if None in values else bool(test(*values)))
        if answers and set(answers) == {None}:
            raise ValueError(f"The values needed for “{label}” are unavailable, so no list is shown.")
        checks.append(answers)
    verdicts = [False if False in row else None if None in row else True for row in zip(*checks)]
    rows = [row for row, passed in zip(listed, verdicts) if passed]
    labels = [filter_spec(token)[1] for token in recipe["filters"]]
    unknown = verdicts.count(None)
    gap = [f"{unknown} left out of the filtered list because a value is missing."] if unknown else []
    count = f"{len(rows)} of {len(listed)}"
    result = dict(
        sample,
        summary=" ".join(
            [f"{count} stocks match all filters: {', '.join(labels)}.", *gap, f"Before filters: {sample['summary']}"]
        ),
        card=dict(
            card,
            title=reduce(_title, labels, card["title"]),
            rows=[
                dict(label="Matches all filters", value=count),
                *(dict(row, label=f"Before filters · {row['label']}") for row in card["rows"]),
            ],
            warnings=[*card["warnings"], *gap],
            table=dict(table, rows=rows),
        ),
    )
    if "cohort" in sample:
        kept = {row[0] for row in rows}
        result["cohort"] = [m for m in sample["cohort"] if m["symbol"] in kept]
    return result


def _reread_at(sample, daily):
    """Just before the intraday cutoff, when the newest daily close is later than it or not stored yet."""
    try:
        cutoff, closed = (datetime.fromisoformat(s["card"]["as_of"]) for s in (sample, daily))
        if closed > cutoff or daily.get("pending_close"):
            return cutoff - timedelta(microseconds=1)
    except (KeyError, TypeError, ValueError):
        pass  # with_daily refuses a missing or unclear time
    return None


async def evaluate(factory, recipe, now, *, interactive=False):
    def run(at, daily=False):
        with factory() as db:
            if not daily and recipe["analysis"] == "movement":
                return intraday.run(db, recipe, at)
            return technicals.run(db, {k: recipe[k] for k in technicals.DEFAULTS}, at)

    try:
        if interactive and recipe["analysis"] == "movement":
            sample = await intraday.interactive(factory, recipe, now)
        else:
            sample = await asyncio.to_thread(run, now)
        if recipe.get("include_daily"):
            if "card" not in sample:
                return sample
            daily = await asyncio.to_thread(run, now, True)
            if earlier := _reread_at(sample, daily):
                daily = await asyncio.to_thread(run, earlier, True)
            sample = technicals.with_daily(sample, daily)
        # Chat, previews and scheduled checks all pass here, so a saved filter always applies.
        return _filtered(recipe, sample) if recipe.get("filters") else sample
    except ValueError as exc:
        return dict(summary=str(exc), matched=None)


# Follow-ups answered from the last table alone. Every word must fit, so no condition is dropped.
LEAD = (
    r"(?:(?:and|now|so|ok|okay|please) )*(?:which ones|(?:which|what|how many|list|show|show me) "
    r"(?:ones |stocks )?(?:of )?(?:those|these|them|the gainers|the losers))\b"
)
AUX = r"(?:(?:stocks|shares|names|that|are|were|is|have|has|had|been|also|just|still) )*"
NIFTY = r"(?:the )?(?:nifty(?: ?50)?|index)(?: points?)?"
POINTS = r"(?: (?:nifty(?: ?50)?|index))? points?"
FASTER = r"(?:faster|quicker|more quickly)(?: than (?:before|earlier))?"
CHECKS = {
    "reversed up": r"(?:reversed|reversing|turned) (?:up|upwards?|higher)",
    "reversed down": r"(?:reversed|reversing|turned) (?:down|downwards?|lower)",
    "rising faster": rf"(?:rising|gaining|climbing|going up|moving up) {FASTER}",
    "falling faster": rf"(?:falling|losing|dropping|declining|going down|moving down) {FASTER}",
    "more volatile": (
        r"(?:more volatile|(?:rising|increasing|higher) volatility|volatility (?:up|rising|increasing|higher))"
        r"(?: than (?:before|earlier))?"
    ),
    "top positive points": (
        rf"(?:contribut(?:e|ed|ing) (?:the )?most(?: positive)?(?:{POINTS})?|added (?:the )?most{POINTS})(?: to {NIFTY})?"
        rf"|(?:the )?(?:top(?: 5| five)?|biggest|largest) (?:positive )?contributors?(?: to {NIFTY})?"
    ),
    "biggest drags": (
        rf"(?:the )?(?:top(?: 5| five)?|biggest|largest|worst) (?:drags?|negative contributors?)(?: (?:on|to) {NIFTY})?"
        rf"|dragg(?:ed|ing) (?:{NIFTY} )?(?:down )?(?:the )?most|contribut(?:e|ed|ing) (?:the )?most negative points?(?: to {NIFTY})?"
    ),
}
MEANING = {
    "reversed up": "rose after falling in the preceding window",
    "reversed down": "fell after rising in the preceding window",
    "rising faster": "rose more than in the preceding window",
    "falling faster": "fell more than in the preceding window",
}
TOPIC = r"\b(?:revers\w*|turn\w*|faster|quick\w*|slow\w*|accelerat\w*|contribut\w*|points?|drag\w*|most|volatil\w*)\b"
TOP = 5

# A new screen covers the whole index, so it must never stand in for stocks picked from an answer.
GROUP = r"(?:those|these|them|the (?:gainers|losers))"
PICKS = (
    rf"\b(?:from|among|in) {GROUP}\b|\b(?:which|what|how many|any)\b[\w ]{{0,30}}? of {GROUP}\b"
    r"|\bwhich ones\b|\b(?:those|these) (?:gainers|losers|nifty)\b"
)
NAMED = r"\bnifty\b|(?<!those )(?<!these )\b(?:stocks|shares)\b"
GROUP_HELP = (
    "I can’t run a new screen on only the stocks in an earlier answer. "
    "Ask for a new one by name, such as “NIFTY 50 gainers over the last 15 minutes”."
)


def needs_last_group(question, prior):
    """Whether a new screen would replace the stocks this question is about."""
    text = " ".join(question.lower().split())
    if re.search(PICKS, text):
        return True
    # "Nifty 50 tech stocks ... contribution of these stocks" names its own group first.
    if (m := re.search(rf"\bof {GROUP}\b", text)) and "nifty" not in text[: m.start()]:
        return True
    if re.search(NAMED, text):
        return False
    if prior.get("reference"):
        return True  # the last answer was already narrowed
    recipe = prior.get("recipe") or {}
    # Rerunning an unfiltered screen keeps its stocks. Rerunning gainers, losers or filters does not.
    pointed = re.search(r"\b(?:those|these|them|they)\b", text)
    return bool(recipe and pointed) and (recipe.get("direction") != "all" or bool(recipe.get("filters")))


def changes_period(question):
    """“Make that 30 minutes” reruns the screen itself, not the stocks picked from it."""
    text = " ".join(question.lower().split())
    return bool(
        re.match(r"(?:(?:and|now|so|ok|okay|no|please),? )*(?:make|change|set) (?:it|that)\b", text)
        and re.search(r"(?:\b|\d)(?:m|mins?|minutes?|h|hrs?|hours?)\b", text)
        and not re.search(r"\b(?:those|these|them|they|stocks|shares|gainers|losers)\b", text)
    )


def _wrong_group(text, recipe):
    """Refuse to read a mixed list, or losers, as “the gainers”, and the reverse."""
    wrong = set(re.findall(r"\b(gainers|losers)\b", text)) - {(recipe or {}).get("direction")}
    if wrong:
        return dict(answer=f"The last group was not a list of {min(wrong)}. Ask for those first.")
    return None


def _title(title, label):
    """The screen and its last two filters, each once. “…” stands for earlier ones."""
    screen, *filters = title.split(" · ")
    kept = [f for f in filters if f not in (label, "…")]
    earlier = ["…"] if "…" in filters or len(kept) > 1 else []
    return " · ".join([screen, *earlier, *kept[-1:], label])


def _carry(prior, token):
    """`reference` is the screen before any follow-up. `recipe` is the whole rule, only when it can be saved.

    A ranking or an unlisted condition has no token. Its answer has no recipe, so nothing after it can be saved.
    """
    rule = prior.get("recipe")
    carried = dict(reference=prior.get("reference") or rule)
    if rule and token:
        try:
            automatic = validate({**rule, "title": ""})["title"]
            title = rule.get("title", "")
            carried["recipe"] = validate({
                **rule,
                "title": "" if title == automatic else title,
                "filters": list(dict.fromkeys([*rule.get("filters", []), token])),
            })
        except ValueError:
            pass  # opposite or too many filters still answer, but make no rule
    return carried


def _refine_table(question, prior):
    """Filter the last table by its own Motion or Est. points column. Reads no new data."""
    text = " ".join(re.sub(r"[?.!,]", " ", question.lower()).split())
    lead = re.match(LEAD, text)
    if not lead:
        return None
    rest = text[lead.end() :].strip()
    check = next(
        (k for k, p in CHECKS.items() if re.fullmatch(f"{AUX}(?:{p})(?: please)?", rest)),
        None,
    )
    group, card = prior.get("cohort"), prior.get("card")
    if not check:
        # Leave other subjects to the usual handling, but never rerun a near miss as a new screen.
        if group is None or not re.search(TOPIC, rest):
            return None
        return dict(
            answer="I can check the last group for one of these, with no other condition: "
            + ", ".join(CHECKS)
            + "."
        )
    if group is None or not card:
        return dict(
            answer="Ask for intraday gainers or losers in this conversation first."
        )
    recipe = prior.get("recipe") or prior.get("reference")
    if wrong := _wrong_group(lead[0], recipe):
        return wrong
    table = card.get("table") or {}
    columns = table.get("columns") or []
    volatile = check == "more volatile"
    name = "Motion" if check in MEANING else "Volatility %" if volatile else "Est. points"
    if "Stock" not in columns or name not in columns:
        return dict(
            answer=f"The last answer has no {name} column. Ask for the intraday list again."
        )
    stock, col = columns.index("Stock"), columns.index(name)
    members = {m["symbol"]: m for m in group}
    known = [
        r for r in table["rows"] if r[stock] in members and r[col] not in (None, "")
    ]
    if volatile:
        pairs = {s: (m.get("volatility_pct"), m.get("prior_volatility_pct")) for s, m in members.items()}
        known = [r for r in known if None not in pairs[r[stock]]]
    # Motion and points cover the first window only, whatever else the table shows.
    windows = (recipe or {}).get("windows")
    over = f" over {windows[0]} minutes" if windows else ""
    if check in MEANING:
        rows = [r for r in known if r[col] == check]
        answer = f"{len(rows)} of {len(known)} stocks with known motion{over}: {check} ({MEANING[check]})."
    elif volatile:
        rows = [r for r in known if pairs[r[stock]][0] > pairs[r[stock]][1]]
        answer = f"{len(rows)} of {len(known)} stocks with known volatility{over}: more volatile than in the preceding window."
    else:
        sign, side = (-1, "negative") if check == "biggest drags" else (1, "positive")
        ranked = sorted(
            (r for r in known if r[col] * sign > 0),
            key=lambda r: (-r[col] * sign, r[stock]),
        )
        rows = ranked[:TOP]
        answer = (
            f"{check.capitalize()}: showing {len(rows)} of {len(ranked)} stocks with {side} "
            f"estimated points{over}, out of {len(known)} with estimates."
        )
    return dict(
        answer=f"{answer} {name} unavailable for {len(members) - len(known)}. Same cutoff as the last answer.",
        card=dict(
            title=_title(card["title"], check),
            source=card["source"],
            as_of=card["as_of"],
            warnings=card["warnings"],
            rows=[],
            table=dict(table, rows=rows),
        ),
        cohort=[members[r[stock]] for r in rows],
        **_carry(prior, "volatility_up" if volatile else check.replace(" ", "_") if check in MEANING else None),
    )


# Daily technicals. Rankings reuse the two points patterns in CHECKS.
RSI_LEVEL = r"rsi(?: ?(?P<period>\d+))? (?P<side>above|over|below|under) (?P<level>\d+)"
ALL_EMAS = r"(?P<side>above|below) all(?: of)?(?: their| the)? emas"
ALIGNED = r"(?P<side>bullish|bearish)(?:ly)? (?:ema alignment|aligned emas)"
# A near miss names a subject and a comparison. Changing EMA periods or the window is neither.
SUBJECT = r"\b(?:rsi|emas?|averages?|align\w*|points?|contribut\w*|drag\w*)\b"
COMPARED = r"\b(?:above|below|most|align\w*|contributors?|drag\w*|(?:over|under) \d+\b(?! (?:day|session)))"
ALIGNMENT_HELP = (
    "Ask “Which of those have bullish EMA alignment?” or “Which of those have bearish EMA alignment?”. "
    "Both use the last daily table, with no other condition."
)
TECHNICAL_HELP = (
    "I can check the last daily table for one of these, with no other condition: above all their EMAs, "
    "bullish EMA alignment, bearish EMA alignment, RSI above 60, RSI below 40, "
    "contributed the most points, or biggest drags."
)
MIXED_HELP = (
    "I can check the daily columns for one of these, with no other condition: above all their EMAs, "
    "bullish EMA alignment, bearish EMA alignment, RSI above 60, or RSI below 40."
)


def _refine_technicals(question, prior):
    """Filter the last daily columns, alone or beside intraday moves. Reads no new data."""
    recipe = prior.get("recipe") or prior.get("reference") or {}
    card = prior.get("card") or {}
    table = card.get("table")
    text = " ".join(re.sub(r"[?.!,]", " ", question.lower()).split())
    text = re.sub(r"\bdaily (?=(?:rsi|emas?|bullish|bearish)\b)", "", text)
    lead = re.match(LEAD, text)
    # Beside intraday moves, points and day changes belong to the intraday checks.
    mixed = bool(recipe.get("include_daily"))
    if not (mixed or recipe.get("analysis") == "technicals") or not table or not lead:
        return None
    rest = text[lead.end() :].strip()

    def asks(pattern):
        return re.fullmatch(f"{AUX}(?:with )?(?:{pattern})(?: please)?", rest)

    emas = [f"EMA {n}" for n in sorted(recipe["emas"])]
    rsi, points = f"RSI {recipe['rsi']}", f"Points ({recipe['lookback']})"
    sign, token = 0, None
    if not mixed and lead[0].endswith(("gainers", "losers")):
        return dict(answer="The last group was daily technicals, not gainers or losers. Ask about “those”.")
    if m := asks(RSI_LEVEL):
        level, above = int(m["level"]), m["side"] in ("above", "over")
        if m["period"] and int(m["period"]) != recipe["rsi"]:
            return dict(answer=f"The last table has {rsi} only. Ask for another RSI period as a new screen.")
        if not 0 < level < 100:
            return dict(answer="Use an RSI level from 1 to 99.")
        label, needed = f"{rsi} {'above' if above else 'below'} {level}", [rsi]
        token = f"rsi_{'gt' if above else 'lt'}_{level}"

        def passes(value):
            return value > level if above else value < level

    elif m := asks(ALL_EMAS):
        above = m["side"] == "above"
        label, needed = f"close {m['side']} {' and '.join(emas)}", ["Close", *emas]
        token = "above_emas" if above else None

        def passes(close, *averages):
            return close > max(averages) if above else close < min(averages)

    elif m := asks(ALIGNED):
        state, order = ("Up", " > ") if m["side"] == "bullish" else ("Down", " < ")
        label = f"{m['side']} EMA alignment ({order.join(['close', *emas])})"
        needed = ["EMA alignment"]
        token = "ema_stack" if state == "Up" else None

        def passes(value):
            return value == state

    elif mixed:
        if not re.search(r"\b(?:rsi|emas?|averages?|align\w*)\b", rest) or not re.search(COMPARED, rest):
            return None
        return dict(answer=ALIGNMENT_HELP if "align" in rest else MIXED_HELP)

    elif sign := bool(asks(CHECKS["top positive points"])) - bool(asks(CHECKS["biggest drags"])):
        label, needed = "top positive points" if sign > 0 else "biggest drags", [points]

        def passes(value):
            return value * sign > 0

    elif re.search(SUBJECT, rest) and re.search(COMPARED, rest):
        return dict(answer=ALIGNMENT_HELP if "align" in rest else TECHNICAL_HELP)
    else:
        return None

    if mixed and (wrong := _wrong_group(lead[0], recipe)):
        return wrong
    columns, listed = table["columns"], table["rows"]
    key = "Stock" if mixed else "Symbol"
    if missing := [name for name in (key, *needed) if name not in columns]:
        return dict(answer=f"The last table has no {missing[0]} column, so this cannot be checked.")
    stock, members = columns.index(key), {m["symbol"]: m for m in prior.get("cohort") or []}
    if mixed:
        listed = [r for r in listed if r[stock] in members]
    at = [columns.index(name) for name in needed]
    known = [r for r in listed if all(r[i] is not None for i in at)]
    rows = [r for r in known if passes(*(r[i] for i in at))]
    answer = f"{len(rows)} of {len(known)} stocks with known values: {label}."
    if sign:
        found = len(rows)
        rows = sorted(rows, key=lambda r: (-r[at[0]] * sign, r[stock]))[:TOP]
        answer = (
            f"{label.capitalize()}: showing {len(rows)} of {found} stocks with {'positive' if sign > 0 else 'negative'} "
            f"estimated points over {recipe['lookback']} sessions, out of {len(known)} with estimates."
        )
    return dict(
        answer=f"{answer} Unavailable for {len(listed) - len(known)}. "
        f"Same daily close{' and intraday cutoff' if mixed else ''} as the last answer.",
        card=dict(
            card,
            # The answer spells out the EMA order.
            title=_title(card["title"], label.split(" (")[0]),
            rows=[],
            table=dict(table, rows=rows),
        ),
        # Daily rows alone have no intraday or day move to refine, so they get no cohort.
        **(dict(cohort=[members[r[stock]] for r in rows]) if mixed else {}),
        **_carry(prior, token),
    )


def _cutoff(card):
    """“12:15 IST on 24 Dec 2026” from the card's own timestamp, or None when it has no exact time."""
    try:
        stamp = datetime.fromisoformat(card.get("as_of"))
        if stamp.utcoffset() is None:
            return None
        return f"{stamp.astimezone(IST):%H:%M} IST on {intraday._day(stamp)}"
    except (TypeError, ValueError, OverflowError):
        return None


def refine(question, prior):
    """Filter only the immediately preceding answer, with its original cutoff."""
    if not re.search(
        r"\b(those|these|them|which ones|of the (?:gainers|losers))\b", question, re.I
    ):
        return None
    if technical := _refine_technicals(question, prior):
        return technical
    if not re.search(
        r"\b(today|on the day|daily|for the day|yesterday.s close)\b", question, re.I
    ):
        return _refine_table(question, prior)
    down = bool(re.search(r"\b(down|red|below|negative|losing)\b", question, re.I))
    up = bool(re.search(r"\b(up|green|above|positive|gaining)\b", question, re.I))
    words = set(re.findall(r"[a-z]+", question.lower()))
    allowed = set("""which what how many of those these them ones the gainers losers are were
                  still also up down green red above below negative positive losing gaining
                  today daily on for day yesterday s close show me stocks that have been
                  please list names""".split())
    if up == down or words - allowed or re.search(r"\d", question):
        return dict(
            answer="Choose up or down versus the previous close for the last group."
        )
    if "cohort" not in prior or not prior.get("card"):
        return dict(
            answer="Ask for intraday gainers or losers in this conversation first."
        )
    recipe = prior.get("recipe") or prior.get("reference")
    if wrong := _wrong_group(question.lower(), recipe):
        return wrong
    group = prior["cohort"]
    known = [row for row in group if row["day_pct"] is not None]
    rows = [row for row in known if row["day_pct"] * (1 if up else -1) > 0]
    day = "up" if up else "down"
    card = prior["card"]
    table = card.get("table") or {}
    if {"Stock", "Day %", "Motion"} <= set(table.get("columns") or []):
        # Keep the whole table, so the next follow-up can still use its other columns.
        stock, kept = table["columns"].index("Stock"), {row["symbol"] for row in rows}
        table = dict(table, rows=[r for r in table["rows"] if r[stock] in kept])
    else:
        table = dict(
            columns=["Symbol", "Original move %", "Day %"],
            rows=[[row["symbol"], round(row["return_pct"], 3), round(row["day_pct"], 3)] for row in rows],
        )
    # An answer reopened later still describes its own day, so "today" is never echoed back.
    cutoff = _cutoff(card)
    at = f" at {cutoff}" if cutoff else ""
    note = "Same cutoff as the last answer." if cutoff else "The cutoff time of the last answer is not known."
    return dict(
        answer=f"{len(rows)} of {len(known)} priced stocks were {day}{at} versus the previous close. "
        f"{len(group) - len(known)} missing previous closes. {note}",
        card=dict(
            # Copied only when present, so a missing time stays missing.
            **{key: card[key] for key in ("source", "as_of", "warnings") if key in card},
            title=_title(card["title"], f"{day} versus previous close"),
            rows=[],
            table=table,
        ),
        cohort=rows,
        **_carry(prior, f"day_{day}"),
    )

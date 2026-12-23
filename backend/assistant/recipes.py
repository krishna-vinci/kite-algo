"""A small, closed catalog for read-only research. Preview is never activation."""

import asyncio
from datetime import date
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.assistant import briefs, watches
from backend.market import movers
from backend.market.deps import get_market_deps

HELP = (
    "Try a NIFTY 50 report, a ranking by distance from the 40 or 60-session low, "
    "or a green NIFTY alert with a threshold for advancing stocks. Other metrics require a reviewed skill."
)


class Recipe(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["brief", "screen", "divergence"]
    schedule: Literal["manual", "morning", "weekly", "close", "interval"]
    minutes: int = Field(default=5, ge=1, le=120)
    consecutive: int = Field(default=1, ge=1, le=10)
    below: int | None = Field(None, ge=1, le=50)
    banks: bool = False
    profitable: bool = False
    rising: bool = False
    rsi_above: int | None = Field(None, ge=0, le=99)
    sort: Literal["above_low_40d_pct", "above_low_60d_pct"] | None = None
    title: str = Field("", max_length=200)
    request: str = Field("", max_length=300)


SPECIALISTS = {"company", "exposure", "derivatives", "journal"}


def specialist_request(text):
    if not isinstance(text, str) or len(text) > 300:
        return None
    text = " ".join(text.split())
    title = text
    schedule = "manual"
    for ending, cadence in (
        ("every Friday after close", "weekly"),
        ("after close", "close"),
        ("every morning", "morning"),
    ):
        if text.lower().endswith(" " + ending.lower()):
            title = text[: -len(ending) - 1]
            schedule = cadence
            break
    s = title.upper()
    if s == "PORTFOLIO EVENTS":
        fields = dict(kind="exposure")
    elif s in ("PAPER JOURNAL REVIEW", "LIVE JOURNAL REVIEW"):
        fields = dict(kind="journal", mode=s.split()[0].lower())
    elif s.endswith(" COMPANY REPORT"):
        symbol = s.removesuffix(" COMPANY REPORT")
        if symbol in watches.INDICES or not re.fullmatch(watches.SYMBOL, symbol):
            raise ValueError("Choose a single NSE stock.")
        fields = dict(kind="company", symbol=symbol)
    elif match := re.fullmatch(r"NIFTY STRADDLE (\d{4}-\d{2}-\d{2}) ([1-9]\d{0,6})", s):
        date.fromisoformat(match[1])
        fields = dict(kind="derivatives", expiry=match[1], strike=int(match[2]))
    else:
        return None
    return dict(
        **fields, schedule=schedule, title=title, request=text, minutes=5, consecutive=1
    )


def validate(values):
    if isinstance(values, dict) and values.get("kind") == "analysis":
        from backend.assistant import analysis

        return analysis.validate(values)
    if (
        isinstance(values, dict)
        and isinstance(values.get("kind"), str)
        and values["kind"] in SPECIALISTS
    ):
        parsed = specialist_request(values.get("request"))
        if parsed != values:
            raise ValueError("Preview the exact research request again.")
        return parsed
    try:
        r = Recipe.model_validate(values)
    except ValueError:
        raise ValueError("Check the report fields, interval and thresholds.") from None
    if r.kind == "divergence":
        if r.below is None or r.schedule != "interval":
            raise ValueError("Specify a threshold and intraday interval.")
        r.title = f"Green NIFTY 50 with fewer than {r.below} advancing"
    else:
        if r.schedule == "interval" or r.below is not None or r.consecutive != 1:
            raise ValueError(
                "Daily reports use completed sessions. Choose morning, close, Friday or manual."
            )
        r.title = "NIFTY 50 brief"
    if r.kind == "screen":
        if not r.sort:
            raise ValueError("Rank by distance from the 40 or 60-session low?")
        filters = []
        if r.banks:
            filters.append("also in NIFTY Bank")
        if r.profitable:
            filters.append("latest quarter profit > 0")
        if r.rising:
            filters.append("EMA20 rising over 5 sessions")
        if r.rsi_above is not None:
            filters.append(f"RSI14 > {r.rsi_above}")
        period = 40 if r.sort == "above_low_40d_pct" else 60
        r.title = "NIFTY 50 · " + " · ".join(
            [*filters, f"nearest {period}-session low first"]
        )
    elif r.rising or r.profitable or r.banks or r.rsi_above is not None or r.sort:
        raise ValueError("Filters apply to rankings only.")
    # Generate the editable description only from validated fields.
    if r.kind == "divergence":
        r.request = (
            f"Tell me if NIFTY stays green while fewer than {r.below} stocks advance "
            f"for {r.consecutive} consecutive {r.minutes}-minute checks"
        )
    else:
        when = {
            "manual": "",
            "morning": "every morning",
            "weekly": "every Friday after close",
            "close": "after close",
        }[r.schedule]
        query = "NIFTY 50 brief"
        if r.kind == "screen":
            query = " ".join(
                filter(
                    None,
                    [
                        "rank",
                        "profitable" if r.profitable else "",
                        "NIFTY 50",
                        "bank" if r.banks else "",
                        "members",
                        "with rising EMA20" if r.rising else "",
                        f"RSI above {r.rsi_above}" if r.rsi_above is not None else "",
                        f"by distance from {period}-session low",
                    ],
                )
            )
        r.request = f"{query} {when}".strip()
    return r.model_dump()


def parse(text):
    """Accept a bounded vocabulary. Never discard an unknown condition silently."""
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 800:
        raise ValueError(HELP)
    if rule := specialist_request(text):
        return rule
    if re.search(r"-\d|\d[.,]\d", text):
        raise ValueError(HELP)
    s = re.sub(r"[?,. !-]+", " ", text.lower()).strip()
    unsupported = re.search(r"\b(open interest|oi|iv|p/e|pe|vwap|macd|theta)\b", s)
    if unsupported:
        metric = unsupported[1].upper()
        raise ValueError(
            f"{metric} is unavailable in these workflows. Developer task: add a dated {metric} input and test known, stale and missing observations before enabling this filter."
        )
    if not re.search(r"\bnifty\b", s):
        raise ValueError(HELP)
    if re.search(r"\bgreen\b", s):
        pattern = (
            r"(?:tell me if |notify me if |alert me if |when )?nifty(?: 50)? (?:stays|is) green "
            r"(?:while|and|with) (?:fewer than|less than|below) (\d+) (?:stocks |members )?"
            r"(?:advance|advancing)(?: for (\d+|two|three) consecutive)? "
            r"(?:every )?(\d+|five|one|ten) minutes?(?: checks?)?"
        )
        m = re.fullmatch(pattern, s)
        if not m:
            raise ValueError(
                "Use a green NIFTY condition with fewer than N stocks advancing and an interval in minutes."
            )
        numbers = {"one": 1, "two": 2, "three": 3, "five": 5, "ten": 10}
        return validate(
            dict(
                kind="divergence",
                schedule="interval",
                below=int(m[1]),
                consecutive=int(numbers.get(m[2], m[2] or 1)),
                minutes=int(numbers.get(m[3], m[3])),
            )
        )

    def take(pattern):
        nonlocal s
        match = re.search(r"\b(?:" + pattern + r")\b", s)
        if match:
            s = s[: match.start()] + " " + s[match.end() :]
        return match

    if take(r"(?:every |each |on )?fridays?(?: after (?:the )?close)?|weekly"):
        cadence = "weekly"
    elif take(
        r"(?:every |each )?(?:trading (?:day )?)?morning|before (?:the )?open|pre market"
    ):
        cadence = "morning"
    elif take(r"(?:every |each )?(?:day )?after (?:the )?close|at (?:the )?close"):
        cadence = "close"
    else:
        cadence = "manual"
    ranking = take("rank|sort|ranking")
    take(r"nifty(?: 50)?")
    banks = take("bank|banks|banking")
    profitable = take("profitable|positive earnings")
    rising = take("rising ema ?20|ema ?20 rising")
    rsi = take(r"rsi(?: ?14)? (?:above|over|>) (\d+)")
    window = take(r"(40|60) (?:session|day) low")
    brief = take("report|brief|checklist|summary")
    remainder = re.sub(
        r"\b(?:please|send|show|give|me|my|the|a|an|for|and|with|stocks|members|by|distance|from|their|schedule|this|on demand|manual)\b",
        " ",
        s,
    )
    if remainder.strip() or not (ranking or brief or window):
        raise ValueError(HELP)
    return validate(
        dict(
            kind="screen" if ranking or window else "brief",
            schedule=cadence,
            banks=bool(banks),
            profitable=bool(profitable),
            rising=bool(rising),
            rsi_above=int(rsi[1]) if rsi else None,
            sort=f"above_low_{window[1]}d_pct" if window else None,
        )
    )


def screen(report, r):
    rows = []
    unknown = 0
    for row in report["members"]:
        checks = [
            row[key]
            for key, active in (
                ("in_bank", r["banks"]),
                ("profitable", r["profitable"]),
                ("ema20_rising", r["rising"]),
            )
            if active
        ]
        if r["rsi_above"] is not None:
            checks.append(
                None if row["rsi14"] is None else row["rsi14"] > r["rsi_above"]
            )
        if False in checks:
            continue
        if None in checks or row[r["sort"]] is None:
            unknown += 1
            continue
        rows.append(row)
    rows.sort(key=lambda row: (row[r["sort"]], row["symbol"]))
    return {**report, "members": rows, "unknown": unknown}


async def check_condition(deps, r):
    gap = dict(
        summary="No verified observation. Need an open session and all 51 fresh quotes.",
        matched=None,
    )
    data = await briefs.live_breadth(deps)
    if not data:
        return gap
    now, count, green, index_quote, _ = data
    card = dict(
        title="NIFTY 50 · previous close baseline",
        source="Kite",
        as_of=now.isoformat(),
        warnings=[],
        rows=[
            dict(label="Index", value=str(index_quote["last_price"])),
            dict(label="Previous close", value=str(index_quote["ohlc"]["close"])),
            dict(label="Advancing", value=f"{count}/50"),
        ],
    )
    return dict(
        summary=f"NIFTY 50 {'above' if green else 'at or below'} previous close · {count}/50 advancing.",
        matched=bool(green and count < r["below"]),
        card=card,
    )


async def evaluate(factory, owner, recipe, now, *, interactive=False):
    r = validate(recipe)
    if r["kind"] == "analysis":
        from backend.assistant import analysis

        return await analysis.evaluate(factory, r, now, interactive=interactive)
    if r["kind"] in SPECIALISTS:
        from backend.assistant import research

        body = {
            k: r[k] for k in ("kind", "symbol", "expiry", "strike", "mode") if k in r
        }
        if r["kind"] == "journal" and r["schedule"] == "weekly":
            body["period"] = "week"
        return await research.run(factory, owner, body, now)
    if r["kind"] == "divergence":
        try:
            async with asyncio.timeout(15):
                return await check_condition(get_market_deps(), r)
        except (ValueError, TimeoutError, movers.MarketSourceUnavailable):
            return dict(
                summary="Quotes unavailable. Observation skipped.", matched=None
            )
    try:
        report = await asyncio.to_thread(briefs.calculate, factory, now)
    except ValueError:
        return dict(
            summary="No verified close report yet. Check the calendar and dated NIFTY coverage.",
            matched=None,
        )
    if r["kind"] == "screen":
        ranked = screen(report, r)
        return dict(
            summary=f"{r['title']} · {ranked['as_of']} · {len(ranked['members'])} matches, {ranked['unknown']} unknown. Breadth covers the full index.",
            report=ranked,
        )
    card = await briefs.context(report, get_market_deps(), now)
    return dict(summary=briefs.summary(report), report=report, card=card)


def historical(factory, r):
    if r["kind"] != "screen" or r["schedule"] == "morning":
        return None, None
    reports = [
        x
        for x in briefs.recent(factory)
        if r["schedule"] != "weekly" or date.fromisoformat(x["as_of"]).weekday() == 4
    ]
    screens = [screen(x, r) for x in reports if len(x["members"]) == 50]
    complete = [s for s in screens if not s["unknown"]]
    return (sum(bool(s["members"]) for s in complete) if complete else None), len(
        complete
    )


async def preview(factory, owner, body, now):
    if set(body) == {"text"}:
        r = parse(body["text"])
    elif set(body) == {"recipe"}:
        r = validate(body["recipe"])
    else:
        raise ValueError(HELP)
    timing = {
        "morning": "15 minutes before each verified session opens",
        "close": "15 minutes after each verified session closes",
        "weekly": "15 minutes after the Friday close, skipping holidays",
        "manual": "On demand only",
        "interval": f"Every {r['minutes']} minutes from session open, after {r['consecutive']} consecutive matches. Require 51 quotes within 90 seconds. Re-arm after clearing",
    }
    if r.get("expiry") and r["schedule"] != "manual":
        from backend.assistant import workflows

        try:
            if not workflows.next_run(r, now):
                raise ValueError(
                    "No remaining runs for this expiry. Choose another pair."
                )
        except workflows.NoCalendar:
            raise ValueError("No verified calendar for this schedule.") from None
    sample = await evaluate(factory, owner, r, now, interactive=r["schedule"] == "manual")
    if r["kind"] == "analysis":
        import json

        timing["interval"] = (
            f"Poll completed minute candles every {r['minutes']} minutes during verified sessions"
        )
        if r["schedule"] == "interval":
            if r["retention"]:
                timing["interval"] += (
                    ". Enables shared minute capture for the index and all 50 stocks "
                    "(up to 19,125 bars per normal session). Shared bars follow market history retention, "
                    "separate from saved results. A full window needs that many minutes of data"
                )
            else:
                timing["interval"] += ". Scheduled checks use stored bars only. Interactive questions can fetch missing minutes from Kite"
        runs = 375 // r["minutes"] if r["schedule"] == "interval" else 1
        retention = r["retention"]
        estimate = len(json.dumps(sample).encode()) * runs * retention
        timing[r["schedule"]] += (
            f". Keep snapshots for {retention} days (~{estimate / 1024:.0f} KiB of results at this sample size over {runs * retention} runs, excluding DB overhead)"
            if retention and r["schedule"] != "manual"
            else ". No automatic recording"
        ) + ". Uses dated membership"
    matches, sessions = await asyncio.to_thread(historical, factory, r)
    return dict(
        recipe=r,
        sample=sample,
        description=f"{r['title']}. {timing[r['schedule']]}. IST · shown in app. Push follows your Updates settings.",
        historical_matches=matches,
        historical_sessions=sessions,
    )

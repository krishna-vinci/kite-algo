"""In-app alerts. No broker actions, LLM requests or persistent model processes."""

import asyncio
from datetime import datetime, timedelta
import logging
import math
import os
import re
from backend.market.index_membership import EXPECTED_MEMBERS
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.assistant import newsy, store
from backend.market import calendar, movers
from backend.market.market_hours import IST

INDICES = {
    "NIFTY": ("NIFTY 50", EXPECTED_MEMBERS["Nifty50"]),
    "BANKNIFTY": ("NIFTY BANK", EXPECTED_MEMBERS["NiftyBank"]),
}
SYMBOL = r"^[A-Z0-9][A-Z0-9&.-]{0,29}$"
log = logging.getLogger(__name__)


class Watch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    skill: Literal["breadth", "news", "events"]
    scope: str = Field(pattern=SYMBOL)
    below: int | None = None
    results_only: bool = False

    @model_validator(mode="after")
    def check(self):
        if self.skill == "breadth":
            if (
                self.scope not in INDICES
                or self.below is None
                or not 1 <= self.below <= INDICES[self.scope][1]
            ):
                raise ValueError("Choose a valid index threshold")
        elif self.below is not None:
            raise ValueError("Thresholds apply only to breadth")
        if self.skill == "news" and self.scope in INDICES:
            raise ValueError("Choose one stock")
        if self.skill != "news" and self.results_only:
            raise ValueError("Results filter applies only to news")
        if self.skill == "events" and self.scope != "IN":
            raise ValueError("Only Indian economic events supported")
        return self


def enabled():
    return (
        os.getenv("KITE_ASSISTANT_ENABLED") == "1"
        and os.getenv("KITE_ASSISTANT_WATCHES") == "1"
    )


def published(title):
    # Conservative rule for confirmed filters. Jev's label is informational only.
    if re.search(
        r"\b(meeting|to announce|to consider|preview|expected|estimates?|ahead of|likely)\b",
        title,
        re.I,
    ):
        return False
    return bool(
        re.search(r"\b(results?|earnings|profit|loss)\b", title, re.I)
        and re.search(
            r"\b(reports?|reported|announces?|announced|posts?|posted|declared|rose|fell|rises|falls|jumps|drops|up|down)\b",
            title,
            re.I,
        )
    )


def stamp(value):
    when = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return when if when.tzinfo else when.replace(tzinfo=IST)


def fresh_count(rows, quotes, expected, now):
    keys = {"NSE:" + row["tradingsymbol"] for row in rows}
    if len(keys) != expected or len(rows) != expected:
        return None
    advancing = 0
    for key in keys:
        q = quotes.get(key) or {}
        try:
            age = (now - stamp(q["timestamp"])).total_seconds()
            price, prev = float(q["last_price"]), float(q["ohlc"]["close"])
        except (KeyError, TypeError, ValueError):
            return None
        if not 0 <= age <= 90 or not (0 < price < math.inf and 0 < prev < math.inf):
            return None
        advancing += price > prev
    return advancing


def notice(key, summary, source, now, rows, warnings=None):
    return str(key), dict(
        summary=summary,
        card=dict(
            title=summary,
            as_of=now.isoformat(),
            source=source,
            warnings=warnings or [],
            rows=rows,
        ),
    )


async def evaluate(job, deps, now):
    rule = Watch.model_validate(job["rule"])
    scope = rule.scope
    if rule.skill == "breadth":
        if not await deps.is_market_open():
            return "Market closed", []
        name, expected = INDICES[scope]
        rows, warnings = await deps.constituents(movers.SOURCE_LISTS[name])
        if warnings or len(rows) != expected:
            return "Incomplete constituents", []
        quotes = await deps.kite.quote(["NSE:" + s["tradingsymbol"] for s in rows])
        observed = store.now()
        count = fresh_count(rows, quotes, expected, observed)
        if count is None or not await deps.is_market_open():
            return "Missing or stale quotes", []
        if count >= rule.below:
            return "Above or at threshold", []
        summary = f"{name} · {count} of {expected} advancing, below {rule.below}"
        return "Below threshold", [
            notice(
                observed.astimezone(IST).date(),
                summary,
                "Kite",
                observed,
                [dict(label="Baseline", value="Previous close")],
            )
        ]
    if rule.skill == "events":
        result = await calendar.get_calendar(deps, countries="IN")
        if result.stale or result.warnings:
            return "Stale or incomplete calendar", []
        events = []
        for item in result.data:
            if (
                item.get("country") != "IN"
                or not item.get("time_exact")
                or not item.get("time")
            ):
                continue
            when = stamp(item["time"])
            if now < when <= now + timedelta(hours=1):
                summary = f"{item['name']} · {when.astimezone(IST):%H:%M} IST"
                events.append(
                    notice(
                        f"{item.get('id') or item['name']}:{when.isoformat()}",
                        summary,
                        "Biquote",
                        now,
                        [dict(label="Scheduled", value=when.isoformat())],
                    )
                )
        return "Checked calendar", events
    items = await newsy.fetch_news(scope)
    notices = []
    for item in items:
        if not job["last_check"] or stamp(item["published_at"]) <= max(
            job["last_check"], now - timedelta(minutes=15)
        ):
            continue
        if rule.results_only and not published(item["title"]):
            continue
        notices.append(
            notice(
                item["id"],
                f"{scope} · {item['title']}",
                "Newsy",
                now,
                [
                    dict(
                        label=item["published_at"], value=item["title"], url=item["url"]
                    )
                ],
                ["Headline match only. Coverage limited."],
            )
        )
    return ("Limited news coverage" if items else "No matching coverage"), notices


async def run(factory, deps):
    while enabled():
        try:
            job = await asyncio.to_thread(store.claim, factory)
            if not job:
                await asyncio.sleep(10)
                continue
            try:
                async with asyncio.timeout(20):
                    if job["rule"]["skill"] == "strategy":
                        from backend.assistant import strategy_monitor

                        status, notices = await asyncio.to_thread(
                            strategy_monitor.check, factory, job, store.now()
                        )
                    else:
                        status, notices = await evaluate(job, deps, store.now())
            except Exception:
                status, notices = store.UNAVAILABLE, []
            if enabled():
                await asyncio.to_thread(store.record, factory, job, status, notices)
        except Exception as exc:
            log.warning("Assistant check unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(30)

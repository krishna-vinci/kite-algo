"""One bounded analysis definition for chat, on-demand samples and saved checks."""

import asyncio
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.assistant import intraday, technicals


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


def validate(values):
    try:
        r = Analysis.model_validate(values)
    except ValidationError as exc:
        field = ".".join(map(str, exc.errors()[0]["loc"]))
        raise ValueError(f"Check {field} in the screener definition.") from None
    if len(set(r.windows)) != len(r.windows) or len(set(r.emas)) != len(r.emas):
        raise ValueError("Use distinct periods.")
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
    r.title = r.title or " · ".join(filter(None, ["NIFTY 50", r.sector, label]))
    return r.model_dump()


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


async def evaluate(factory, recipe, now, *, interactive=False):
    def run():
        with factory() as db:
            if recipe["analysis"] == "movement":
                return intraday.run(db, recipe, now)
            return technicals.run(db, {k: recipe[k] for k in technicals.DEFAULTS}, now)

    try:
        if interactive and recipe["analysis"] == "movement":
            return await intraday.interactive(factory, recipe, now)
        return await asyncio.to_thread(run)
    except ValueError as exc:
        return dict(summary=str(exc), matched=None)


def refine(question, prior):
    """Filter only the immediately preceding answer, with its original cutoff."""
    if not re.search(
        r"\b(those|these|them|which ones|of the (?:gainers|losers))\b", question, re.I
    ):
        return None
    if not re.search(
        r"\b(today|on the day|daily|for the day|yesterday.s close)\b", question, re.I
    ):
        return None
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
    group = prior["cohort"]
    known = [row for row in group if row["day_pct"] is not None]
    rows = [row for row in known if row["day_pct"] * (1 if up else -1) > 0]
    day = "up" if up else "down"
    card = prior["card"]
    return dict(
        answer=f"{len(rows)} of {len(known)} priced stocks were {day} on the day. {len(group) - len(known)} missing previous closes.",
        card=dict(
            title=f"Original group · {day} versus previous close",
            source=card["source"],
            as_of=card["as_of"],
            warnings=card["warnings"],
            rows=[],
            table=dict(
                columns=["Symbol", "Original move %", "Day %"],
                rows=[
                    [
                        row["symbol"],
                        round(row["return_pct"], 3),
                        round(row["day_pct"], 3),
                    ]
                    for row in rows
                ],
            ),
        ),
        cohort=rows,
        reference=prior.get("recipe") or prior.get("reference"),
    )

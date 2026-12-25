"""Read-only NIFTY straddle research on the bounded public chain archive."""

import asyncio
from datetime import date, timedelta
from math import isfinite
from statistics import median

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text

from backend.market.market_hours import IST
from backend.assistant.observations import _age, valid_oi


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    expiry: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    strike: float | None = Field(None, gt=0)
    stop: float | None = Field(None, gt=0)
    invalidation: float | None = Field(None, gt=0)

    @model_validator(mode="after")
    def pair(self):
        if (self.expiry is None) != (self.strike is None):
            raise ValueError("Select expiry and strike together")
        if self.expiry:
            date.fromisoformat(self.expiry)
        return self


def _load(factory, now):
    with factory() as db:
        # Include the newest gap to avoid silently selecting an older good quote.
        latest = db.scalar(
            text("""
            SELECT slot FROM assistant_option_samples
            WHERE observed_at <= :now ORDER BY slot DESC LIMIT 1
        """),
            dict(now=now),
        )
        if latest is None:
            return [], []
        latest = latest.astimezone(IST)
        start = latest.replace(hour=0, minute=0, second=0, microsecond=0)
        rows = db.execute(
            text("""
            SELECT slot, observed_at, payload FROM assistant_option_samples
            WHERE observed_at <= :now AND slot BETWEEN :cutoff AND :latest
              AND (slot >= :start OR (slot AT TIME ZONE 'Asia/Kolkata')::time = :clock)
            ORDER BY slot
        """),
            dict(
                now=now,
                latest=latest,
                start=start,
                cutoff=start - timedelta(days=120),
                clock=latest.time(),
            ),
        ).all()
    return [r for r in rows if r.slot >= start], [r for r in rows if r.slot < start]


def _chain(row):
    _, observed, sample = row
    # Do not surface position-specific pins outside the shared ATM window.
    atm = sample.get("atm")
    if not atm or sample.get("status") not in ("partial", "ok"):
        return {}
    return {
        (leg["strike"], leg["side"]): leg
        for leg in sample["legs"]
        if leg["expiry"] == sample["expiry"]
        and leg.get("source") != "pinned_tick"
        and leg.get("in_window", True)
        and abs(leg["strike"] - atm) <= 250
        and 0 <= _age(observed, leg.get("updated_at")) <= 90
    }


def _pair(chain, strike):
    call, put = chain.get((strike, "CE")), chain.get((strike, "PE"))
    return (call, put) if call and put else ()


def _iv(leg):
    if leg and leg.get("iv_source") == "per_strike":
        value = leg.get("iv")
        if type(value) in (int, float) and value > 0 and isfinite(value):
            return 100 * value


def _display(v):
    return f"{v:,.2f}" if v is not None else "Unavailable"


def _leg_details(pair, chain, strike, metrics, rows, warnings):
    spreads = []
    changes = []
    for leg in pair:
        oi, base = valid_oi(leg.get("oi")), valid_oi(leg.get("oi_first_seen"))
        change = oi - base if oi is not None and base is not None else None
        if change is not None:
            changes.append(change)
        book = leg.get("book") or {}
        bid, ask = book.get("bid"), book.get("ask")
        if bid and ask and 0 < bid <= ask:
            spreads.append(ask - bid)
        rows.append(
            dict(
                label=leg["symbol"],
                value=f"LTP {_display(leg['ltp'])} · OI {_display(oi)} · change from first seen in sampled session {_display(change)}",
            )
        )
    if len(changes) == 2:
        metrics["oi_change"] = sum(changes)
    else:
        warnings.append(
            "Incomplete OI or first-seen baseline. No previous-close OI assumed."
        )
    if len(spreads) == 2:
        metrics["spread"] = sum(spreads)
    if all(leg.get("theta") is not None and _iv(leg) is not None for leg in pair):
        metrics["theta"] = sum(leg["theta"] for leg in pair)
    # Kite-algo uses a shared sigma per strike, so CE minus PE at one strike
    # would mechanically be zero. Compare equidistant OTM wings instead.
    metrics["iv"] = _iv(pair[0])
    lower, upper = (
        _iv(chain.get((strike - 50, "PE"))),
        _iv(chain.get((strike + 50, "CE"))),
    )
    if lower is not None and upper is not None:
        metrics["skew"] = round(lower - upper, 4)
    if any(metrics[k] is None for k in ("iv", "theta", "skew", "spread")):
        warnings.append(
            "Incomplete book or per-strike Greeks. Expiry IV fallbacks omitted."
        )
    rows.extend(
        [
            dict(label="Combined bid–ask width", value=_display(metrics["spread"])),
            dict(
                label="Strike IV (%) · long pair theta/day",
                value=f"{_display(metrics['iv'])} · {_display(metrics['theta'])}",
            ),
            dict(
                label="IV skew (pp) · put −50 minus call +50",
                value=_display(metrics["skew"]),
            ),
        ]
    )


def report(today, prior, selection, now):
    slot, observed, last = today[-1] if today else (now, now, {})
    expiry = selection.expiry or last.get("expiry")
    strike = selection.strike or last.get("atm")
    warnings = []
    rows = []
    m = dict.fromkeys(
        (
            "premium",
            "spread",
            "theta",
            "skew",
            "iv",
            "oi_change",
            "range",
            "adverse_excursion",
            "premium_change",
            "median_premium",
        )
    )
    m["comparables"] = 0
    chain = _chain(today[-1]) if today and expiry == last.get("expiry") else {}
    pair = _pair(chain, strike)
    if now - observed > timedelta(minutes=6):
        warnings.append("Stale archive. Prices and OI are historical observations.")
    if last.get("status") == "partial":
        warnings.append("Partial chain coverage.")
    if pair:
        m["premium"] = sum(leg["ltp"] for leg in pair)
        _leg_details(pair, chain, strike, m, rows, warnings)
        # Measure only the public nearest-expiry window, never private position pins.
        usable_iv = sum(_iv(leg) is not None for leg in chain.values())
        usable_oi = sum(valid_oi(leg.get("oi")) is not None for leg in chain.values())
        rows.append(dict(
            label="ATM window · 22 possible legs",
            value=f"{len(chain)} quoted · {usable_iv} with per-strike IV · {usable_oi} with OI",
        ))
        rows.append(dict(label="ATM at observation", value=str(last["atm"])))
        prices = []
        identities = [leg["identity"] for leg in pair]
        for row in today:
            legs = _pair(_chain(row), strike)
            if [leg["identity"] for leg in legs] == identities:
                prices.append((row[1], sum(leg["ltp"] for leg in legs)))
        if len(prices) > 1:
            first, base = prices[0]
            m["premium_change"] = m["premium"] - base
            m["adverse_excursion"] = max(price for _, price in prices) - base
            rows.append(
                dict(
                    label=f"Fixed pair from {first.astimezone(IST):%H:%M} IST · {len(prices)} samples",
                    value=f"Change {_display(m['premium_change'])} · largest rise against a short {_display(m['adverse_excursion'])} pts",
                )
            )
        else:
            warnings.append(
                "Only one observation of this pair. Premium path unavailable."
            )
        if len(prices) != len(today) or slot - today[0][0] != timedelta(
            minutes=5 * (len(today) - 1)
        ):
            warnings.append("Gaps in sampled path. Intrabar extremes are unknown.")
        spots = [r[2]["spot"] for r in today if r[2].get("spot")]
        if len(spots) > 1:
            m["range"] = max(spots) - min(spots)
            rows.append(
                dict(
                    label="Session spot · sampled low to high",
                    value=f"{min(spots):,.2f} to {max(spots):,.2f} · range {_display(m['range'])}",
                )
            )
        clock = slot.astimezone(IST)
        dte = date.fromisoformat(expiry) - clock.date()
        offset = strike - last["atm"]
        matches = []
        for row in prior:
            t = row[0].astimezone(IST)
            sample = row[2]
            if (
                t.date() >= clock.date()
                or t.time() != clock.time()
                or not sample.get("atm")
            ):
                continue
            if date.fromisoformat(sample["expiry"]) - t.date() != dte:
                continue
            old = _pair(_chain(row), sample["atm"] + offset)
            if old:
                matches.append(sum(leg["ltp"] for leg in old))
        m["comparables"] = len(matches)
        if matches:
            m["median_premium"] = median(matches)
            rows.append(
                dict(
                    label="Comparable premium range",
                    value=f"{min(matches):,.2f} to {max(matches):,.2f} pts",
                )
            )
        rows.append(
            dict(
                label=f"{clock:%H:%M} IST · {dte.days} calendar days to expiry · ATM {offset:+g}",
                value=f"{len(matches)} prior sessions over 120 days · median premium {_display(m['median_premium'])}",
            )
        )
        if len(matches) < 5:
            warnings.append("Thin history. Comparisons are descriptive only.")
    else:
        warnings.append(
            "Missing current CE or PE for this exact expiry and strike. No substitution."
        )
    for label, value in (
        ("Recorded spot stop", selection.stop),
        ("Recorded spot invalidation", selection.invalidation),
    ):
        if value is not None:
            rows.append(dict(label=label, value=_display(value)))
    title = (
        f"NIFTY {expiry} · {strike:g} straddle"
        if expiry and strike
        else "NIFTY straddle"
    )
    return dict(
        summary=f"{title} · combined last prices {_display(m['premium'])}. No execution or P&L inferred.",
        card=dict(
            title=title,
            as_of=observed.isoformat(),
            source="Archived five-minute chain · Kite",
            rows=rows,
            warnings=warnings,
        ),
        expiry=expiry,
        strike=strike,
        metrics=m,
    )


async def analyze(factory, owner, body, now):
    from backend.assistant.specialists import events

    selection = Selection.model_validate(body)
    today, prior = await asyncio.to_thread(_load, factory, now)
    result = report(today, prior, selection, now)
    try:
        async with asyncio.timeout(8):
            rows, warnings = await events(now)
    except Exception:
        rows, warnings = [], ["India event calendar unavailable."]
    result["card"]["rows"].extend(rows)
    result["card"]["warnings"].extend(warnings)
    return result

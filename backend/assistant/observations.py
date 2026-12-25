"""Sample only the already running NIFTY session. No broker reads or subscriptions."""

import asyncio
from datetime import datetime, timedelta
import math

from sqlalchemy import text

from backend.market.market_hours import IST
from backend.shared.fastjson import dumps_str
from backend.options.market.session_pins import open_run_legs


def valid_oi(value):
    """Zero is an observation. A missing or malformed quote has no baseline."""
    if type(value) in (int, float) and 0 <= value < math.inf and int(value) == value:
        return int(value)
    return None


def _age(now, value):
    try:
        return (now - datetime.fromisoformat(value)).total_seconds()
    except (TypeError, ValueError):
        return math.inf


def sample(now, snapshot, tokens, symbols, baseline):
    """Keep first observed OI per contract for this session, never prior-close OI."""
    gap = {"status": "gap", "legs": []}
    health = snapshot.get("health") or {}
    age = _age(now, snapshot.get("updated_at"))
    spot_age = health.get("spot_age_sec")
    spot = snapshot.get("spot_ltp")
    if (
        snapshot.get("underlying") != "NIFTY"
        or not 0 <= age <= 30
        or not health.get("spot_live")
        or spot_age is None
        or not 0 <= spot_age <= 30 - age
        or not spot
        or not 0 < spot < math.inf
    ):
        return gap
    chains = snapshot.get("per_expiry") or {}
    today = now.astimezone(IST).date().isoformat()
    nearest = min(
        (d for d in snapshot.get("expiries") or chains if d >= today), default=None
    )
    if not nearest:
        return gap
    atm = (chains.get(nearest) or {}).get("atm_strike")
    legs = []
    covered = 0
    for expiry, chain in chains.items():
        if expiry < today:
            continue
        strikes = sorted(row["strike"] for row in chain.get("rows", []))
        window = set()
        if expiry == nearest and atm in strikes:
            i = strikes.index(atm)
            window = set(strikes[max(0, i - 5) : i + 6])
        for row in chain.get("rows", []):
            for side in ("CE", "PE"):
                quote = row.get(side) or {}
                token, symbol = quote.get("token"), quote.get("tsym")
                in_window = row["strike"] in window
                if (
                    not in_window
                    and token not in tokens
                    and ("NFO", symbol) not in symbols
                ):
                    continue
                if (
                    not token
                    or not symbol
                    or not 0 <= _age(now, quote.get("updated_at")) <= 90
                ):
                    continue
                if not 0 < (quote.get("ltp") or 0) < math.inf:
                    continue
                covered += int(in_window)
                identity = f"{expiry}:{symbol}:{token}"
                fields = (
                    "ltp",
                    "oi",
                    "book",
                    "iv",
                    "iv_source",
                    "theta",
                    "vega",
                    "updated_at",
                    "source",
                )
                leg = {k: quote.get(k) for k in fields}
                leg["oi"] = valid_oi(leg["oi"])
                leg.update(
                    in_window=in_window,
                    expiry=expiry,
                    strike=row["strike"],
                    side=side,
                    token=token,
                    symbol=symbol,
                    identity=identity,
                    oi_first_seen=baseline.get(identity, leg["oi"]),
                )
                legs.append(leg)
    return dict(
        status="ok" if covered == 22 else "partial" if legs else "gap",
        missing_quotes=22 - covered,
        spot=spot,
        spot_age_sec=spot_age + age,
        chain_at=snapshot["updated_at"],
        expiry=nearest,
        atm=atm,
        legs=legs,
    )


def _pinned_wings(db, payload, tracked, latest, baseline, now):
    """Position pins can extend beyond the chain window. Only use their local ticks."""
    missing = tracked.tokens.difference(leg["token"] for leg in payload["legs"])
    if not missing or "spot" not in payload:
        return
    contracts = db.execute(
        text("""
        SELECT m.broker_token, r.tradingsymbol, r.expiry, r.option_type, r.strike
        FROM instrument_broker_mappings m JOIN instrument_catalog_records r USING (instrument_id)
        WHERE m.broker = 'kite' AND m.is_current AND m.broker_token = ANY(:tokens)
          AND r.exchange = 'NFO' AND r.underlying = 'NIFTY' AND r.lifecycle_status = 'active'
          AND r.expiry >= :day AND r.option_type IN ('CE','PE')
    """),
        dict(tokens=list(missing), day=now.date()),
    )
    for token, symbol, expiry, side, strike in contracts:
        tick = latest.get(token) or {}
        stamp, ltp = tick.get("exchange_timestamp"), tick.get("last_price")
        if (
            not isinstance(stamp, datetime)
            or not 0 <= _age(now, stamp.isoformat()) <= 90
            or not 0 < (ltp or 0) < math.inf
        ):
            payload["missing_tracked_quotes"] = (
                payload.get("missing_tracked_quotes", 0) + 1
            )
            continue
        identity = f"{expiry}:{symbol}:{token}"
        payload["legs"].append(
            dict(
                identity=identity,
                expiry=expiry.isoformat(),
                strike=strike,
                side=side,
                symbol=symbol,
                token=token,
                updated_at=stamp.isoformat(),
                ltp=ltp,
                oi=valid_oi(tick.get("oi")),
                oi_first_seen=baseline.get(identity, valid_oi(tick.get("oi"))),
                source="pinned_tick",
            )
        )
    if payload["legs"] and (
        payload["status"] == "gap" or payload.get("missing_tracked_quotes")
    ):
        payload["status"] = "partial"


def _record(now, factory, snapshot, latest):
    day = now.date()
    with factory() as db:
        hours = db.execute(
            text("""
            SELECT opens_at, closes_at FROM exchange_calendar_sessions
            WHERE exchange='NSE' AND segment='CM' AND session_date=:day AND verified
            AND calendar_version=(SELECT max(calendar_version) FROM exchange_calendar_sessions
                WHERE exchange='NSE' AND segment='CM')
        """),
            {"day": day},
        ).first()
        if not hours or not hours[0] or not hours[0] <= now.time() < hours[1]:
            return
        start = datetime.combine(day, hours[0], IST)
        step = timedelta(minutes=5)
        slot = start + ((now - start) // step) * step
        if db.scalar(
            text("SELECT 1 FROM assistant_option_samples WHERE slot=:slot"),
            {"slot": slot},
        ):
            return
        baseline = dict(
            db.execute(
                text("""
            SELECT DISTINCT ON (leg->>'identity') leg->>'identity', leg->'oi'
            FROM assistant_option_samples, jsonb_array_elements(payload->'legs') leg
            WHERE slot >= :start AND slot < :slot
              AND CASE WHEN jsonb_typeof(leg->'oi') = 'number'
                       THEN (leg->>'oi')::numeric >= 0
                        AND (leg->>'oi')::numeric = trunc((leg->>'oi')::numeric)
                       ELSE false END
            ORDER BY leg->>'identity', slot
        """),
                {"start": start, "slot": slot},
            ).all()
        )
    tracked = open_run_legs(factory)
    payload = sample(now, snapshot, tracked.tokens, tracked.symbols, baseline)
    payload["tracked_read_failed"] = tracked.read_failed
    with factory.begin() as db:
        _pinned_wings(db, payload, tracked, latest, baseline, now)
        db.execute(
            text("""
            INSERT INTO assistant_option_samples(slot, observed_at, payload)
            VALUES (:slot, :now, CAST(:payload AS jsonb)) ON CONFLICT DO NOTHING
        """),
            dict(slot=slot, now=now, payload=dumps_str(payload)),
        )


async def tick(now, *, factory, manager):
    """Called by the assistant only. Do not touch, refresh or create a session."""
    session = getattr(manager, "sessions", {}).get("NIFTY")
    snapshot = getattr(session, "snapshot", None) or {}
    latest = getattr(getattr(manager, "market_data", None), "latest_ticks", {})
    await asyncio.to_thread(_record, now.astimezone(IST), factory, snapshot, latest)

"""Bounded, insert-only daily warm-up for index members and their trackers."""

import asyncio
from datetime import date, datetime, timedelta

from sqlalchemy import text

from backend.assistant.candles import IST, expected_slots, inspect_series
from backend.broker_api.instruments.index_ingestion import SUPPORTED_INDEXES
from backend.broker_api.market.exchange_calendar import get_calendar_sessions
from backend.market.index_membership import EXPECTED_MEMBERS


def coverage(engine, day, now, source_lists):
    """One aggregate read. Require the complete same-day roster and verified sessions."""
    trackers = {source: SUPPORTED_INDEXES[source].tracker_name for source in source_lists}
    with engine.connect() as db:
        calendar = get_calendar_sessions(db.connection, exchange="NSE", segment="CM",
                                         from_date=day - timedelta(days=410), to_date=day)
        sessions = [s for s in calendar["sessions"] if s["session_type"] in ("REGULAR", "SPECIAL")]
        slots = expected_slots(sessions[-253:], "day", now)
        if len(slots) != 253 or slots[-1].date() != day:
            raise ValueError("Index warm-up needs 253 final NSE sessions")
        rows = db.execute(text("""
            WITH instruments AS (
                SELECT t.instrument_token, t.tradingsymbol, t.source_list, s.expected_member_count
                FROM kite_ticker_tickers t JOIN index_refresh_state s USING (source_list)
                WHERE t.source_list=ANY(:sources) AND t.exchange='NSE' AND s.complete
                  AND s.expected_member_count=s.actual_member_count
                  AND t.last_refreshed_at=s.last_success_at
                  AND (s.last_success_at AT TIME ZONE 'Asia/Kolkata')::date=:day
                UNION ALL
                SELECT instrument_token, tradingsymbol, NULL, NULL
                FROM kite_indices WHERE exchange='NSE' AND tradingsymbol=ANY(:trackers)
            )
            SELECT t.instrument_token, t.tradingsymbol, bars.days, t.source_list, t.expected_member_count
            FROM instruments t
            CROSS JOIN LATERAL (
                SELECT array_agg(DISTINCT (ts AT TIME ZONE 'Asia/Kolkata')::date) AS days
                FROM historical_candles
                WHERE instrument_token=t.instrument_token AND interval='day'
                  AND ts >= :start AND ts < :end
            ) bars
        """), dict(start=slots[0], end=slots[-1] + timedelta(days=1), day=now.date(),
                   sources=list(source_lists), trackers=list(trackers.values()))).all()
    # Missing or stale optional baskets must not block recovery for healthy ones.
    members, unavailable, unresolved = {}, [], []
    for source in source_lists:
        size = EXPECTED_MEMBERS[source]
        basket = [r for r in rows if r[3] == source and r[4] == size]
        if len(basket) != size or len({r[0] for r in basket}) != size or len({r[1] for r in basket}) != size:
            unavailable.append(source)
            continue
        name = trackers[source]
        if name:
            matches = [r for r in rows if r[3] is None and r[1] == name]
            if len(matches) == 1:
                basket.extend(matches)
            else:
                unresolved.append(name)
        for token, symbol, days, _, _ in basket:
            if token in members and members[token][1] != symbol:
                raise ValueError("Conflicting index instrument token")
            members[token] = (token, symbol, days)
    if not members:
        raise ValueError("No complete index roster for today")
    if len({m[1] for m in members.values()}) != len(members):
        raise ValueError("Conflicting index trading symbol")
    return slots, members.values(), unavailable, unresolved


async def repair_member_history(engine, ingestion, day: date, *, source_lists=tuple(EXPECTED_MEMBERS), budget=40, now=None):
    """Prioritize gaps inside a series and missing latest closes over short histories."""
    slots, rows, unavailable, pending = await asyncio.to_thread(
        coverage, engine, day, now or datetime.now(IST), source_lists
    )
    expected = {t.date() for t in slots}
    gaps, short = [], []
    for token, symbol, observations in rows:
        present = expected.intersection(observations or ())
        missing = expected - present
        if not missing:
            continue
        if not present or max(missing) > min(present):
            gaps.append((token, symbol))
        else:
            short.append((token, symbol))

    # Rotate equally ranked candidates if the budget runs out. A newly listed
    # security may genuinely have no bars before its first day.
    requests, partial = 0, []
    for group in (gaps, short):
        group.sort()
        start = day.toordinal() % max(len(group), 1)
        for token, symbol in group[start:] + group[:start]:
            if requests >= budget:
                (pending if group is gaps else partial).append(symbol)
                continue
            result = await inspect_series(engine, token, "day", slots, ingestion=ingestion,
                                          budget=min(3, budget - requests))
            requests += result["requests"]
            if result["gap_count"]:
                prefix_only = (result["first"] and result["gap_count"] == 1
                               and result["gaps"][0][1] < result["first"])
                (partial if prefix_only else pending).append(symbol)
    return dict(requests=requests, pending=sorted(pending), short_history=sorted(partial),
                listing_dates_verified=False, unavailable_rosters=sorted(unavailable))

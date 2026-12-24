"""Point-in-time inputs from local observations only. Never query today's ticker as history."""

from __future__ import annotations

import logging
import os
from bisect import bisect_right
from collections import Counter
from datetime import date, datetime, timedelta
from functools import wraps
from math import isfinite

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.market.index_membership import (
    EXPECTED_MEMBERS,
    REVIEWED_SOURCES,
    ROSTER_MAX_AGE_DAYS,
)
from backend.market.market_hours import IST


def _optional_capture(write):
    """Keep optional observations inside a savepoint of the ingestion transaction."""

    @wraps(write)
    def capture(cur, *args, **kwargs):
        if os.getenv("KITE_ASSISTANT_ENABLED") != "1":
            return
        cur.execute("SAVEPOINT assistant_capture")
        try:
            write(cur, *args, **kwargs)
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT assistant_capture")
            logging.getLogger(__name__).warning(
                "Skipped assistant observation in %s", write.__name__
            )
        finally:
            cur.execute("RELEASE SAVEPOINT assistant_capture")

    return capture


@_optional_capture
def capture_members(cur):
    """Record the previous and replacement universes in the ingestion transaction.

    NSE CSV carries no effective timestamp. Use observation time, never backdate
    to a guessed rebalance. Preserve quoted weights separately from opening estimates.
    """
    cur.execute(
        """
        INSERT INTO assistant_nifty_history (observed_at, members)
        WITH banks AS (
            SELECT array_agg(t.instrument_token) AS tokens, max(s.last_success_at) AS confirmed
            FROM kite_ticker_tickers t JOIN index_refresh_state s USING(source_list)
            WHERE t.source_list='NiftyBank' AND s.complete
              AND s.expected_member_count = %s AND s.actual_member_count = s.expected_member_count
            HAVING count(*) = max(s.expected_member_count) AND count(DISTINCT t.instrument_token) = count(*)
                AND count(DISTINCT t.tradingsymbol) = count(*)
        )
        SELECT clock_timestamp(), coalesce(jsonb_agg(jsonb_build_object(
            'confirmed_at', s.last_success_at, 'bank_confirmed_at', banks.confirmed,
            'in_bank', instrument_token = ANY(banks.tokens),
            'symbol', tradingsymbol, 'token', instrument_token, 'sector', sector,
            'isin', isin_code, 'observed_weight', index_weight, 'weight_at', last_updated,
            'factor', CASE WHEN NOT needs_weight_review THEN baseline_ff_factor END,
            'factor_date', baseline_as_of_date, 'factor_source', weight_source, 'source', source_url
        ) ORDER BY tradingsymbol), '[]'::jsonb)
        FROM kite_ticker_tickers t JOIN index_refresh_state s USING(source_list)
        LEFT JOIN banks ON TRUE WHERE source_list='Nifty50' AND s.complete
          AND s.expected_member_count = %s AND s.actual_member_count = s.expected_member_count
    """,
        (EXPECTED_MEMBERS["NiftyBank"], EXPECTED_MEMBERS["Nifty50"]),
    )


def observe_roster(factory, now):
    """Seal one local observation each IST day without renewing source freshness."""
    with factory.begin() as db:
        due = db.scalar(
            text("""
            SELECT EXISTS (
                SELECT 1 FROM index_refresh_state
                WHERE source_list='Nifty50' AND complete
                  AND last_success_at BETWEEN :cutoff AND :now
                  AND NOT EXISTS (
                      SELECT 1 FROM assistant_nifty_history
                      WHERE observed_at >= date_trunc('day', CAST(:now AS timestamptz), 'Asia/Kolkata'))
            )
        """),
            dict(now=now, cutoff=now - timedelta(days=ROSTER_MAX_AGE_DAYS)),
        )
        if due:
            with db.connection().connection.cursor() as cur:
                capture_members(cur)


@_optional_capture
def capture_earnings(cur, symbol, confirmed_at, source_url):
    """A 304 confirms existing values. Screener has no reliable publication timestamp."""
    cur.execute(
        """
        INSERT INTO assistant_earnings_history
            (symbol, confirmed_at, observed_at, period_end, profit, yoy, source_url)
        SELECT f.symbol, %s, f.scraped_at,
            (SELECT max(period_end) FROM fundamentals_metrics
             WHERE symbol=f.symbol AND statement_scope=f.statement_scope
               AND dataset='quarterly' AND metric_key='net profit' AND scraped_at=f.scraped_at),
            f.latest_quarter_net_profit, f.quarterly_profit_yoy_pct, %s
        FROM fundamentals_features f
        WHERE f.symbol=%s AND f.statement_scope='consolidated' AND f.scraped_at <= %s
        ON CONFLICT DO NOTHING
    """,
        (confirmed_at, source_url, symbol, confirmed_at),
    )


def _fundamentals(db, symbols, cutoff):
    rows = db.execute(
        text("""
        SELECT DISTINCT ON (symbol) symbol, observed_at, confirmed_at, published_at,
               period_end, profit, yoy, source_url
        FROM assistant_earnings_history
        WHERE symbol = ANY(:symbols) AND confirmed_at BETWEEN :start AND :cutoff
          AND observed_at <= :cutoff AND (published_at IS NULL OR published_at <= :cutoff)
        ORDER BY symbol, confirmed_at DESC
    """),
        dict(symbols=symbols, start=cutoff - timedelta(days=2), cutoff=cutoff),
    )
    return {
        r.symbol: dict(
            latest_quarter_net_profit=float(r.profit) if r.profit is not None else None,
            quarterly_profit_yoy_pct=float(r.yoy) if r.yoy is not None else None,
            as_of_date=r.period_end.isoformat() if r.period_end else None,
            observed_at=r.observed_at.isoformat(),
            confirmed_at=r.confirmed_at.isoformat(),
            published_at=r.published_at.isoformat() if r.published_at else None,
            source_url=r.source_url,
        )
        for r in rows
    }


def last_completed(db: Session, as_of: datetime) -> date:
    """Latest completed session on the published cash-market calendar."""
    if as_of.utcoffset() is None:
        raise ValueError("as_of requires a timezone")
    session = db.scalar(
        text("""
        SELECT max(session_date) FROM exchange_calendar_sessions
        WHERE exchange='NSE' AND segment='CM' AND verified
          AND opens_at IS NOT NULL AND (session_date + closes_at) AT TIME ZONE 'Asia/Kolkata' <= :cutoff
          AND calendar_version=(
              SELECT max(calendar_version) FROM exchange_calendar_source_documents
              WHERE exchange='NSE' AND segment='CM' AND imported_at <= :cutoff)
    """),
        dict(cutoff=as_of),
    )
    if session is None:
        raise ValueError("No verified completed NSE session")
    return session


def _calendar(db, session, as_of):
    rows = db.execute(
        text("""
        SELECT session_date, verified,
            (session_date + opens_at) AT TIME ZONE 'Asia/Kolkata' AS opens_at,
            (session_date + closes_at) AT TIME ZONE 'Asia/Kolkata' AS closes_at
        FROM exchange_calendar_sessions
        WHERE exchange='NSE' AND segment='CM' AND session_date <= :session
          AND calendar_version=(
              SELECT max(calendar_version) FROM exchange_calendar_source_documents
              WHERE exchange='NSE' AND segment='CM' AND imported_at <= :cutoff)
        ORDER BY session_date DESC LIMIT 550
    """),
        dict(session=session, cutoff=as_of),
    )
    expected = session
    days = []
    for row in rows:
        if not row.verified or row.session_date != expected:
            break
        if row.opens_at and row.closes_at and row.closes_at <= as_of:
            days.append(row)
        elif row.opens_at or row.closes_at:
            break
        expected -= timedelta(days=1)
    if not days or days[0].session_date != session:
        raise ValueError("No verified completed NSE session for this date")
    return days[:330][::-1]


def _candles(db, tokens, calendar, as_of):
    index = db.execute(
        text("""
        SELECT instrument_token FROM kite_indices
        WHERE exchange='NSE' AND UPPER(tradingsymbol)='NIFTY 50'
        ORDER BY last_updated DESC NULLS LAST LIMIT 1
    """)
    ).scalar_one_or_none()
    if index is not None:
        tokens[int(index)] = "NIFTY 50"
    rows = db.execute(
        text("""
        SELECT instrument_token, (ts AT TIME ZONE 'Asia/Kolkata')::date AS day,
               open, high, low, close, updated_at
        FROM historical_candles
        WHERE instrument_token = ANY(:tokens) AND interval='day'
          AND ts >= (CAST(:start AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')
          AND ts <= :end AND updated_at <= :cutoff
        ORDER BY updated_at, ts
    """),
        dict(
            tokens=list(tokens),
            start=calendar[0].session_date,
            end=calendar[-1].closes_at,
            cutoff=as_of,
        ),
    )
    closes = {session.session_date: session.closes_at for session in calendar}
    candles = {}
    for row in rows:
        # Websocket daily rows may still be provisional when finalization fails.
        if row.day not in closes or row.updated_at < closes[row.day]:
            continue
        candles.setdefault(tokens[row.instrument_token], {})[row.day] = {
            key: float(getattr(row, key)) for key in ("open", "high", "low", "close")
        }
    return candles


def _fresh(stamp, opened):
    try:
        confirmed = datetime.fromisoformat(stamp)
        return opened - timedelta(days=ROSTER_MAX_AGE_DAYS) <= confirmed <= opened
    except (TypeError, ValueError):
        return False


def _valid_roster(rows, opened):
    if not isinstance(rows, list) or len(rows) != EXPECTED_MEMBERS["Nifty50"]:
        return False
    if not all(
        isinstance(m, dict)
        and isinstance(m.get("symbol"), str)
        and m["symbol"].strip()
        and type(m.get("token")) is int
        and m["token"] > 0
        # Pre-provenance snapshots retain unweighted counts only.
        and ("confirmed_at" not in m or _fresh(m.get("confirmed_at"), opened))
        for m in rows
    ):
        return False
    return all(len({m[key] for m in rows}) == len(rows) for key in ("symbol", "token"))


def _members(snapshot, previous, opened, candles):
    """Only estimate weights when the entire opening basket can be priced."""
    values = []
    result = []
    baseline = snapshot.members[0].get("factor_date")
    try:
        dated = (
            previous is not None
            and date.fromisoformat(baseline)
            <= snapshot.observed_at.astimezone(IST).date()
        )
    except (TypeError, ValueError):
        dated = False
    for m in snapshot.members:
        price = candles.get(m["symbol"], {}).get(previous, {}).get("close")
        if (
            dated
            and "confirmed_at" in m
            and m.get("factor_date") == baseline
            and m.get("factor_source") in REVIEWED_SOURCES
        ):
            try:
                factor = float(m.get("factor"))
            except (TypeError, ValueError, OverflowError):
                factor = 0
            if factor > 0 and price and price > 0 and isfinite(factor * price):
                values.append(factor * price)
        result.append(
            dict(
                symbol=m["symbol"],
                sector=m.get("sector"),
                in_bank=m.get("in_bank")
                if _fresh(m.get("bank_confirmed_at"), opened)
                else None,
                weight_pct=None,
                observed_at=snapshot.observed_at.isoformat(),
                confirmed_at=m.get("confirmed_at"),
            )
        )
    total = sum(values)
    if len(result) == len(values) and isfinite(total) and total > 0:
        for member, value, raw in zip(result, values, snapshot.members):
            member.update(
                weight_pct=value / total * 100,
                weight_as_of=previous.isoformat(),
                factor_date=baseline,
                factor_source=raw["factor_source"],
                weight_source="previous_close_x_observed_free_float_factor",
            )
    return result


def load_history(db: Session, *, as_of: datetime, session: date) -> dict:
    """Keyword inputs for build_nifty_report. Unknown sessions and fields stay missing."""
    if as_of.utcoffset() is None:
        raise ValueError("as_of requires a timezone")
    calendar = _calendar(db, session, as_of)
    days = [row.session_date for row in calendar]
    # Only the contribution windows and comparison days need historical members.
    snapshots = db.execute(
        text("""
        SELECT observed_at, members FROM assistant_nifty_history
        WHERE observed_at <= :end AND observed_at >= :start
        ORDER BY observed_at
    """),
        dict(
            start=calendar[-51:][0].opens_at - timedelta(days=7),
            end=calendar[-1].opens_at,
        ),
    ).all()
    selected = {}
    stamps = [row.observed_at for row in snapshots]
    for i in range(max(0, len(days) - 51), len(days)):
        opened = calendar[i].opens_at
        pos = bisect_right(stamps, opened) - 1
        if (
            pos >= 0
            and opened - stamps[pos] <= timedelta(days=7)
            and _valid_roster(snapshots[pos].members, opened)
        ):
            selected[i] = snapshots[pos]

    # A candle carries only a token. Never splice two identities into one series.
    identities = {
        (m["token"], m["symbol"], m.get("isin"))
        for row in selected.values()
        for m in row.members
    }
    token_counts = Counter(token for token, _, _ in identities)
    symbol_counts = Counter(symbol for _, symbol, _ in identities)
    tokens = {
        token: symbol
        for token, symbol, _ in identities
        if token_counts[token] == symbol_counts[symbol] == 1
    }
    candles = _candles(db, tokens, calendar, as_of)
    members = {
        days[i]: _members(
            row, days[i - 1] if i else None, calendar[i].opens_at, candles
        )
        for i, row in selected.items()
    }

    symbols = list(tokens.values())
    return dict(
        as_of=session,
        sessions=days,
        members=members,
        candles=candles,
        fundamentals=_fundamentals(db, symbols, as_of),
        fundamentals_by_session={
            days[-n]: _fundamentals(db, symbols, calendar[-n].closes_at)
            for n in (2, 6)
            if len(days) >= n
        },
    )

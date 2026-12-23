"""Read-only company and exposure cards. Join a public feed to private facts locally."""

import asyncio
import re
from datetime import datetime, timedelta

from sqlalchemy import text

from backend.algo_runtime.account_scope import parse_account_scope
from backend.api.services.hosted_strategy_authz import is_account_authorized
from backend.app.auth import get_configured_app_username
from backend.assistant import evidence, market_history, newsy, nifty_report, watches
from backend.market import calendar
from backend.market.deps import get_market_deps
from backend.market.market_hours import IST


def _stamp(when):
    if isinstance(when, str):
        when = datetime.fromisoformat(when)
    return f"{when.astimezone(IST):%Y-%m-%d %H:%M} IST"


async def events(now):
    """Upcoming India-wide context, independent of company or account."""
    day = now.astimezone(IST).date()
    try:
        async with asyncio.timeout(8):
            result = await calendar.get_calendar(
                get_market_deps(),
                start=day.isoformat(),
                end=(day + timedelta(days=2)).isoformat(),
                countries="IN",
            )
        card = evidence.events_card(result.to_envelope(), now)
        rows = [
            dict(label="India · scheduled · " + r["label"], value=r["value"])
            for r in card["rows"][:6]
        ]
        if rows:
            rows.append(
                dict(
                    label="Calendar checked",
                    value=f"{card['source']} · {card['as_of']}",
                )
            )
        return rows, card["warnings"]
    except Exception:
        return [], ["India economic calendar unavailable."]


def _label(title):
    if re.search(
        r"\b(rumou?rs?|may|might|could|likely|expected|preview|estimates?|forecast|denies|unconfirmed)\b",
        title,
        re.I,
    ):
        return "Unconfirmed"
    if re.search(
        r"\b(meeting|scheduled|to announce|to consider|to report)\b", title, re.I
    ):
        return "Scheduled headline"
    return "Reported results" if watches.published(title) else "Unconfirmed"


async def _news(symbols, now):
    if not symbols:
        return [], []
    try:
        async with asyncio.timeout(9):
            items = await newsy.member_headlines(symbols, now, with_symbols=True)
        rows = [
            dict(
                label=f"{', '.join(item['symbols'])} · {_label(item['title'])}",
                value=f"{_stamp(item['published_at'])} · {item['title']}",
                url=item["url"],
            )
            for item in items
        ]
        return rows, [
            "Up to 8 matches from a 30-item Newsy sample over 24 hours. Names and headline claims are unverified."
        ]
    except Exception:
        return None, ["Newsy unavailable."]


def _value(number, suffix=""):
    return "unknown" if number is None else f"{number:,.2f}{suffix}"


def _earnings(factory, symbol, now):
    with factory() as db:
        facts = market_history._fundamentals(db, [symbol], now)
        current = facts.get(symbol)
        if (
            not current
            or current["latest_quarter_net_profit"] is None
            or not current["as_of_date"]
        ):
            return [], ["No dated quarterly profit confirmed in the last 48 hours."]
        prior = db.execute(
            text("""
            SELECT period_end, profit, observed_at FROM assistant_earnings_history
            WHERE symbol=:symbol AND confirmed_at<=:now AND observed_at<:observed
              AND (published_at IS NULL OR published_at<=:now)
              AND period_end IS NOT NULL AND profit IS NOT NULL
              AND (profit<>:profit OR period_end<>:period)
            ORDER BY observed_at DESC, confirmed_at DESC LIMIT 1
        """),
            dict(
                symbol=symbol,
                now=now,
                observed=current["observed_at"],
                profit=current["latest_quarter_net_profit"],
                period=current["as_of_date"],
            ),
        ).first()
    profit = current["latest_quarter_net_profit"]
    rows = [
        dict(
            label=f"Net profit · {current['as_of_date']}",
            value=f"{_value(profit)} (Screener units) · YoY {_value(current['quarterly_profit_yoy_pct'], '%')}",
        ),
        dict(
            label="Screener · consolidated",
            value=f"Observed {_stamp(current['observed_at'])} · confirmed {_stamp(current['confirmed_at'])}",
        ),
    ]
    url = current["source_url"] or ""
    if url.startswith("https://www.screener.in/company/"):
        rows[-1]["url"] = url
    if prior:
        same = prior.period_end.isoformat() == current["as_of_date"]
        rows.append(
            dict(
                label="Observed revision" if same else "Prior observed quarter",
                value=f"{prior.period_end} · {_value(prior.profit)} (Screener units) · {_stamp(prior.observed_at)}",
            )
        )
    return rows, []


def _prices(factory, symbol, now):
    with factory() as db:
        token = db.execute(
            text("""
            SELECT DISTINCT broker_token FROM instrument_catalog_published_v
            WHERE broker='kite' AND exchange='NSE' AND tradingsymbol=:symbol
              AND instrument_type='EQ' AND lifecycle_status='active' AND broker_token IS NOT NULL
        """),
            dict(symbol=symbol),
        ).scalar_one_or_none()
        if token is None:
            raise ValueError("Unknown NSE share")
        session = market_history.last_completed(db, now)
        sessions = market_history._calendar(db, session, now)
        candles = market_history._candles(db, {int(token): symbol}, sessions, now)
    days = [r.session_date for r in sessions]
    data = nifty_report._checklist(
        {"symbol": symbol},
        nifty_report._series(candles.get(symbol, {}), days),
        nifty_report._series(candles.get("NIFTY 50", {}), days),
        days,
        {},
    )
    if data["close"] is None:
        raise ValueError("No completed close")
    rows = [
        dict(
            label=f"NSE close · {session}",
            value=f"₹{_value(data['close'])} · {_value(data['change_pct'], '%')}",
        ),
        dict(
            label="EMA 20 / 50",
            value=f"{_value(data['ema20'])} / {_value(data['ema50'])} · EMA 20 five sessions ago {_value(data['ema20_5d_ago'])}",
        ),
        dict(label="RSI 14", value=_value(data["rsi14"])),
        dict(
            label="Above 40 / 60 session lows",
            value=f"{_value(data['above_low_40d_pct'], '%')} / {_value(data['above_low_60d_pct'], '%')}",
        ),
        dict(
            label="20 sessions vs Nifty 50",
            value=_value(data["relative_20d_pct"], " pp"),
        ),
    ]
    return rows, ["Corporate-action adjustments are unverified."]


def _company(factory, symbol, now):
    rows, warnings = [], []
    for read, name in ((_earnings, "Earnings"), (_prices, "Price checklist")):
        try:
            section, notes = read(factory, symbol, now)
            rows.extend(section)
            warnings.extend(notes)
        except Exception:
            warnings.append(f"{name} unavailable for this symbol.")
    return [symbol], rows, warnings


def _account(factory, owner):
    if owner != "app:" + get_configured_app_username():
        return None
    with factory() as db:
        broker = db.execute(
            text("SELECT broker_user_id FROM kite_sessions WHERE session_id='system'")
        ).scalar_one_or_none()
    if broker and broker.strip():
        account = parse_account_scope("kite:" + broker)
        if account.mode == "live" and is_account_authorized(account.normalized):
            return account.normalized
    return None


def _positions(factory, owner, account, now, symbol=None):
    with factory() as db:
        return db.execute(
            text("""
            SELECT s.id AS strategy_id, s.name, p.tradingsymbol, p.net_quantity, p.product, p.updated_at,
                CASE WHEN p.identity_kind='canonical' AND p.unresolved_reason IS NULL THEN
                    CASE WHEN p.exchange='NFO' THEN i.underlying
                         WHEN p.exchange IN ('NSE','BSE') THEN p.tradingsymbol END
                END AS symbol,
                (SELECT b.strategy_run_id FROM strategy_run_bindings b
                 JOIN algo_worker_runs r USING (strategy_run_id)
                 WHERE b.owner_id=s.owner_id AND b.account_id=p.account_id
                   AND b.strategy_id=s.id AND b.execution_environment='live'
                   AND b.bound_at<=:now AND r.account_scope=p.account_id
                   AND r.execution_mode='live' AND r.status IN ('open','paused','exiting')
                 ORDER BY b.bound_at DESC LIMIT 1) AS latest_open_run
            FROM strategy_position_projection p
            JOIN strategies s ON p.strategy_id=s.id AND p.account_id=s.account_scope
            LEFT JOIN instrument_catalog_published_v i
              ON i.instrument_id=p.canonical_instrument_id AND i.broker='kite'
             AND i.broker_token=p.instrument_token AND i.exchange=p.exchange
             AND i.tradingsymbol=p.tradingsymbol AND i.lifecycle_status='active'
            WHERE s.owner_id=:owner AND p.account_id=:account
              AND p.execution_environment='live' AND p.net_quantity<>0 AND p.updated_at<=:now
              AND (CAST(:symbol AS text) IS NULL OR (
                p.identity_kind='canonical' AND p.unresolved_reason IS NULL AND
                CASE WHEN p.exchange='NFO' THEN i.underlying
                     WHEN p.exchange IN ('NSE','BSE') THEN p.tradingsymbol END = :symbol))
            ORDER BY s.name, p.tradingsymbol LIMIT 51
        """),
            dict(owner=owner, account=account, now=now, symbol=symbol),
        ).all()


def _exposure(factory, owner, now):
    from backend.platform.owner_views import portfolio_cache

    try:
        account = _account(factory, owner)
    except Exception:
        account = None
    if not account:
        return (
            [],
            [],
            ["No verified live account for this owner. Exposure unavailable."],
        )
    symbols, rows, warnings = set(), [], []
    cached = portfolio_cache.peek_holdings(account)
    if (
        cached
        and not cached["stale"]
        and now - timedelta(days=1) <= datetime.fromisoformat(cached["as_of"]) <= now
    ):
        holdings = [
            h
            for h in cached["holdings"]
            if h["quantity"] and h["exchange"] in ("NSE", "BSE")
        ]
        rows.append(dict(label="Cached equity holdings", value=_stamp(cached["as_of"])))
        for h in holdings[:50]:
            symbols.add(h["symbol"])
            rows.append(
                dict(label=f"Holding · {h['symbol']}", value=f"{h['quantity']} shares")
            )
        if len(holdings) > 50:
            warnings.append("Showing the first 50 holdings by value.")
    else:
        warnings.append("No recent cached holdings. Open Portfolio to refresh.")
    try:
        positions = _positions(factory, owner, account, now)
    except Exception:
        positions = []
        warnings.append("Live setup projections unavailable.")
    for p in positions[:50]:
        if p.symbol:
            symbols.add(p.symbol)
        value = (
            f"{p.tradingsymbol} · {p.net_quantity} {p.product} · {_stamp(p.updated_at)}"
        )
        if p.latest_open_run:
            value += f" · latest open setup run {p.latest_open_run}"
        rows.append(dict(label=f"{p.name} · {p.symbol or 'unmapped'}", value=value))
    if len(positions) > 50:
        warnings.append("Showing the first 50 setup positions.")
    if positions:
        warnings.append(
            "Live setup projections may overlap holdings and are not a broker reconciliation."
        )
    return sorted(symbols), rows, warnings


async def analyze(factory, owner, body, now):
    if not isinstance(body, dict):
        body = body.model_dump()
    if body["kind"] == "company":
        symbol = (body.get("symbol") or "").strip().upper()
        if not re.fullmatch(watches.SYMBOL, symbol) or symbol in watches.INDICES:
            raise ValueError("Choose one NSE company symbol")
        title = f"{symbol} · company research"
        source = "Screener, local NSE history, Newsy and India calendar"
        symbols, rows, warnings = await asyncio.to_thread(
            _company, factory, symbol, now
        )
    elif body["kind"] == "exposure":
        title = "Equity holdings and live setups"
        source = "Local portfolio cache, strategy projections, Newsy and India calendar"
        symbols, rows, warnings = await asyncio.to_thread(
            _exposure, factory, owner, now
        )
    else:
        raise ValueError("Unknown research kind")
    (news, notes), (agenda, alerts) = await asyncio.gather(
        _news(symbols, now), events(now)
    )
    if news is None:
        summary = "News coverage unavailable. See the local evidence below."
        news = []
    elif not symbols:
        summary = "No mapped exposure available to check."
    elif len(symbols) == 1:
        summary = f"{symbols[0]} · {len(news)} matching headlines in the Newsy sample."
    else:
        summary = f"{len(news)} matching headlines in the Newsy sample across {len(symbols)} symbols checked."
    return dict(
        summary=summary,
        symbols=symbols,
        headlines=len(news),
        card=dict(
            title=title,
            as_of=now.isoformat(),
            source=source,
            rows=rows + news + agenda,
            warnings=warnings + notes + alerts,
        ),
    )

"""In-app evidence links from a public symbol to the owner's own live exposure.

Local reads only: no broker or network call, and nothing here grants authority.
"""

import logging
import re
from datetime import datetime, timedelta
from urllib.parse import quote

from backend.assistant import specialists, watches
from backend.market.market_hours import IST

# Delivery keeps 20 links per event. Leave room for the watch's own link.
MAX_LINKS = 19
log = logging.getLogger(__name__)


def _holding(account, symbol, now):
    from backend.platform.owner_views import portfolio_cache

    cached = portfolio_cache.peek_holdings(account)
    if (
        not cached
        or cached["stale"]
        or not now - timedelta(days=1)
        <= datetime.fromisoformat(cached["as_of"])
        <= now
    ):
        return []
    if not any(
        h["symbol"] == symbol and h["exchange"] in ("NSE", "BSE") and h["quantity"]
        for h in cached["holdings"]
    ):
        return []
    return [
        dict(ref=f"holding:{symbol}", label=f"{symbol} holding", href="/portfolio")
    ]


def _strategies(factory, owner, account, symbol, now):
    today = now.astimezone(IST).date()
    found = {}
    for p in specialists._positions(factory, owner, account, now, symbol=symbol):
        ident = str(p.strategy_id)
        # An intraday position from an earlier day is no longer evidence of exposure.
        if (
            p.symbol != symbol
            or ident in ("", ".", "..")
            or (p.product == "MIS" and p.updated_at.astimezone(IST).date() < today)
        ):
            continue
        found[ident] = dict(
            ref=f"strategy:{ident}",
            label=" ".join(str(p.name).split())[:120] or "Strategy",
            href="/strategies/" + quote(ident, safe=""),
        )
    return list(found.values())


def links(factory, owner: str, symbol: str, now: datetime) -> list[dict]:
    """Return unique holding and setup links for one NSE share. Never raises.

    An empty or partial list means "not confirmed", not "not exposed".
    """
    if (
        not isinstance(symbol, str)
        or not re.fullmatch(watches.SYMBOL, symbol)
        or symbol in watches.INDICES
    ):
        return []
    try:
        account = specialists._account(factory, owner)
    except Exception as exc:
        log.warning("Attention account unavailable (%s)", type(exc).__name__)
        return []
    if not account:
        return []
    found = []
    for name, read in (
        ("holdings", lambda: _holding(account, symbol, now)),
        ("positions", lambda: _strategies(factory, owner, account, symbol, now)),
    ):
        try:
            found += read()
        except Exception as exc:
            log.warning("Attention %s unavailable (%s)", name, type(exc).__name__)
    return found[:MAX_LINKS]

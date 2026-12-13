"""Index constituents: weights, points contribution, sector totals and breadth."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from backend.market.cache import Fetched
from backend.market.deps import MarketDeps
from backend.market.market_hours import live_ttl
from backend.market.envelope import MarketInputError, MarketResult, MarketSourceUnavailable

logger = logging.getLogger(__name__)

TTL_SECONDS = 5
#: Index name -> ``kite_ticker_tickers.source_list``.
SOURCE_LISTS = {"NIFTY 50": "Nifty50", "NIFTY BANK": "NiftyBank"}
UNCLASSIFIED = "Unclassified"


def _num(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


async def read_constituents(source_list: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Rows of ``kite_ticker_tickers`` for one index (refreshing the live weights if stale)."""
    from backend.broker_api.instruments.index_ingestion import ensure_fresh_live_metrics

    warnings: list[str] = []
    try:
        await asyncio.to_thread(ensure_fresh_live_metrics, source_list)
    except Exception:  # noqa: BLE001 - serve the stored weights rather than fail
        logger.warning("live metric refresh failed for %s", source_list, exc_info=True)
        warnings.append("live index weights could not be refreshed; using stored weights")
    rows = await asyncio.to_thread(_query_rows, source_list)
    return rows, warnings


def _query_rows(source_list: str) -> list[dict[str, Any]]:
    import psycopg2.extras

    from backend.app.database import get_db_connection

    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
            cur.execute(
                "SELECT tradingsymbol, sector, index_weight, ltp, close, change_1d "
                "FROM public.kite_ticker_tickers WHERE source_list = %s",
                (source_list,),
            )
            return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def compute_movers(
    rows: list[dict[str, Any]],
    quotes: dict[str, dict[str, Any]],
    index_prev_close: float,
    index_ltp: float,
) -> dict[str, Any]:
    """Pure maths. ``points = index_prev_close * weight/100 * change_pct/100`` per stock."""
    stocks: list[dict[str, Any]] = []
    for row in rows:
        symbol = str(row["tradingsymbol"])
        quote = quotes.get(symbol) or {}
        weight = _num(row.get("index_weight"))
        ltp = _num(quote.get("ltp")) if quote.get("ltp") is not None else _num(row.get("ltp"))
        prev = _num(quote.get("prev_close")) or _num(row.get("close"))
        if ltp is not None and prev:
            change_pct: float | None = (ltp / prev - 1.0) * 100.0
        else:
            change_pct = _num(row.get("change_1d"))
        points = (
            index_prev_close * (weight / 100.0) * (change_pct / 100.0)
            if weight is not None and change_pct is not None
            else None
        )
        stocks.append(
            {
                "symbol": symbol,
                "sector": row.get("sector") or UNCLASSIFIED,
                "weight_pct": weight,
                "ltp": ltp,
                "prev_close": prev,
                "change_pct": change_pct,
                "points": points,
            }
        )

    sectors: dict[str, dict[str, Any]] = {}
    for stock in stocks:
        entry = sectors.setdefault(stock["sector"], {"sector": stock["sector"], "weight_pct": 0.0, "points": 0.0})
        entry["weight_pct"] += stock["weight_pct"] or 0.0
        entry["points"] += stock["points"] or 0.0

    changes = [s["change_pct"] for s in stocks if s["change_pct"] is not None]
    breadth = {
        "advancers": sum(1 for c in changes if c > 0),
        "decliners": sum(1 for c in changes if c < 0),
        "unchanged": sum(1 for c in changes if c == 0),
    }
    total_points = sum(s["points"] for s in stocks if s["points"] is not None)
    index_change_points = index_ltp - index_prev_close
    stocks.sort(key=lambda s: (s["points"] is None, -(s["points"] or 0.0)))
    return {
        "stocks": stocks,
        "sectors": sorted(sectors.values(), key=lambda s: -s["weight_pct"]),
        "breadth": breadth,
        "index_change_points": index_change_points,
        "residual_points": index_change_points - total_points,
    }


async def get_movers(deps: MarketDeps, index: str) -> MarketResult:
    name = " ".join(str(index or "").strip().upper().split())
    if name not in SOURCE_LISTS:
        raise MarketInputError(f"index must be one of {', '.join(SOURCE_LISTS)}")

    async def fetch() -> Fetched:
        rows, warnings = await deps.constituents(SOURCE_LISTS[name])
        if not rows:
            raise MarketSourceUnavailable("kite", f"no constituents stored for {name}")
        index_rows = await deps.kite.index_quotes([name])
        if not index_rows or not index_rows[0].get("prev_close") or index_rows[0].get("ltp") is None:
            raise MarketSourceUnavailable("kite", f"no index quote for {name}")
        index_quote = index_rows[0]
        try:
            quotes = await deps.kite.equity_quotes([str(r["tradingsymbol"]) for r in rows])
        except MarketSourceUnavailable:
            quotes = {}
            warnings = [*warnings, "live stock quotes unavailable; using last stored prices"]
        data = compute_movers(rows, quotes, float(index_quote["prev_close"]), float(index_quote["ltp"]))
        data.update(index=name, index_ltp=index_quote["ltp"], index_prev_close=index_quote["prev_close"])
        missing = sum(1 for s in data["stocks"] if s["points"] is None)
        if missing:
            warnings = [*warnings, f"{missing} constituent(s) lack a weight or price and are excluded from totals"]
        return Fetched(data, warnings)

    result = await deps.cache.get_or_fetch(f"movers:{name}", await live_ttl(deps, TTL_SECONDS), fetch, source="kite")
    return MarketResult(result.data, "derived", result.as_of, result.stale, result.warnings)

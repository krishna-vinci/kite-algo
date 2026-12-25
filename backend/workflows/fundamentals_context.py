"""Production fundamentals context for the alerts worker.

Bridges the alerts predicate layer to the existing fundamentals pipeline:
``public.fundamentals_features`` (populated by the ``fundamentals`` package's
Screener.in sync — nightly scheduler in the FastAPI app, on-demand via
``POST /algo-workers/worker/fundamentals/sync``).

Honest semantics (spec §5.8): values are the LATEST stored snapshot carrying
acquisition metadata (``scraped_at`` / ``as_of_date`` / ``statement_scope``).
There is no point-in-time fundamentals history; a replay evaluates the same
current snapshot. Missing rows leave fields unknown (never false).

Coverage: the source is NSE-centric bare-symbol keyed, so only
``NSE:SYMBOL`` keys resolve; other exchanges report unavailable.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import text

from backend.workflows.registry import (
    FUNDAMENTALS_COLUMN_MAP,
    FUNDAMENTALS_FIELDS,
)

logger = logging.getLogger(__name__)

# Borrowings over shareholders' money, from the newest stored balance sheet.
# Lenders report "borrowing"; a bank's deposits are not in it.
_DEBT_TO_EQUITY = """
    SELECT max(numeric_value) FILTER (WHERE metric_key IN ('borrowings', 'borrowing')) AS debt,
           sum(numeric_value) FILTER (WHERE metric_key IN ('equity capital', 'reserves')) AS equity,
           count(numeric_value) FILTER (WHERE metric_key IN ('equity capital', 'reserves')) AS parts
      FROM public.fundamentals_metrics
     WHERE symbol = :symbol AND statement_scope = :scope AND dataset = 'balance_sheet'
     GROUP BY period_end ORDER BY period_end DESC LIMIT 1"""
DEBT_FIELD = "fundamentals.debt_to_equity"

__all__ = ["FundamentalsLoader", "FUNDAMENTALS_COLUMN_MAP"]

_SELECT_COLUMNS = list(FUNDAMENTALS_COLUMN_MAP.values()) + [
    "scraped_at",
    "as_of_date",
    "statement_scope",
]

# Context keys carrying acquisition metadata alongside the values.
ACQUIRED_AT_KEY = "fundamentals.acquired_at"
AS_OF_KEY = "fundamentals.as_of_date"
SCOPE_KEY = "fundamentals.statement_scope"


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def bare_symbol(instrument_key: str) -> Optional[str]:
    """``NSE:INFY`` -> ``INFY``; only NSE keys map to the source.

    The fundamentals pipeline stores bare symbols (Screener.in is
    NSE-listing oriented); a BSE/NFO/MCX key must not silently match a
    same-ticker NSE row.
    """
    exchange, sep, symbol = instrument_key.partition(":")
    if not sep:
        return None
    if exchange.upper() != "NSE":
        return None
    return symbol if symbol else None


class FundamentalsLoader:
    """Caches the latest ``fundamentals_features`` row per bare symbol.

    Thread-safe; per-symbol TTL memoization keeps the per-tick dispatch path
    off the database. A failed or absent lookup is not cached as a value —
    the next dispatch retries after ``error_ttl_seconds``.
    """

    def __init__(
        self,
        session_factory: Any,
        *,
        ttl_seconds: float = 6 * 3600,
        error_ttl_seconds: float = 300,
        statement_scope: str = "consolidated",
        max_entries: int = 2048,
    ) -> None:
        self._session_factory = session_factory
        self._ttl = float(ttl_seconds)
        self._error_ttl = float(error_ttl_seconds)
        self._statement_scope = statement_scope
        self._max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()
        # symbol -> (monotonic_ts, context_dict_or_None)
        self._cache: "OrderedDict[str, tuple[float, Optional[dict]]]" = OrderedDict()

    # ------------------------------------------------------------------
    def context_for(self, instrument_key: str, *, now: Optional[float] = None) -> Optional[dict]:
        """Latest-snapshot context dict for one instrument, or ``None``.

        The returned mapping (when not None) always contains the numeric
        fields present in the row plus acquisition metadata keys; predicate
        resolution reads ``context[field_name]`` and treats absence as
        unknown.
        """
        symbol = bare_symbol(instrument_key)
        if symbol is None:
            return None
        current = time.monotonic() if now is None else now
        with self._lock:
            cached = self._cache.get(symbol)
            if cached is not None:
                self._cache.move_to_end(symbol)
                ts, payload = cached
                ttl = self._ttl if payload is not None else self._error_ttl
                if current - ts < ttl:
                    return dict(payload) if payload is not None else None
        payload = self._fetch(symbol)
        with self._lock:
            self._cache[symbol] = (current, payload)
            self._cache.move_to_end(symbol)
            while len(self._cache) > self._max_entries:
                self._cache.popitem(last=False)
        return dict(payload) if payload is not None else None

    # ------------------------------------------------------------------
    def freshness(self, instrument_key: str) -> Optional[dict]:
        """Acquisition metadata only (for health/evidence), or ``None``."""
        ctx = self.context_for(instrument_key)
        if ctx is None:
            return None
        return {
            "acquired_at": ctx.get(ACQUIRED_AT_KEY),
            "as_of_date": ctx.get(AS_OF_KEY),
            "statement_scope": ctx.get(SCOPE_KEY),
        }

    def invalidate(self, symbol: Optional[str] = None) -> None:
        with self._lock:
            if symbol is None:
                self._cache.clear()
            else:
                self._cache.pop(symbol, None)

    # ------------------------------------------------------------------
    def for_scan(self, document, as_of: datetime):
        """Bind a fresh lookup to one scan. Never use the tick cache for a rebalance."""
        from backend.workflows.registry import operand_uses_fundamentals, stage_uses_fundamentals

        rank = document.screener.rank if document.screener else None
        if not (rank and operand_uses_fundamentals(rank.by)) and not any(
            stage_uses_fundamentals(stage) for stage in document.stages
        ):
            return None
        if as_of.tzinfo is None:
            return None
        cutoff = min(as_of.astimezone(timezone.utc), datetime.now(timezone.utc))
        debt = bool(rank and operand_uses_fundamentals(rank.by, prefix=DEBT_FIELD)) or any(
            stage_uses_fundamentals(stage, DEBT_FIELD) for stage in document.stages
        )

        def lookup(key):
            symbol = bare_symbol(key)
            return self._fetch(symbol, cutoff=cutoff, debt=debt) if symbol else None

        return lookup

    def _debt_to_equity(self, session: Any, symbol: str) -> Optional[float]:
        try:
            row = session.execute(
                text(_DEBT_TO_EQUITY), {"symbol": symbol, "scope": self._statement_scope}
            ).mappings().first()
        except Exception:
            logger.warning("balance sheet lookup failed for %s", symbol, exc_info=True)
            return None
        debt, equity = (_finite(row.get("debt")), _finite(row.get("equity"))) if row else (None, None)
        if debt is None or not equity or equity <= 0 or row.get("parts") != 2:
            return None
        return debt / equity

    def _fetch(self, symbol: str, *, cutoff: Optional[datetime] = None, debt: bool = True) -> Optional[dict]:
        query = (
            "SELECT " + ", ".join(_SELECT_COLUMNS) +
            " FROM public.fundamentals_features f "
            "WHERE symbol = :symbol AND statement_scope = :scope"
        )
        params = {"symbol": symbol, "scope": self._statement_scope}
        if cutoff is not None:
            # A 304 confirms the old page without changing its acquisition time.
            # Allow two nightly cycles, but never take data acquired after the scan.
            params.update(cutoff=cutoff, since=cutoff - timedelta(days=2))
            query += """
                AND EXISTS (
                    SELECT 1 FROM public.fundamentals_symbol_state s
                    WHERE s.symbol=f.symbol AND s.statement_scope=f.statement_scope
                      AND s.status IN ('success','unchanged')
                      AND (s.statement_scope <> 'consolidated' OR s.source_url LIKE '%/consolidated/')
                      AND s.last_success_at BETWEEN :since AND :cutoff
                      AND f.scraped_at <= s.last_success_at
                )"""
        try:
            session = self._session_factory()
        except Exception:
            logger.warning("fundamentals session unavailable", exc_info=True)
            return None
        try:
            row = session.execute(
                text(query), params
            ).mappings().first()
            ratio = self._debt_to_equity(session, symbol) if row is not None and debt else None
        except Exception:
            logger.warning(
                "fundamentals lookup failed for %s", symbol, exc_info=True
            )
            return None
        finally:
            try:
                session.close()
            except Exception:
                pass
        if row is None:
            return None
        context: dict = {}
        for field in FUNDAMENTALS_FIELDS:
            column = FUNDAMENTALS_COLUMN_MAP.get(field)
            if column is None:
                continue
            value = _finite(row.get(column))
            if value is not None:
                context[field] = value
        if ratio is not None:
            context[DEBT_FIELD] = ratio
        scraped_at = row.get("scraped_at")
        if isinstance(scraped_at, datetime):
            if scraped_at.tzinfo is None:
                scraped_at = scraped_at.replace(tzinfo=timezone.utc)
            context[ACQUIRED_AT_KEY] = scraped_at.astimezone(timezone.utc).isoformat()
        as_of = row.get("as_of_date")
        if as_of is not None:
            context[AS_OF_KEY] = str(as_of)
        scope = row.get("statement_scope")
        if scope:
            context[SCOPE_KEY] = str(scope)
        return context

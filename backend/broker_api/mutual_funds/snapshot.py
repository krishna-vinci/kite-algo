"""One shared, read-only copy of the account's mutual funds, SIPs and fund orders."""

from __future__ import annotations

import logging
import threading
import time as clock
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)

#: Fund prices change once a day, so the three Kite reads are shared for longer than share prices.
FRESH_SECONDS = 300.0
RETRY_SECONDS = 60.0


def _pick(rows: Any, names: tuple) -> List[Dict[str, Any]]:
    return [{name: row.get(name) for name in names} for row in (rows or [])]


def _holding(row: Mapping[str, Any]) -> Dict[str, Any]:
    quantity, average, last = (float(row.get(name) or 0) for name in ("quantity", "average_price", "last_price"))
    return {
        "tradingsymbol": row.get("tradingsymbol"),
        "fund": row.get("fund"),
        "folio": row.get("folio"),
        "quantity": quantity,
        "average_price": average,
        "last_price": last,
        "last_price_date": row.get("last_price_date"),
        "value": round(quantity * last, 2),
        # Kite reports a fund's pnl as zero, so it is worked out here.
        "pnl": round(quantity * (last - average), 2),
    }


def _read(kite: Any) -> Dict[str, Any]:
    holdings = [_holding(row) for row in (kite.mf_holdings() or [])]
    return {
        "available": True,
        "stale": False,
        "as_of": datetime.now(timezone.utc).isoformat(),
        "holdings": sorted(holdings, key=lambda item: -item["value"]),
        "sips": _pick(
            kite.mf_sips(),
            ("sip_id", "tradingsymbol", "fund", "status", "instalment_amount", "frequency", "instalment_day",
             "next_instalment", "completed_instalments", "pending_instalments"),
        ),
        "orders": _pick(
            kite.mf_orders(),
            ("order_id", "tradingsymbol", "fund", "transaction_type", "status", "status_message", "amount",
             "quantity", "average_price", "order_timestamp"),
        ),
    }


class MutualFundCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._account: Optional[str] = None
        self._value: Optional[Dict[str, Any]] = None
        self._next_read = float("-inf")

    def read(self, kite: Any, account_id: str) -> Dict[str, Any]:
        """Never raises: a fund failure must not hide the shares. Unavailable is not an empty list."""
        account = account_id.removeprefix("kite:")
        with self._lock:
            if self._account != account:
                self._account, self._value, self._next_read = account, None, float("-inf")
            if clock.monotonic() >= self._next_read:
                try:
                    self._value = _read(kite)
                    wait = FRESH_SECONDS
                except Exception:  # noqa: BLE001 - reported as unavailable or old
                    logger.warning("mutual funds could not be read from Kite", exc_info=True)
                    if self._value is not None:
                        self._value = {**self._value, "stale": True}
                    wait = RETRY_SECONDS
                self._next_read = clock.monotonic() + wait
            return self._value or {
                "available": False, "stale": False, "as_of": None, "holdings": [], "sips": [], "orders": [],
            }


mutual_fund_cache = MutualFundCache()

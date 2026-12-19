from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite
from typing import Any, Mapping, Sequence, Tuple


def _extract_greek_packet(value: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not value:
        return None
    return {
        "token": value.get("token"),
        "tsym": value.get("tsym") or value.get("tradingsymbol"),
        "iv": value.get("iv"),
        "ltp": value.get("ltp"),
        "delta": value.get("delta"),
        "gamma": value.get("gamma"),
        "theta": value.get("theta"),
        "vega": value.get("vega"),
        "rho": value.get("rho"),
        "updated_at": value.get("updated_at"),
    }


def build_greeks_view(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    contracts: list[dict[str, Any]] = []
    for row in rows:
        contracts.append(
            {
                "strike": row.get("strike"),
                "ce": _extract_greek_packet(row.get("ce") or row.get("CE")),
                "pe": _extract_greek_packet(row.get("pe") or row.get("PE")),
            }
        )
    return contracts


def _packet_by_tradingsymbol(contracts: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    lookup: dict[str, Mapping[str, Any]] = {}
    for row in contracts:
        if not isinstance(row, Mapping):
            continue
        for side in ("ce", "pe"):
            packet = row.get(side)
            tsym = packet.get("tsym") if isinstance(packet, Mapping) else None
            if tsym:
                symbol = str(tsym).upper()
                lookup[symbol] = packet if symbol not in lookup else {}
    return lookup


def _parse_updated_at(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _unavailable_greeks(reason: str) -> dict[str, Any]:
    return {
        "available": False,
        "reason": reason,
        "delta": None,
        "gamma": None,
        "theta": None,
        "vega": None,
    }


def aggregate_run_greeks(
    legs: Sequence[Tuple[str, float]],
    contracts: Sequence[Mapping[str, Any]],
    *,
    now: datetime,
    max_age_seconds: float = 10.0,
    expected_tokens: Mapping[str, int | None] | None = None,
) -> dict[str, Any]:
    """Sum signed-quantity greeks for a set of OPEN legs against one chain snapshot.

    ``legs`` is ``(tradingsymbol, signed_quantity)`` pairs, one per OPEN leg -
    positive for a long (BUY) position, negative for a short (SELL) one.
    ``contracts`` is the ``get_greeks()`` ``"contracts"`` list, keyed here by
    tradingsymbol. A contract that is missing, has no per-contract Greeks, or
    is older than ``max_age_seconds`` fails the WHOLE aggregate rather than
    silently dropping one leg's contribution: a partial sum would be a guess.
    """

    if not legs:
        return _unavailable_greeks("no_open_legs")

    if not isinstance(contracts, Sequence):
        return _unavailable_greeks("missing")
    lookup = _packet_by_tradingsymbol(contracts)
    totals = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    for tradingsymbol, signed_quantity in legs:
        symbol = str(tradingsymbol).upper()
        packet = lookup.get(symbol)
        if packet is None:
            return _unavailable_greeks("missing")
        token = expected_tokens.get(symbol) if expected_tokens else None
        if token is not None and str(token) != str(packet.get("token")):
            return _unavailable_greeks("mismatch")
        updated_at = _parse_updated_at(packet.get("updated_at"))
        if updated_at is None:
            return _unavailable_greeks("missing")
        age = (now - updated_at).total_seconds()
        if not 0 <= age <= max_age_seconds:
            return _unavailable_greeks("stale")
        for key in totals:
            value = packet.get(key)
            if isinstance(value, bool):
                return _unavailable_greeks("missing")
            try:
                totals[key] += float(signed_quantity) * float(value)
            except (TypeError, ValueError, OverflowError):
                return _unavailable_greeks("missing")
            if not isfinite(totals[key]):
                return _unavailable_greeks("missing")

    return {"available": True, "reason": None, **totals}

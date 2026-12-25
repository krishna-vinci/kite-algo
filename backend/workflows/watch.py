"""What an alert watches when it is not one traded instrument.

A ``watch`` block names something the platform calculates from live data: the
combined premium of several contracts, the at-the-money straddle or strangle,
an open position, an option strategy, or a number of the NIFTY option chain. The alert then works like a price
alert on that one number. This module only describes the block; the numbers
come from ``watch_sources``.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, List, Optional

__all__ = [
    "WATCH_EXCHANGES", "needed_keys", "parse_watch", "static_keys", "summary_of", "watch_instrument",
]

#: Stand-in venues. No real instrument uses them.
WATCH_EXCHANGES = ("COMBO", "POSITION")
LEG_EXCHANGES = ("NSE", "BSE", "NFO", "BFO")
MAX_LEGS = 8

_KEYS = {
    "legs": {"legs"},
    "atm": {"underlying", "shape", "width", "expiry"},
    "position": {"book", "account", "instrument", "product", "measure", "level", "unit"},
    "run": {"run_id", "measure", "rule", "unit"},
    "option": {"measure", "instrument"},
}
#: Numbers of the recorded option chain. The first ones belong to one contract.
_CONTRACT = ("iv", "iv_change", "oi_change_pct", "premium_change_pct")
_CHAIN = ("pcr", "atm_iv", "straddle_pct", "iv_rank")
_OPTION_WORDS = {
    "iv": "implied volatility", "iv_change": "change in implied volatility today",
    "oi_change_pct": "change in open interest today", "premium_change_pct": "change in premium today",
    "pcr": "put-call ratio near the money", "atm_iv": "at-the-money volatility",
    "straddle_pct": "at-the-money straddle", "iv_rank": "IV rank",
}
_MEASURES = {
    "position": ("pnl", "stop", "target"),
    "run": ("pnl", "premium", "rule"),
    "option": _CONTRACT + _CHAIN,
}
_UNITS = ("rupees", "points", "percent")


class WatchError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def _text(raw: dict, field: str, limit: int = 64) -> str:
    value = raw.get(field)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise WatchError(field, "must be a short text")
    return value.strip()


def _choice(raw: dict, field: str, allowed: Any, default: Optional[str] = None) -> str:
    value = raw.get(field, default)
    if value not in allowed:
        raise WatchError(field, f"must be one of {', '.join(allowed)}")
    return value


def _instrument(raw: dict, field: str = "instrument") -> str:
    key = _text(raw, field, 80).upper()
    exchange, _, symbol = key.partition(":")
    if exchange not in LEG_EXCHANGES or not symbol:
        raise WatchError(field, f"must be a contract or share on {', '.join(LEG_EXCHANGES)}")
    return key


def parse_watch(raw: Any) -> dict:
    """The block in its one stored form, or ``WatchError``."""
    if not isinstance(raw, dict):
        raise WatchError("kind", "must be a mapping")
    kind = _choice(raw, "kind", tuple(_KEYS))
    unknown = sorted(set(raw) - _KEYS[kind] - {"kind", "label"})
    if unknown:
        raise WatchError(unknown[0], "is not a known setting")
    spec: dict = {"kind": kind}
    if raw.get("label") is not None:
        spec["label"] = _text(raw, "label", 48)
    if kind == "legs":
        spec["legs"] = _legs(raw.get("legs"))
    elif kind == "atm":
        spec["underlying"] = _text(raw, "underlying", 24).upper()
        spec["shape"] = _choice(raw, "shape", ("straddle", "strangle"))
        width = raw.get("width", 0)
        low, high = (1, 10) if spec["shape"] == "strangle" else (0, 0)
        if type(width) is not int or not low <= width <= high:
            raise WatchError("width", "is the number of strikes away for a strangle, 1 to 10")
        spec["width"] = width
        spec["expiry"] = _expiry(raw.get("expiry", "nearest"))
    elif kind == "position":
        spec["book"] = _choice(raw, "book", ("live", "paper"))
        spec["account"] = _text(raw, "account")
        spec["instrument"] = _instrument(raw)
        spec["product"] = _text(raw, "product", 16).upper()
        spec["measure"] = _choice(raw, "measure", _MEASURES[kind])
        level = raw.get("level")
        if level is not None:
            if isinstance(level, bool) or not isinstance(level, (int, float)) or not 0 < level < math.inf:
                raise WatchError("level", "must be a price above zero")
            spec["level"] = float(level)
        if spec["measure"] == "pnl" and (level is not None or raw.get("unit") is not None):
            raise WatchError("level", "belongs to a stop or a target")
        if spec["measure"] != "pnl":
            spec["unit"] = _choice(raw, "unit", _UNITS, "points")
    elif kind == "option":
        spec["measure"] = _choice(raw, "measure", _MEASURES[kind])
        if spec["measure"] in _CONTRACT:
            spec["instrument"] = _instrument(raw)
            if not spec["instrument"].startswith("NFO:NIFTY"):
                raise WatchError("instrument", "only NIFTY options are recorded")
        elif raw.get("instrument") is not None:
            raise WatchError("instrument", "belongs to a number of one contract")
    else:
        spec["run_id"] = _text(raw, "run_id", 80)
        spec["measure"] = _choice(raw, "measure", _MEASURES[kind])
        if spec["measure"] == "rule":
            spec["rule"] = _text(raw, "rule", 64)
            spec["unit"] = _choice(raw, "unit", _UNITS)
        elif raw.get("rule") is not None or raw.get("unit") is not None:
            raise WatchError("rule", "belongs to the distance from a rule")
    return spec


def _legs(raw: Any) -> List[dict]:
    if not isinstance(raw, list) or not 2 <= len(raw) <= MAX_LEGS:
        raise WatchError("legs", f"must list 2 to {MAX_LEGS} contracts")
    legs, seen = [], set()
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"instrument", "weight"}:
            raise WatchError("legs", "each leg has an instrument and a weight")
        key, weight = _instrument(item), item.get("weight", 1)
        if type(weight) is not int or not 1 <= abs(weight) <= 50:
            raise WatchError("legs", "a weight is a whole number; use a minus sign to subtract")
        if key in seen:
            raise WatchError("legs", f"{key} is listed twice")
        seen.add(key)
        legs.append({"instrument": key, "weight": weight})
    return legs


def _expiry(raw: Any) -> str:
    from datetime import date

    if raw == "nearest":
        return raw
    try:
        return date.fromisoformat(str(raw)).isoformat()
    except ValueError:
        raise WatchError("expiry", "must be 'nearest' or a date such as 2026-12-29") from None


def _default_label(spec: dict) -> str:
    kind = spec["kind"]
    if kind == "legs":
        text = ""
        for leg in spec["legs"]:
            sign = "-" if leg["weight"] < 0 else "+" if text else ""
            many = f"{abs(leg['weight'])}x" if abs(leg["weight"]) > 1 else ""
            text += f"{sign}{many}{leg['instrument'].partition(':')[2]}"
        return text
    if kind == "atm":
        when = "" if spec["expiry"] == "nearest" else f" {spec['expiry']}"
        return f"{spec['underlying']} ATM {spec['shape']}{when}"
    if kind == "position":
        return spec["instrument"].partition(":")[2]
    if kind == "option":
        return spec["instrument"].partition(":")[2] if "instrument" in spec else "NIFTY options"
    return "Option strategy"


def watch_instrument(spec: dict) -> tuple[str, str]:
    """``(exchange, symbol)`` for the stored rows: a readable name plus a short
    code that keeps two different blocks with the same name apart."""
    body = {key: value for key, value in spec.items() if key != "label"}
    code = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:8]
    label = (spec.get("label") or _default_label(spec)).replace("#", " ")[:48].strip()
    exchange = "POSITION" if spec["kind"] in ("position", "run") else "COMBO"
    return exchange, f"{label} #{code}"


def static_keys(spec: dict) -> List[str]:
    """Real instruments whose prices the block needs, as far as the block says."""
    if spec["kind"] == "legs":
        return [leg["instrument"] for leg in spec["legs"]]
    if spec["kind"] == "atm":
        return [spot_key(spec["underlying"])]
    if spec["kind"] == "position":
        return [spec["instrument"]]
    return []


def spot_key(underlying: str) -> str:
    from backend.broker_api.instruments.instruments_repository import _UNDERLYING_CONFIG

    _derivatives, exchange, symbol = _UNDERLYING_CONFIG.get(underlying, ("NFO", "NSE", underlying))
    return f"{exchange}:{symbol}"


def needed_keys(sub: Any) -> List[str]:
    """Real instruments one saved alert needs prices for."""
    keys = (getattr(sub, "config", None) or {}).get("watch_keys")
    return [sub.instrument_key] if keys is None else list(keys)


def summary_of(spec: Optional[dict]) -> Optional[dict]:
    """What the watched number is, in words, and its unit."""
    if spec is None:
        return None
    if spec["kind"] == "option":
        unit = {"pcr": "ratio", "iv_change": "points"}.get(spec["measure"], "percent")
        return {"quantity": _OPTION_WORDS[spec["measure"]], "unit": unit}
    quantity = {
        "pnl": "P&L", "stop": "distance to the stop",
        "target": "distance to the target",
        "rule": f"distance to the {str(spec.get('rule') or 'exit').replace('_', ' ')}",
    }.get(spec.get("measure", ""), "combined premium")
    unit = "rupees" if spec.get("measure") == "pnl" else spec.get("unit") or "points"
    return {"quantity": quantity, "unit": unit}

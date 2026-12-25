"""When a destination may be messaged: quiet hours, one daily bundle, strategy news.

Kept with the destination it belongs to (``destination["preferences"]``). All
times are India time. An urgent message ignores quiet hours and the bundle.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

__all__ = ["KEY", "clean", "hold_until", "quiet_until"]

KEY = "preferences"
IST = ZoneInfo("Asia/Kolkata")
STRATEGY_CHOICES = ("off", "problems", "all")
_CLOCK = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


def clean(raw: Any) -> dict:
    """The stored form of what the owner chose; raises ``ValueError`` in plain words."""
    raw = raw or {}
    out: dict = {}
    for key in ("quiet_from", "quiet_to", "daily_at"):
        value = str(raw.get(key) or "").strip()
        if value and not _CLOCK.fullmatch(value):
            raise ValueError("Enter times as HH:MM, for example 22:00.")
        if value:
            out[key] = value
    if ("quiet_from" in out) != ("quiet_to" in out):
        raise ValueError("Quiet hours need both a start and an end.")
    if "quiet_from" in out and out["quiet_from"] == out["quiet_to"]:
        raise ValueError("Quiet hours cannot start and end at the same time.")
    if "daily_at" in out and _in_quiet(out, _clock(out["daily_at"])):
        raise ValueError("Choose a daily time outside the quiet hours.")
    strategy = str(raw.get("strategy") or "off")
    if strategy not in STRATEGY_CHOICES:
        raise ValueError("Choose which strategy news to send.")
    if strategy != "off":
        out["strategy"] = strategy
    return out


def _clock(text: str) -> time:
    return time.fromisoformat(text)


def _in_quiet(preferences: dict, clock: time) -> bool:
    if "quiet_from" not in preferences:
        return False
    start, end = _clock(preferences["quiet_from"]), _clock(preferences["quiet_to"])
    return start <= clock < end if start < end else clock >= start or clock < end


def _next(clock: time, now: datetime) -> datetime:
    local = now.astimezone(IST)
    moment = datetime.combine(local.date(), clock, IST)
    return (moment if moment > local else moment + timedelta(days=1)).astimezone(timezone.utc)


def quiet_until(preferences: Optional[dict], now: datetime) -> Optional[datetime]:
    """When the quiet hours running at ``now`` end, or None outside them."""
    if not preferences or not _in_quiet(preferences, now.astimezone(IST).time()):
        return None
    return _next(_clock(preferences["quiet_to"]), now)


def hold_until(preferences: Optional[dict], now: datetime) -> Optional[datetime]:
    """When a normal message arriving at ``now`` may go out; None is right away."""
    if preferences and "daily_at" in preferences:
        return _next(_clock(preferences["daily_at"]), now)
    return quiet_until(preferences, now)

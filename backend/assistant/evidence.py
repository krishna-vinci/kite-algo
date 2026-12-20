"""Deterministic evidence cards for assistant market answers."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone, tzinfo
from backend.market.index_membership import EXPECTED_MEMBERS
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
STALE_WARNING = "Data is stale; showing the last cached observation."


def _parse_iso(value: Any, naive_tz: tzinfo = timezone.utc) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=naive_tz)


def _parse_exact(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value) <= 10:
        return None
    moment = _parse_iso(value, IST)
    return moment.astimezone(IST) if moment is not None else None


def _date_only(value: Any) -> date | None:
    if (
        not isinstance(value, str)
        or len(value) != 10
        or value[4] != "-"
        or value[7] != "-"
    ):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _shell(envelope: dict[str, Any], title: str) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        raise ValueError("envelope must be a dict")
    as_of, source = envelope.get("as_of"), envelope.get("source")
    if (
        not isinstance(as_of, str)
        or not as_of
        or not isinstance(source, str)
        or not source
    ):
        raise ValueError("envelope requires non-empty as_of and source strings")
    raw = envelope.get("warnings")
    if isinstance(raw, (list, tuple)):
        warnings = [str(item) for item in raw]
    else:
        warnings = [] if raw is None else [str(raw)]
    if envelope.get("stale") is True:
        warnings.append(STALE_WARNING)
    return {
        "title": title,
        "as_of": as_of,
        "source": source,
        "warnings": warnings,
        "rows": [],
        "summary": "",
    }


def _normalise_scope(scope: str) -> tuple[str, str, int]:
    key = "".join(str(scope or "").upper().split())
    if key in {"NIFTY", "NIFTY50"}:
        return "NIFTY50", "NIFTY 50", EXPECTED_MEMBERS["Nifty50"]
    if key in {"BANKNIFTY", "NIFTYBANK"}:
        return "BANKNIFTY", "BANKNIFTY", EXPECTED_MEMBERS["NiftyBank"]
    raise ValueError(f"unsupported breadth scope: {scope!r}")


def breadth_card(scope: str, envelope: dict[str, Any]) -> dict[str, Any]:
    """Build a deterministic breadth card from a movers envelope."""
    index_key, label, expected = _normalise_scope(scope)
    card = _shell(envelope, f"{label} breadth")
    data = envelope.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("stocks"), list):
        raise ValueError("movers envelope missing data.stocks list")
    actual = "".join(str(data.get("index") or "").upper().split())
    allowed = (
        {"NIFTY", "NIFTY50"} if index_key == "NIFTY50" else {"BANKNIFTY", "NIFTYBANK"}
    )
    if actual not in allowed:
        raise ValueError(
            f"scope {scope!r} does not match envelope index {data.get('index')!r}"
        )

    stocks = data["stocks"]
    changes: list[float] = []
    unpriced = 0
    for stock in stocks:
        change = stock.get("change_pct") if isinstance(stock, dict) else None
        if (
            isinstance(change, (int, float))
            and not isinstance(change, bool)
            and math.isfinite(change)
        ):
            changes.append(float(change))
        else:
            unpriced += 1
    total, priced = len(stocks), len(changes)
    up = sum(1 for change in changes if change > 0)
    down = sum(1 for change in changes if change < 0)
    flat = sum(1 for change in changes if change == 0)
    period = str(data.get("period") or "1D").upper()
    baseline_label = "Previous close" if period == "1D" else f"{period} start close"
    baseline_text = "previous close" if period == "1D" else f"{period} start close"
    card["rows"] = [
        {"label": "Period", "value": period},
        {"label": "Baseline", "value": baseline_label},
        {"label": "Advancing", "value": str(up)},
        {"label": "Declining", "value": str(down)},
        {"label": "Unchanged", "value": str(flat)},
        {"label": "Priced", "value": f"{priced}/{total}"},
        {"label": "Unpriced", "value": str(unpriced)},
    ]
    warnings = card["warnings"]
    if total != expected:
        warnings.append(
            f"Expected {expected} constituents for {label}; received {total}."
        )
    if unpriced:
        warnings.append(
            f"{unpriced} constituent(s) lack a usable price change and are excluded."
        )
    if total == 0:
        warnings.append("No constituents available for breadth.")
    fallback = any(
        any(
            term in warning.lower()
            for term in ("stored price", "last stored", "fallback")
        )
        for warning in warnings
    )
    if fallback:
        card["rows"].append({"label": "Prices", "value": "Stored fallback"})
    summary = (
        f"{up} of {priced} priced {label} constituents advanced from the {baseline_text}; "
        f"{down} declined, {flat} unchanged, {unpriced} unpriced."
    )
    as_of_dt = _parse_iso(card["as_of"], timezone.utc)
    if as_of_dt is not None:
        summary += f" As of {as_of_dt.astimezone(IST):%Y-%m-%d %H:%M} IST."
    if fallback:
        summary += " Stored fallback prices used."
    if envelope.get("stale") is True:
        summary += " Source is stale."
    card["summary"] = summary
    return card


def events_card(envelope: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Build a deterministic India economic events card from a calendar envelope."""
    if not isinstance(now, datetime):
        raise ValueError("now must be a datetime")
    card = _shell(envelope, "India economic events (IST)")
    data = envelope.get("data")
    if not isinstance(data, list):
        raise ValueError("calendar envelope missing data list")
    now_ist = now.replace(tzinfo=IST) if now.tzinfo is None else now.astimezone(IST)
    today = now_ist.date()
    seen: set[str] = set()
    exact: list[tuple[datetime, str, str]] = []
    dated: list[tuple[date, str, str]] = []
    invalid = duplicates = 0
    for event in data:
        if (
            not isinstance(event, dict)
            or str(event.get("country") or "").upper() != "IN"
        ):
            continue
        name = str(event.get("name") or "").strip()
        if not name:
            invalid += 1
            continue
        ident = event.get("id")
        key = (
            f"id:{ident}"
            if ident not in (None, "")
            else f"{name}|{event.get('time')}|{event.get('time_exact')}"
        )
        if event.get("time_exact") is True:
            when = _parse_exact(event.get("time"))
            if when is None:
                invalid += 1
                continue
            if when < now_ist:
                continue
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            exact.append((when, name, key))
        else:
            day = _date_only(event.get("time"))
            if day is None:
                invalid += 1
                continue
            if day < today:
                continue
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            dated.append((day, name, key))
    exact.sort(key=lambda item: (item[0], item[1].casefold(), item[2]))
    dated.sort(key=lambda item: (item[0], item[1].casefold(), item[2]))
    card["rows"] = [
        {"label": name, "value": f"{when:%Y-%m-%d %H:%M} IST"}
        for when, name, _ in exact
    ]
    card["rows"] += [
        {"label": name, "value": f"{day.isoformat()} - Time unavailable"}
        for day, name, _ in dated
    ]
    if invalid:
        warnings = card["warnings"]
        warnings.append(
            f"Ignored {invalid} invalid calendar entr{'y' if invalid == 1 else 'ies'}."
        )
    if duplicates:
        warnings = card["warnings"]
        warnings.append(
            f"Ignored {duplicates} duplicate calendar event{'s' if duplicates != 1 else ''}."
        )
    if not exact and not dated:
        summary = "No exact upcoming or date-only India economic events."
    else:
        parts = []
        if exact:
            suffix = "" if len(exact) == 1 else "s"
            parts.append(f"{len(exact)} exact upcoming India event{suffix}")
        if dated:
            suffix = "" if len(dated) == 1 else "s"
            parts.append(
                f"{len(dated)} date-only India event{suffix} (time unavailable)"
            )
        summary = "; ".join(parts) + "."
        if exact:
            when, name, _ = exact[0]
            summary += f" Next: {name} at {when:%Y-%m-%d %H:%M} IST."
    if envelope.get("stale") is True:
        summary += " Calendar source is stale."
    card["summary"] = summary
    return card

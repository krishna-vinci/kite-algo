"""Economic calendar from biquote, normalised."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from backend.market.cache import Fetched
from backend.market.deps import MarketDeps
from backend.market.envelope import MarketInputError, MarketResult

TTL_SECONDS = 15 * 60
MAX_RANGE_DAYS = 90
IMPORTANCE = ("high", "medium", "low", "none")


def normalize_event(raw: dict[str, Any]) -> dict[str, Any]:
    """Map one biquote event (camelCase) to the stable shape. Nulls stay ``None`` (never 0)."""
    time_exact = raw.get("timeMode") == "exact"
    when = raw.get("time")
    if when is not None and not time_exact:
        when = str(when)[:10]
    importance = raw.get("importance")
    return {
        "id": raw.get("id"),
        "time": when,
        "time_exact": time_exact,
        "period": raw.get("period"),
        "country": raw.get("countryCode"),
        "currency": raw.get("currency"),
        "name": raw.get("name"),
        "importance": str(importance).lower() if importance is not None else None,
        "type": raw.get("type"),
        "sector": raw.get("sector"),
        "unit": raw.get("unit"),
        "multiplier": raw.get("multiplier"),
        "digits": raw.get("digits"),
        "actual": raw.get("actual"),
        "forecast": raw.get("forecast"),
        "previous": raw.get("previous"),
        "revised_previous": raw.get("revisedPrevious"),
        "source_url": raw.get("sourceUrl"),
    }


def _csv(raw: str | None, allowed: tuple[str, ...] | None, upper: bool) -> list[str]:
    items = [p.strip() for p in (raw or "").split(",") if p.strip()]
    items = [p.upper() if upper else p.lower() for p in items]
    if allowed is not None:
        bad = [p for p in items if p not in allowed]
        if bad:
            raise MarketInputError(f"invalid value(s): {', '.join(bad)}")
    elif any(not (len(p) == 2 and p.isalpha()) for p in items):
        raise MarketInputError("countries must be 2-letter codes")
    return list(dict.fromkeys(items))


async def get_calendar(
    deps: MarketDeps,
    start: str | None = None,
    end: str | None = None,
    countries: str | None = "IN,US",
    importance: str | None = "high,medium",
) -> MarketResult:
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    try:
        from_d = date.fromisoformat(start) if start else today - timedelta(days=1)
        to_d = date.fromisoformat(end) if end else today + timedelta(days=7)
    except ValueError as exc:
        raise MarketInputError("from and to must be YYYY-MM-DD dates") from exc
    if from_d > to_d:
        raise MarketInputError("'from' must not be after 'to'")
    if (to_d - from_d).days > MAX_RANGE_DAYS:
        raise MarketInputError(f"range is limited to {MAX_RANGE_DAYS} days")
    country_list = _csv(countries, None, True)
    importance_list = _csv(importance, IMPORTANCE, False)

    params = {"from": from_d.isoformat(), "to": to_d.isoformat()}
    if country_list:
        params["countries"] = ",".join(country_list)
    # biquote rejects a multi-value importance filter: fetch all and filter locally.

    async def fetch() -> Fetched:
        events = [normalize_event(item) for item in await deps.biquote.events(params)]
        if importance_list:
            events = [e for e in events if e["importance"] in importance_list]
        if country_list:
            events = [e for e in events if e["country"] is None or str(e["country"]).upper() in country_list]
        events.sort(key=lambda e: (e["time"] or "", e["name"] or ""))
        return Fetched(events)

    key = f"calendar:{params['from']}:{params['to']}:{params.get('countries', '')}:{','.join(importance_list)}"
    result = await deps.cache.get_or_fetch(key, TTL_SECONDS, fetch, source="biquote")
    return MarketResult(result.data, "biquote", result.as_of, result.stale, result.warnings)

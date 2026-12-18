"""Read-only preview using the platform's imported exchange calendar."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from kite_algo_worker.cadence import IST, Trigger

from backend.strategies import market_session


def preview_cadence(trigger: dict, day: date) -> dict:
    spec = Trigger(**trigger)
    actual = day
    result = {"schema_version": 1, "kind": spec.kind, "exchange": spec.exchange,
              "timezone": spec.timezone, "intended_date": day.isoformat()}
    if spec.kind in {"weekly", "monthly"} and spec.holiday != "skip":
        result["holiday_shift_limit_days"] = market_session.NEXT_OPEN_LOOKAHEAD_DAYS
    for _ in range(market_session.NEXT_OPEN_LOOKAHEAD_DAYS + 1):
        try:
            window = market_session.verified_session_window(spec.exchange, actual)
        except Exception:
            return {**result, "status": "calendar_unavailable"}
        if window:
            break
        if spec.holiday == "skip":
            return {**result, "status": "holiday"}
        actual += timedelta(days=1 if spec.holiday == "next" else -1)
    else:
        return {**result, "status": "no_session_in_window"}

    opens, closes = (datetime.combine(actual, clock, IST) for clock in window)
    first = opens + timedelta(seconds=spec.open_offset_seconds)
    cutoff = closes - timedelta(seconds=spec.close_buffer_seconds)
    if first >= cutoff:
        return {**result, "status": "empty_window"}
    year, week, _ = day.isocalendar()
    period_key = {"daily": f"daily:{day.isoformat()}", "weekly": f"weekly:{year}-W{week:02}",
                  "monthly": f"monthly:{day:%Y-%m}"}.get(spec.kind)
    step = spec.step_seconds
    slots = (int((cutoff - first).total_seconds()) + step - 1) // step if step else (1 if period_key else None)
    if spec.catch_up_seconds:
        catch_up_until = min(cutoff, first + timedelta(seconds=spec.catch_up_seconds))
        result["catch_up_until"] = catch_up_until.astimezone(timezone.utc).isoformat()
    return {
        **result, "status": "ready", "session_date": actual.isoformat(), "period_key": period_key,
        "first_at": first.astimezone(timezone.utc).isoformat(), "cutoff": cutoff.astimezone(timezone.utc).isoformat(),
        "step_seconds": step, "slot_count": slots,
    }

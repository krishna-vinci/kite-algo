"""Owner-facing wording for durable strategy events."""

from collections.abc import Mapping

_REASONS = {
    "HOSTED_ATTEMPT_STOPPED": "The strategy run stopped before it could finish.",
    "OPTION_EXPIRY_CUTOFF_PASSED": "The order came too late for this option expiry.",
    "ORDER_REJECTED": "The broker rejected the order.",
    "LIVE_LIMIT_PRICE_BOUND_EXCEEDED": "The price moved outside the allowed limit, so the order was refused.",
    "BROKER_POSITION_ABSENT": "The broker has no position for this order to close.",
    "STAGE_FILLS_PENDING": "The app is still checking which exit orders filled.",
    "KITE_WRITE_OUTCOME_UNKNOWN": "The broker has not confirmed whether it accepted an order.",
    "STAGE_SEND_UNKNOWN": "The broker has not confirmed whether it accepted an exit order.",
    "INSTRUMENT_NOT_FOUND": "The app could not find the instrument for this order.",
    "RUNNER_DOWN": "The scheduled run was missed while the app was down.",
    "MISFIRE": "The scheduled run was missed while the app was down.",
    "SLOT_MISSED": "The scheduled run missed its trading window.",
}


def reason_text(reason, *, fallback="The app recorded a problem with this run."):
    if isinstance(reason, Mapping):
        reason = reason.get("rejection_reason") or reason.get("code") or reason.get("reason")
    value = str(reason or "").strip()
    upper = value.upper()
    for code, sentence in _REASONS.items():
        if code in upper:
            return sentence
    if "IS ENTERED" in upper and "ALL LEGS ARE FILLED" in upper:
        return "The option trade entered. All legs are filled."
    if "INSTRUMENT" in upper and ("NOT FOUND" in upper or "COULD NOT FIND" in upper):
        return _REASONS["INSTRUMENT_NOT_FOUND"]
    if "MISSED" in upper and ("DOWN" in upper or "OFFLINE" in upper):
        return _REASONS["RUNNER_DOWN"]
    return fallback


_MISSED = {_REASONS["RUNNER_DOWN"], _REASONS["SLOT_MISSED"]}


def is_missed_run(reason) -> bool:
    """True when the reason only says a scheduled run was missed."""
    return reason_text(reason, fallback="") in _MISSED

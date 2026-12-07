"""Ordering and attribution limits for account close."""

from collections import defaultdict


def phase_of(position, instrument):
    if instrument.instrument_type in {"CE", "PE"}:
        return 1 if position.quantity < 0 else 3
    return 2


def attributable_quantities(books, broker_quantity):
    """Reserve equally sized long and short books before assigning any venue reduction."""
    totals = defaultdict(int)
    for book in books:
        quantity = book["quantity"]
        totals[quantity > 0] += abs(quantity)
    reserved = min(totals[True], totals[False])
    offset = {True: reserved, False: reserved}
    remaining = abs(broker_quantity)
    result = []
    retained = {}
    for book in sorted(books, key=lambda row: row["strategy_id"]):
        quantity = book["quantity"]
        sign = quantity > 0
        matched = min(offset[sign], abs(quantity))
        offset[sign] -= matched
        retained[book["strategy_id"]] = matched
        if quantity and broker_quantity and sign == (broker_quantity > 0):
            quantity = min(remaining, abs(quantity) - matched)
            if quantity:
                result.append((book, quantity))
                remaining -= quantity
    return result, reserved, retained


def next_reduction_attempt(previous):
    """The caller must keep the previous identity until its broker work is settled."""
    if previous is None:
        return 1
    attempt = previous["attempt"]
    retryable = previous["state"] in {"blocked", "exhausted", "mismatch", "sign_changed"} or (
        previous["state"] == "noop" and (previous.get("last_error") or {}).get("code") == "BROKER_POSITION_ABSENT"
    )
    if retryable and previous["accounting_complete"]:
        return attempt + 1
    return attempt

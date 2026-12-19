from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Sizing:
    outcome: Literal["send", "noop", "mismatch", "sign_changed", "sub_lot"]
    quantity: int
    side: str | None
    reason: str
    option_turnover: tuple[int, int] | None = None


def unreserved_quantity(quantity: int, retained: int) -> int:
    return (1 if quantity > 0 else -1) * max(0, abs(quantity) - retained)


def size_reduction(
    *,
    remaining_target: int | None,
    own: int,
    broker: int,
    original_side: str | None,
    lot_size: int,
    attributed: bool,
) -> Sizing:
    """Size one reduction without reading a broker, clock, or audit store."""
    if lot_size <= 0:
        raise ValueError("lot_size must be positive")
    if remaining_target is not None and remaining_target < 0:
        raise ValueError("remaining_target must not be negative")
    if original_side is not None:
        original_side = str(original_side).upper()
        if original_side not in {"BUY", "SELL"}:
            raise ValueError("original_side must be BUY or SELL")

    if remaining_target == 0:
        return Sizing("noop", 0, None, "remaining target is zero")

    effective_own = own if attributed else broker
    if effective_own == 0:
        return Sizing("noop", 0, None, "own position is flat")
    if broker == 0:
        return Sizing("noop", 0, None, "broker position is flat")

    if (effective_own > 0) != (broker > 0):
        return Sizing("mismatch", 0, None, "own and broker position signs differ")

    closing_side = "SELL" if effective_own > 0 else "BUY"
    if original_side is not None and closing_side != original_side:
        return Sizing("sign_changed", 0, None, "position sign changed from original closing side")

    available = min(abs(effective_own), abs(broker))
    if remaining_target is not None:
        available = min(available, remaining_target)
    quantity = (available // lot_size) * lot_size
    if quantity <= 0:
        return Sizing("sub_lot", 0, None, "sized quantity is below one lot")

    return Sizing("send", quantity, closing_side, "sized reduction")


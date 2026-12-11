"""Read-only Kite basket margin shared by option approvals and paper fills."""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any


def finite_amount(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def basket_margin(kite: Any, orders: list[dict[str, Any]], *, consider_positions: bool) -> tuple[Decimal, Decimal]:
    """Return the initial requirement and the final margin for a hedge-first basket."""
    orders = sorted(orders, key=lambda order: order["transaction_type"] != "BUY")
    result = kite.basket_order_margins(orders, consider_positions=consider_positions, mode="compact")
    totals = {}
    for key in ("initial", "final"):
        segment = result.get(key) if isinstance(result, Mapping) else None
        amount = finite_amount(segment.get("total")) if isinstance(segment, Mapping) else None
        totals[key] = amount if amount is not None and amount >= 0 else None
    final = totals["final"]
    if final is None:
        raise ValueError("Kite basket final margin is missing or invalid")
    initial = totals["initial"]
    return (initial if initial is not None else final), final


def system_kite_client(session_factory: Any) -> Any | None:
    from backend.broker_api.session.kite_session import build_kite_client, get_system_access_token

    with session_factory() as session:
        token = get_system_access_token(session)
    return build_kite_client(token, session_id="system") if token else None

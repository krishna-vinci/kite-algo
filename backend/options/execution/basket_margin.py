"""Read-only Kite basket margin shared by option approvals and paper fills."""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from threading import Lock
from time import monotonic, sleep
from typing import Any, Callable, TypeVar


_T = TypeVar("_T")
_margin_read_lock = Lock()
_last_margin_read = float("-inf")


def read_kite_margin(read: Callable[[], _T]) -> _T:
    """Share one broker call per second across the basket margin read path."""
    global _last_margin_read
    with _margin_read_lock:
        delay = _last_margin_read + 1 - monotonic()
        if delay > 0:
            sleep(delay)
        _last_margin_read = monotonic()
        return read()


def finite_amount(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def basket_margin(kite: Any, orders: list[dict[str, Any]], *, consider_positions: bool) -> tuple[Decimal, Decimal]:
    """Return the initial requirement and the final margin for a hedge-first basket."""
    orders = sorted(orders, key=lambda order: order["transaction_type"] != "BUY")
    result = read_kite_margin(
        lambda: kite.basket_order_margins(orders, consider_positions=consider_positions, mode="compact")
    )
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

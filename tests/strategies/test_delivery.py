"""Hosted delivery authority is proven independently of the day position."""

from datetime import date

import pytest

from backend.broker_api.orders.writer import OrderNotSent
from backend.strategies.delivery import (
    AUTHORITY_REQUIRED, INVENTORY_CONFLICT, PENDING_ORDER, _check_holding, _check_orders,
)

TODAY = date(2026, 12, 18)
HOLDING = dict(
    exchange="NSE", tradingsymbol="SYNTH", instrument_token=123, quantity=8, realised_quantity=8,
    t1_quantity=2, used_quantity=1, collateral_quantity=2, opening_quantity=10,
    authorised_date="2026-12-18 09:30:00", authorised_quantity=6,
)


def check(**changes):
    _check_holding(
        {**HOLDING, **changes}, {}, exchange="NSE", symbol="SYNTH", token=123,
        quantity=5, attributed=10, today=TODAY,
    )


def test_settled_unpledged_unused_units_and_same_day_authority_are_required():
    check()
    for field in ("used_quantity", "collateral_quantity", "t1_quantity"):
        changes = {field: HOLDING[field] + 1}
        if field == "t1_quantity":
            changes["quantity"] = 7
        with pytest.raises(OrderNotSent, match=INVENTORY_CONFLICT):
            check(**changes)
    for invalid in ({"authorised_quantity": 5}, {"authorised_date": None}, {"authorised_date": "2026-12-17"}):
        with pytest.raises(OrderNotSent, match=AUTHORITY_REQUIRED):
            check(**invalid)


def test_opposite_exchange_resting_orders_and_unresolved_gtts_are_blockers():
    order = {"exchange": "BSE", "tradingsymbol": "SYNTH", "status": "OPEN"}
    trigger = {"status": "active", "orders": [order]}
    _check_orders([{**order, "status": "COMPLETE"}], [{**trigger, "status": "cancelled"}], "SYNTH")
    for orders, triggers in (([order], []), ([], [trigger]), ([], [{"status": "active", "orders": []}])):
        with pytest.raises(OrderNotSent, match=PENDING_ORDER):
            _check_orders(orders, triggers, "SYNTH")


def test_sale_cannot_use_undelivered_units_or_another_setups_settled_inventory():
    for changes in ({"realised_quantity": 7}, {"short_quantity": 1}):
        with pytest.raises(OrderNotSent, match=INVENTORY_CONFLICT):
            check(**changes)
    with pytest.raises(OrderNotSent, match=INVENTORY_CONFLICT):
        _check_holding(HOLDING, {}, exchange="NSE", symbol="SYNTH", token=123, quantity=5,
                       attributed=10, peer_units=1, today=TODAY)

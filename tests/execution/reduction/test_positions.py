from __future__ import annotations

import asyncio

import pytest

from backend.execution.reduction.models import BrokerPosition
from backend.execution.reduction.positions import PositionsUnavailable, read_positions


class FakeKite:
    def __init__(self, payload=None, error: Exception | None = None):
        self.payload = payload
        self.error = error
        self.calls = 0

    def positions(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.payload


def position(**overrides):
    row = {
        "exchange": "NSE",
        "tradingsymbol": "ITC",
        "instrument_token": 408065,
        "product": "MIS",
        "quantity": 2,
        "day_buy_quantity": 5,
        "day_sell_quantity": 3,
    }
    row.update(overrides)
    return row


def test_read_positions_returns_validated_rows_by_coordinate():
    kite = FakeKite({"net": [position(quantity=2.0, day_buy_quantity=5.0, day_sell_quantity=3.0)]})

    result = asyncio.run(read_positions(kite))

    assert result == {
        ("NSE", "ITC", "MIS"): BrokerPosition(
            exchange="NSE",
            tradingsymbol="ITC",
            instrument_token=408065,
            product="MIS",
            quantity=2,
            day_buy_quantity=5,
            day_sell_quantity=3,
        )
    }
    assert kite.calls == 1


def test_empty_net_list_is_a_valid_flat_account():
    assert asyncio.run(read_positions(FakeKite({"net": []}))) == {}


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"net": None},
        {"net": "not-a-list"},
        {"net": [None]},
    ],
)
def test_malformed_payloads_are_unavailable(payload):
    with pytest.raises(PositionsUnavailable):
        asyncio.run(read_positions(FakeKite(payload)))


@pytest.mark.parametrize(
    "missing",
    ["exchange", "tradingsymbol", "product", "quantity"],
)
def test_rows_missing_required_fields_are_unavailable(missing):
    row = position()
    del row[missing]

    with pytest.raises(PositionsUnavailable):
        asyncio.run(read_positions(FakeKite({"net": [row]})))


@pytest.mark.parametrize("field", ["quantity", "day_buy_quantity", "day_sell_quantity"])
@pytest.mark.parametrize("value", [True, float("nan"), 1.5, "10"])
def test_bool_nan_and_non_integral_quantities_are_unavailable(field, value):
    with pytest.raises(PositionsUnavailable):
        asyncio.run(read_positions(FakeKite({"net": [position(**{field: value})]})))


def test_duplicate_coordinates_are_unavailable():
    payload = {"net": [position(instrument_token=1), position(instrument_token=2)]}

    with pytest.raises(PositionsUnavailable):
        asyncio.run(read_positions(FakeKite(payload)))


def test_broker_errors_are_wrapped_with_the_original_cause():
    failure = RuntimeError("kite unavailable")

    with pytest.raises(PositionsUnavailable) as raised:
        asyncio.run(read_positions(FakeKite(error=failure)))

    assert raised.value.__cause__ is failure


def test_a_holding_sold_today_is_not_counted_twice():
    """Kite rows from 9 Dec 2026: 10 settled + 1 T1, one sold at 09:30."""
    import asyncio
    from types import SimpleNamespace

    from backend.execution.reduction.positions import BrokerPosition, cnc_sellable

    row = dict(exchange="NSE", tradingsymbol="NIFTYBEES", instrument_token=2707457, t1_quantity=1, collateral_quantity=0)
    sold = BrokerPosition(exchange="NSE", tradingsymbol="NIFTYBEES", product="CNC", instrument_token=2707457,
                          quantity=-1, day_buy_quantity=0, day_sell_quantity=1)
    positions = {("NSE", "NIFTYBEES", "CNC"): sold}

    def sellable(**holding):
        kite = SimpleNamespace(holdings=lambda: [dict(row, **holding)])
        return asyncio.run(cnc_sellable(kite, "NSE", "NIFTYBEES", 2707457, positions))

    # Kite already lowered the quantity.
    assert sellable(quantity=9, used_quantity=1, opening_quantity=11) == 10
    # Kite has not lowered it yet: the sale is still taken off once.
    assert sellable(quantity=10, used_quantity=1, opening_quantity=11) == 10
    # No opening quantity reported: the old rule.
    assert sellable(quantity=10, used_quantity=1) == 10

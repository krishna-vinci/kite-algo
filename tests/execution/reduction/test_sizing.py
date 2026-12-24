from __future__ import annotations

import pytest

from backend.execution.reduction.sizing import size_reduction


@pytest.mark.asyncio
async def test_owner_option_rechecks_sibling_before_buyback_without_changing_account_close(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from backend.execution.reduction.executor import ReductionBlocked, ReductionExecutor
    from backend.execution.reduction.option_stage import OWNER_OPTION_REDUCTION
    from backend.options.protection import shared_exit

    coordinate = ("NFO", "OPTION", "NRML")
    peers = Mock(side_effect=[set(), {coordinate}, OSError()])
    monkeypatch.setattr(shared_exit, "overlapping_contracts", peers)
    op = dict(exchange="NFO", tradingsymbol="OPTION", product="NRML", instrument_token=42,
              account_id="kite:A", strategy_id="stg-A", parent_id="opt-A", authority_kind=OWNER_OPTION_REDUCTION,
              retained_own_qty=0, target_qty=65, filled_qty=0, close_side="BUY")
    kite = SimpleNamespace(positions=lambda: {"net": [
        dict(op, quantity=-65, day_buy_quantity=65, day_sell_quantity=130),
    ]})
    instrument = SimpleNamespace(instrument_type="PE", lot_size=65)
    executor = ReductionExecutor(session_factory=nullcontext, kite_for_account=None, orders_service=None,
                                 attribution_service=None, catalog=Mock())
    executor._own_quantity = AsyncMock(return_value=-65)
    executor.store.accounted_today = Mock(return_value=0)

    assert (await executor._sizing(op, kite, instrument))[0].quantity == 65
    with pytest.raises(ReductionBlocked, match="OPTION_CONTRACT_OWNERSHIP_CONFLICT"):
        await executor._sizing(op, kite, instrument, placement_tag="queued")
    peers.assert_called_with(None, account_id="kite:A", coordinates={coordinate},
                             strategy_id="stg-A", option_run_id="opt-A")
    with pytest.raises(ReductionBlocked, match="STRATEGY_BOOK_UNAVAILABLE"):
        await executor._sizing(op, kite, instrument, placement_tag="queued")
    account = dict(op, authority_kind="account_close", parent_id="ac_1")
    assert (await executor._sizing(account, kite, instrument))[0].quantity == 65
    assert peers.call_count == 3


@pytest.mark.parametrize(
    "remaining,own,broker,original_side,lot_size,attributed,outcome,quantity,side",
    [
        (None, 10, 10, None, 1, True, "send", 10, "SELL"),
        (None, 10, 4, None, 1, True, "send", 4, "SELL"),
        (4, 10, 10, None, 1, True, "send", 4, "SELL"),
        (2, 10, 10, "SELL", 1, True, "send", 2, "SELL"),
        (None, 0, 10, None, 1, True, "noop", 0, None),
        (None, 10, 0, None, 1, True, "noop", 0, None),
        (None, 10, -3, None, 1, True, "mismatch", 0, None),
        (None, -50, -50, None, 50, True, "send", 50, "BUY"),
        (None, -75, -75, None, 50, True, "send", 50, "BUY"),
        (None, -25, -25, None, 50, True, "sub_lot", 0, None),
        (None, 0, 7, None, 1, False, "send", 7, "SELL"),
        (5, 10, -2, "SELL", 1, True, "mismatch", 0, None),
        (5, 3, 3, "BUY", 1, True, "sign_changed", 0, None),
    ],
)
def test_sizing_table(
    remaining,
    own,
    broker,
    original_side,
    lot_size,
    attributed,
    outcome,
    quantity,
    side,
):
    result = size_reduction(
        remaining_target=remaining,
        own=own,
        broker=broker,
        original_side=original_side,
        lot_size=lot_size,
        attributed=attributed,
    )

    assert (result.outcome, result.quantity, result.side) == (outcome, quantity, side)
    assert result.reason


@pytest.mark.parametrize("lot_size", [0, -1])
def test_lot_size_must_be_positive(lot_size):
    with pytest.raises(ValueError):
        size_reduction(
            remaining_target=None,
            own=10,
            broker=10,
            original_side=None,
            lot_size=lot_size,
            attributed=True,
        )


def test_remaining_target_must_not_be_negative():
    with pytest.raises(ValueError):
        size_reduction(
            remaining_target=-1,
            own=10,
            broker=10,
            original_side=None,
            lot_size=1,
            attributed=True,
        )


def test_zero_remaining_target_is_a_noop():
    result = size_reduction(
        remaining_target=0,
        own=10,
        broker=-3,
        original_side="SELL",
        lot_size=1,
        attributed=True,
    )

    assert (result.outcome, result.quantity, result.side) == ("noop", 0, None)


def test_short_target_smaller_than_one_lot_is_sub_lot():
    result = size_reduction(
        remaining_target=20,
        own=-20,
        broker=-20,
        original_side="BUY",
        lot_size=50,
        attributed=True,
    )

    assert (result.outcome, result.quantity, result.side) == ("sub_lot", 0, None)


@pytest.mark.parametrize(
    "remaining,own,broker,lot_size",
    [
        (8, 10, 12, 1),
        (100, 10, 4, 1),
        (100, -75, -90, 25),
        (0, 100, 100, 1),
    ],
)
def test_result_never_exceeds_the_smallest_available_quantity(remaining, own, broker, lot_size):
    result = size_reduction(
        remaining_target=remaining,
        own=own,
        broker=broker,
        original_side=None,
        lot_size=lot_size,
        attributed=True,
    )

    if result.outcome == "send":
        remaining_cap = remaining if remaining is not None else abs(own)
        assert 0 < result.quantity <= min(abs(own), abs(broker), remaining_cap)


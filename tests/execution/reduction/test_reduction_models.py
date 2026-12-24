from __future__ import annotations

from dataclasses import FrozenInstanceError, fields

import pytest

from backend.execution.reduction.models import ReductionAuthority, ReductionResult, ReductionTarget


def test_reduction_target_fields_include_optional_approved_closing_side():
    assert [field.name for field in fields(ReductionTarget)] == [
        "account_id",
        "exchange",
        "tradingsymbol",
        "instrument_token",
        "product",
        "target_qty",
        "strategy_id",
        "run_id",
        "close_side",
        "retained_own_qty",
    ]


def test_reduction_authority_fields_match_the_spec():
    assert [field.name for field in fields(ReductionAuthority)] == [
        "kind",
        "operation_id",
        "parent_id",
        "actor",
        "reason",
    ]


def test_reduction_result_fields_match_the_spec():
    assert [field.name for field in fields(ReductionResult)] == [
        "status",
        "remaining",
        "orders",
        "detail",
    ]


def test_reduction_contracts_are_immutable():
    target = ReductionTarget(
        account_id="kite:A",
        exchange="NSE",
        tradingsymbol="ITC",
        instrument_token=408065,
        product="MIS",
        target_qty=None,
        strategy_id=None,
        run_id=None,
    )

    with pytest.raises(FrozenInstanceError):
        target.product = "CNC"


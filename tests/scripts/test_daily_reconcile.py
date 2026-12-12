from datetime import date

import pytest

from scripts.daily_reconcile import build_report, compare_claims, compare_fills, compare_orders, compare_positions


DAY = date(2026, 12, 14)
POSITION = {"exchange": "NFO", "tradingsymbol": "NIFTY26DEC25100CE", "product": "NRML"}
ORDER = {
    **POSITION, "transaction_type": "BUY", "order_id": "one",
    "quantity": 65, "filled_quantity": 65, "status": "COMPLETE",
}
FILL = {
    **POSITION, "transaction_type": "BUY", "trade_id": "trade-one", "order_id": "one",
    "quantity": 65, "price": 17.75,
}
CLAIM = {
    **POSITION, "transaction_type": "BUY", "claim_id": "claim-one",
    "broker_order_id": "one", "order_ids": ["one"], "filled_quantity": 65, "quantity": 65,
    "fills_accounted_quantity": 65, "broker_status": "COMPLETE", "state": "terminal",
    "autoslice": False, "in_day": True,
}


def test_orders_report_missing_ids_and_different_fields():
    app = [ORDER, {**ORDER, "order_id": "app-only"}]
    kite = [{**ORDER, "status": "OPEN", "filled_quantity": 0}, {**ORDER, "order_id": "manual-order"}]

    result = compare_orders(app, kite)

    assert [row["order_id"] for row in result["app_only"]] == ["app-only"]
    assert [row["order_id"] for row in result["kite_only"]] == ["manual-order"]
    assert result["different"] == [{
        "order_id": "one",
        "fields": {"status": {"app": "COMPLETE", "kite": "OPEN"}, "filled_quantity": {"app": 65, "kite": 0}},
    }]


def test_fills_compare_by_trade_id_with_quantity_and_price():
    app = [FILL]
    kite = [{**FILL, "quantity": 50, "price": 17.5}, {**FILL, "trade_id": "trade-two", "quantity": 15}]

    assert compare_fills(app, kite) == {
        "app_only": [],
        "kite_only": [kite[1]],
        "different": [{
            "trade_id": "trade-one",
            "fields": {"quantity": {"app": 65, "kite": 50}, "price": {"app": 17.75, "kite": 17.5}},
        }],
    }


def test_duplicate_ids_fail_instead_of_overwriting_evidence():
    with pytest.raises(ValueError, match="duplicate"):
        compare_fills([FILL], [FILL, FILL])


def test_autoslice_claim_uses_physical_orders_and_ignores_parent_envelope():
    claim = {
        **CLAIM, "broker_order_id": "parent", "order_ids": ["one", "two"],
        "autoslice": True, "quantity": 130, "filled_quantity": 130, "broker_status": None,
    }
    parent = {**ORDER, "order_id": "parent", "quantity": 130, "filled_quantity": 0, "status": "OPEN"}
    children = [{**ORDER, "autoslice_parent_id": "parent"}, {
        **ORDER, "order_id": "two", "autoslice_parent_id": "parent",
    }]
    assert compare_claims([claim], [parent, *children]) == []

    result = compare_claims([claim], [parent, children[0], {**children[1], "order_id": "three"}])
    assert result[0]["missing_orders"] == ["two"]
    assert result[0]["unlinked_slices"] == ["three"]


def test_claim_compares_status_and_totals_against_broker():
    result = compare_claims([CLAIM], [{**ORDER, "quantity": 130, "filled_quantity": 0, "status": "OPEN"}])

    assert result[0]["totals"] == {
        "quantity": {"app": 65, "kite": 130}, "filled_quantity": {"app": 65, "kite": 0},
    }
    assert result[0]["order_fields"] == {"one": {"status": {"app": "COMPLETE", "kite": "OPEN"}}}
    assert result[0]["working_orders"] == ["one"]


def test_positions_sum_signed_strategy_books_and_independent_manual_quantities():
    strategy = [{**POSITION, "quantity": -130}, {**POSITION, "quantity": 65}]
    manual = [{**POSITION, "quantity": -65}]
    kite = [{**POSITION, "quantity": -130}, {**POSITION, "product": "MIS", "quantity": 65}]

    intraday, carried = compare_positions(strategy, manual, kite)

    assert intraday == {
        **POSITION, "product": "MIS", "strategy_quantity": 0, "manual_quantity": 0,
        "app_quantity": 0, "kite_quantity": 65, "delta": -65,
    }
    assert carried == {
        **POSITION, "strategy_quantity": -65, "manual_quantity": -65,
        "app_quantity": -130, "kite_quantity": -130, "delta": 0,
    }


def test_position_without_broker_row_compares_against_zero():
    result = compare_positions([{**POSITION, "quantity": 65}], [], [])
    assert result[0]["delta"] == 65


def test_report_status_counts_outstanding_work_even_when_book_matches():
    kite = {"account_id": "kite:test", "orders": [ORDER], "fills": [FILL], "positions": []}
    app = {
        **kite, "strategy_books": [], "manual_book": [], "unfinished_option_runs": [], "expired_leases": [],
        "claims": [CLAIM, {**CLAIM, "claim_id": "unsent", "state": "not_sent", "broker_order_id": None}],
    }
    assert build_report(DAY, app, kite)["status"] == "PASS"

    app["claims"] += [
        {**CLAIM, "claim_id": "old-unknown", "state": "unknown", "in_day": False},
        {**CLAIM, "claim_id": "unaccounted", "fills_accounted_quantity": 0},
    ]
    app["unfinished_option_runs"] = [{"strategy_run_id": "run", "status": "partial_exit"}]
    app["expired_leases"] = [{"id": "job", "status": "running"}]
    result = build_report(DAY, app, kite)

    assert result["status"] == "MISMATCH"
    assert result["counts"] == {
        "orders": 0, "fills": 0, "claim_orders": 0, "positions": 0,
        "unfinished_option_runs": 1, "open_claims": 2, "expired_leases": 1,
    }
    assert [row["claim_id"] for row in result["open_claims"]] == ["old-unknown", "unaccounted"]


def test_report_rejects_account_mismatch():
    with pytest.raises(ValueError, match="account mismatch"):
        build_report(DAY, {"account_id": "kite:test"}, {"account_id": "kite:other"})

import random

import pytest

from backend.execution.reduction.ordering import attributable_quantities, next_reduction_attempt


def test_offsets_and_order_caps_for_random_books():
    rng = random.Random(619)
    for _ in range(300):
        broker = start = rng.randint(-20, 20)
        books = [{"strategy_id": str(i), "quantity": rng.randint(-20, 20)} for i in range(rng.randrange(5))]
        assigned, offset, retained = attributable_quantities(books, broker)
        assert offset == min(sum(max(0, row["quantity"]) for row in books),
                             sum(max(0, -row["quantity"]) for row in books))
        sent = []
        for book, quantity in assigned:
            assert book["quantity"] * start > 0
            assert quantity + retained[book["strategy_id"]] <= abs(book["quantity"])
            signed = quantity if start < 0 else -quantity
            assert abs(signed) <= abs(broker)
            broker += signed
            sent.append(signed)
        if broker:
            sent.append(-broker)
        assert sum(map(abs, sent)) == abs(start)
        assert start + sum(sent) == 0


@pytest.mark.parametrize("state,accounted,expected", [
    ("working", True, 2), ("uncertain", False, 2), ("uncertain", True, 2), ("blocked", False, 2),
    ("blocked", True, 3), ("exhausted", True, 3), ("closed", True, 2),
])
def test_retry_number_needs_final_accounting(state, accounted, expected):
    assert next_reduction_attempt(dict(attempt=2, state=state, accounting_complete=accounted)) == expected


def test_account_close_confirmation_is_bound_to_owner_digest_and_expiry():
    from backend.execution.reduction.account_close import confirmation, confirmed

    preview = {"positions": [{"quantity": -7}], "orders": [], "books": []}
    token = confirmation(preview, "kite:A", "owner", 100, "secret")
    assert confirmed(token, preview, "kite:A", "owner", 220, "secret")
    assert not confirmed(token, preview, "kite:A", "owner", 221, "secret")
    assert not confirmed(token, preview, "kite:A", "another", 100, "secret")
    for field, replacement in (("positions", [{"quantity": 7}]), ("orders", [{"order_id": "1"}]),
                               ("books", [{"quantity": 3}])):
        assert not confirmed(token, {**preview, field: replacement}, "kite:A", "owner", 100, "secret")

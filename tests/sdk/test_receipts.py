"""Outcome mapping over documented receipt shapes, and the read-only neutral study."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kite_algo_worker.hosted import load_strategy_main
from kite_algo_worker.receipts import fill_outcome, outcome

EXECUTED = {"request_id": "r", "status": "executed", "terminal": True}


@pytest.mark.parametrize(("receipt", "state"), [
    (None, "unknown"),
    ({"request_id": "r", "status": "awaiting_approval"}, "awaiting_approval"),
    ({"request_id": "r", "status": "queued"}, "pending"),
    ({"request_id": "r", "status": "dispatching"}, "pending"),
    (EXECUTED, "pending"),
    ({"request_id": "r", "status": "refused", "refusal_code": "X"}, "refused"),
    ({"request_id": "r", "status": "rejected"}, "refused"),
    ({"request_id": "r", "status": "dispatch_unresolved", "terminal": True,
      "refusal_code": "KITE_WRITE_OUTCOME_UNKNOWN"}, "unknown"),
    ({"request_id": "r", "status": "new_status"}, "unknown"),
    ({"refusal": {"rejection_reason": "CAPACITY_EXCEEDED"}, "execution_request": None}, "refused"),
    ({"proposal": {}, "execution_request": {"request_id": "r", "status": "queued"}}, "pending"),
    ({"status": "delivered", "proposal_result": {"status": "validated"}}, "observed"),
    ({"status": "delivered", "proposal_result": {"status": "refused"}}, "refused"),
    ({"status": "delivered"}, "unknown"),
    ({"status": "noop"}, "skipped"),
    ({"status": "skipped", "reason": "stale_input"}, "skipped"),
    ({"status": "warming"}, "skipped"),
])
def test_receipts_never_imply_fills(receipt, state):
    assert outcome(receipt).state == state


def book(units, pending=(), coverage="known", **extra):
    row = dict(exchange="NSE", tradingsymbol="A", product="CNC", net_quantity=units, **extra)
    return {"coverage": coverage, "pending": list(pending), "positions": [row]}


@pytest.mark.parametrize(("work", "state"), [
    (book(10), "complete"),
    (book(10, pending=[{}]), "pending"),
    (book(6), "partial"),
    (book(2), "unknown"),
    (book(2, pending=[{}]), "pending"),
    (book(11), "unknown"),
    (book(10, coverage="unknown"), "unknown"),
    (book(10, unresolved_reason="x"), "unknown"),
    (None, "unknown"),
])
def test_fills_come_only_from_a_known_book(work, state):
    assert fill_outcome(EXECUTED, work, before={"NSE:A": 2}, target={"NSE:A": 10}).state == state


def test_book_cannot_override_an_unexecuted_receipt():
    refused = {"request_id": "r", "status": "refused"}
    assert fill_outcome(refused, book(10), before={"NSE:A": 2}, target={"NSE:A": 10}).state == "refused"
    assert fill_outcome(None, book(10), before={"NSE:A": 2}, target={"NSE:A": 10}).state == "unknown"


@pytest.mark.parametrize(("age", "expected"), [(0, "Observed"), (60, "Blocked")])
def test_neutral_watch_reports_and_never_proposes(age, expected):
    main = load_strategy_main(str(Path(__file__).resolve().parents[2] / "sdk/python/examples/neutral_watch.py"))
    now = datetime.now(timezone.utc)
    stamp = (now - timedelta(seconds=age)).isoformat()
    legs = [{"exchange": "NFO", "symbol": f"NIFTY{kind}", "side": "SELL", "quantity": 75, "updated_at": stamp,
             "book": {"bid": 100, "ask": 101, "bid_qty": 150, "ask_qty": 150}} for kind in ("CE", "PE")]
    preview = {"legs": legs, "updated_at": stamp, "expiry": (now + timedelta(days=7)).date().isoformat(),
               "net_greeks": {"delta": 1, "gamma": -.1, "theta": 500, "vega": -300},
               "net_premium": {"type": "credit", "amount_inr": 15000}}
    quotes = [{"symbol": f"NFO:{leg['symbol']}", "received_at": stamp, "is_stale": False} for leg in legs]
    ctx = SimpleNamespace(
        execution_mode="paper", params={"structure": "example"}, positive_int=lambda *a, **k: 1,
        client=SimpleNamespace(options=SimpleNamespace(preview_strategy=Mock(return_value=preview))),
        quotes=lambda _: {"quotes": quotes, "missing": []}, report=Mock(),
    )
    assert main(ctx) == 0
    assert ctx.report.call_args.kwargs["summary"].startswith(expected)

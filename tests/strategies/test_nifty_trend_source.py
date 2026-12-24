from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from examples.hosted_platform import nifty_trend as strategy

TODAY = date(2026, 12, 8)


def _candles(closes, last=TODAY - timedelta(days=1)):
    return [{"ts": f"{last - timedelta(days=len(closes) - 1 - i)}T00:00:00+05:30", "close": close}
            for i, close in enumerate(closes)]


def test_trend_uses_completed_and_recent_sessions_only():
    rising, falling = [100 + i for i in range(60)], [200 - i for i in range(60)]
    assert strategy.trend_is_up(_candles(rising), TODAY, 20) is True
    assert strategy.trend_is_up(_candles(falling), TODAY, 20) is False
    today_spike = [{"ts": f"{TODAY}T00:00:00+05:30", "close": 9999}]
    assert strategy.trend_is_up(_candles(falling) + today_spike, TODAY, 20) is False
    assert strategy.trend_is_up(_candles(rising, TODAY - timedelta(days=9)), TODAY, 20) is None
    assert strategy.trend_is_up(_candles(rising[:30]), TODAY, 20) is None


def test_alternate_signal_and_final_date():
    params = {"signal": "alternate", "final_date": "2026-12-21"}
    assert strategy.target_quantity(params, 0, 1, TODAY, []) == 1
    assert strategy.target_quantity(params, 1, 1, TODAY, []) == 0
    assert strategy.target_quantity(params, 0, 1, date(2026, 12, 21), []) == 0


class _Ctx:
    run_id = "run-1"
    occurrence = None

    def __init__(self, held, *, pending=(), status="executed", **params):
        self.params = {"symbol": "NIFTYBEES", "quantity": 1, "signal": "alternate", **params}
        self.orders, self.held, self.pending, self.status = [], held, list(pending), status
        self.run = SimpleNamespace(
            attribution=lambda: {"attributed": True, "strategy_id": "S", "account_id": "kite:A"},
            owned_work=lambda: {"coverage": "known", "pending": self.pending, "positions": [
                {"tradingsymbol": "NIFTYBEES", "net_quantity": self.held}] if self.held else []},
            submit_and_request_execution=self._submit,
            execution_request=lambda _id: {"status": self.status, "refusal_code": "X"},
        )
        self.client = SimpleNamespace(
            resolve_ticker=lambda _c: {"instrument": {"instrument_token": 7, "tradingsymbol": "NIFTYBEES"}},
            get_quotes=lambda *_a, **_k: {"quotes": [{"symbol": "NSE:NIFTYBEES", "last_price": 297.5}]},
        )

    def progress(self, _note):
        pass

    def _submit(self, payload, *, idempotency_key):
        self.orders.append((payload["payload"], idempotency_key))
        self.evaluation = (payload["evaluation_id"], payload["evaluation_kind"])
        if self.status == "executed":
            self.held = payload["payload"]["target_quantity"]
        return {"execution_request": {"request_id": "R"}}


@pytest.mark.parametrize(("held", "target"), [(0, 1), (1, 0)])
def test_one_dated_delivery_order_moves_the_own_book(held, target, monkeypatch):
    fixed_now = datetime(2026, 12, 8, 9, 30, tzinfo=strategy.IST)
    monkeypatch.setattr(strategy, "datetime", SimpleNamespace(now=lambda _tz: fixed_now))
    ctx = _Ctx(held)
    assert strategy.main(ctx) == 0
    (payload, key), = ctx.orders
    assert (payload["product"], payload["target_quantity"]) == ("CNC", target)
    assert key.endswith(TODAY.isoformat())


def test_pending_work_sends_nothing_and_a_refusal_allows_tomorrow():
    waiting = _Ctx(0, pending=[{}])
    assert strategy.main(waiting) == 1 and not waiting.orders
    assert strategy.main(_Ctx(0, status="refused")) == 0


def test_a_scheduled_run_answers_its_own_occurrence():
    manual, scheduled = _Ctx(1), _Ctx(1)
    scheduled.occurrence = {"evaluation_id": "occ-1", "evaluation_kind": "scheduled_occurrence"}
    assert strategy.main(manual) == 0 and strategy.main(scheduled) == 0
    assert manual.evaluation[1] == "run_now"
    assert scheduled.evaluation == ("occ-1", "scheduled_occurrence")


def test_final_date_sells_without_index_history_or_a_quote():
    ctx = _Ctx(held=1, signal="trend", final_date="2000-01-01")

    def unavailable(*args, **kwargs):
        pytest.fail("the final-date sell should not need market data")

    ctx.client.get_historical_candles = ctx.client.get_quotes = unavailable
    assert strategy.main(ctx) == 0
    (payload, _), = ctx.orders
    assert payload["target_quantity"] == 0
    assert payload["reference_price"] is None

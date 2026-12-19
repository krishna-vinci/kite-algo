"""C1.2 S4: bounded LIMIT dispatch for gated live legs.

Two lenses, both on the FAKE broker boundary:

* the shared price derivation (``live_limit_orders``) - the refusal and admit
  twins for an unavailable price, a price outside the frozen band and an unknown
  broker tick, plus the ask/bid clamp, the LTP fallback and passive tick
  rounding;
* the adapter's dispatch and timeout lifecycle - a gated leg leaves as a LIMIT at
  the derived price, a non-gated leg is untouched, and a working LIMIT that
  outlives the platform timeout is cancelled exactly once with an explicit
  terminal outcome.

No real broker, no network and no database are used.
"""

from __future__ import annotations

import asyncio
import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.options.execution.durable_store import DurableOptionRunStore
from backend.strategies.live_adapter import LivePlanAdapter, LiveRefusal
from backend.strategies.live_limit_orders import (
    LIVE_LIMIT_PRICE_BOUND_EXCEEDED,
    LIVE_LIMIT_PRICE_UNAVAILABLE,
    LIVE_LIMIT_TICK_UNKNOWN,
    LimitOrderRefusal,
    derive_bounded_limit,
    gated_limit_timeout_seconds,
    is_gated_limit_release_rule,
    is_gated_limit_step,
    option_entry_net_band_evidence,
    option_limit_max_drift_pct,
    round_toward_passive,
    staged_buy_max_price_drift_pct,
)
from backend.strategies.live_sequence import (
    LivePlanSequence,
    RELEASE_RULES,
    RULE_HEDGE_FILL_GATE,
    RULE_HEDGE_RELEASE_WITHHELD,
    RULE_IMMEDIATE,
    RULE_MIS_SQUAREOFF,
    RULE_OPTION_ROLL_RELEASE_GATE,
    RULE_ALL_PREREQUISITES_FILLED,
    RULE_ROLL_CLOSE_RELEASED,
    RULE_STAGED_FUNDING_GATE,
    StepSpec,
    prerequisites_met,
)


NOW = datetime(2026, 9, 26, 10, 0, tzinfo=timezone.utc)
TERMINAL = ("filled", "rejected", "no_op", "residual_abandoned")


def _spec(
    *,
    step_no: int = 2,
    side: str = "BUY",
    quantity: int = 100,
    notional_inr: float = 10000.0,
    release_rule: str = RULE_STAGED_FUNDING_GATE,
    lane: str = "target_weights",
    depends_on: tuple = (1,),
    detail: dict | None = None,
) -> StepSpec:
    return StepSpec(
        step_no=step_no,
        step_ref=f"live-plan:plan-1:step:{step_no}",
        lane=lane,
        domain="CNC",
        instrument_id="inst-REL",
        exchange="NSE",
        tradingsymbol="RELIANCE",
        broker_exchange="NSE",
        broker_symbol="RELIANCE",
        product="CNC",
        variety="regular",
        side=side,
        quantity=quantity,
        lot_size=1,
        target_quantity=quantity,
        current_quantity=0,
        delta=quantity,
        notional_inr=notional_inr,
        increases_exposure=True,
        depends_on=depends_on,
        release_rule=release_rule,
        detail=detail or {},
    )


class _FakeSubmissions:
    """An in-memory stand-in for the durable per-step claim."""

    def __init__(self, rows: list | None = None):
        self.rows: dict = {}
        for row in rows or []:
            self.rows[(str(row["plan_id"]), int(row["step_no"]))] = {
                "broker_order_ids": [],
                "delta_snapshot": {},
                **row,
                "detail": dict(row.get("detail") or {}),
            }

    def record_outcome(
        self,
        *,
        plan_id,
        step_no,
        state,
        broker_order_ids=(),
        detail=None,
        delta_snapshot=None,
        merge_detail=True,
        consumer_token=None,
        awaiting_reply=False,
        db=None,
    ):
        key = (str(plan_id), int(step_no))
        row = self.rows.setdefault(
            key,
            {
                "plan_id": str(plan_id),
                "step_no": int(step_no),
                "state": "pending",
                "broker_order_ids": [],
                "delta_snapshot": {},
                "detail": {},
            },
        )
        if awaiting_reply and (row["state"] not in ("pending", "releasing") or row["broker_order_ids"]):
            return dict(row)
        if str(row.get("state") or "") not in TERMINAL:
            row["state"] = str(state)
        if consumer_token is not None:
            held = str(row.get("consumer_token") or "")
            until = row.get("consumer_until")
            if held != str(consumer_token) or until is None or until <= NOW:
                return {}
        if broker_order_ids:
            row["broker_order_ids"] = [str(value) for value in broker_order_ids]
        if delta_snapshot is not None:
            row["delta_snapshot"] = dict(delta_snapshot)
        merged = dict(row.get("detail") or {}) if merge_detail else {}
        merged.update(dict(detail or {}))
        row["detail"] = merged
        return dict(row)

    def acquire_lease(self, *, plan_id, step_no, token, lease_seconds):
        row = self.rows.get((str(plan_id), int(step_no)))
        if row is None or str(row.get("state") or "") in TERMINAL:
            return None
        held = str(row.get("consumer_token") or "")
        until = row.get("consumer_until")
        if held and held != str(token) and until is not None and until > NOW:
            return None
        row["consumer_token"] = str(token)
        row["consumer_until"] = NOW + timedelta(seconds=float(lease_seconds))
        return dict(row)

    def release_lease(self, *, plan_id, step_no, token):
        row = self.rows.get((str(plan_id), int(step_no)))
        if row and str(row.get("consumer_token") or "") == str(token):
            row["consumer_token"] = None
            row["consumer_until"] = None

    def working_limit_steps(self, *, limit: int = 100):
        return [
            dict(row)
            for row in self.rows.values()
            if str(row.get("state") or "") in ("pending", "partial")
            and str((row.get("detail") or {}).get("execution_order", {}).get("order_type") or "")
            == "LIMIT"
        ][: int(limit)]


class _FakeBroker:
    """The intent boundary. Records every intent, and can fail a cancel."""

    def __init__(
        self,
        *,
        fail_cancel: bool = False,
        cancel_status: str = "success",
        cancel_filled_quantity: int | None = None,
    ):
        self.intents: list = []
        self.fail_cancel = fail_cancel
        self.cancel_status = cancel_status
        self.cancel_filled_quantity = cancel_filled_quantity

    async def handle(self, intent, *, context=None):
        self.intents.append((intent, dict(context or {})))
        if intent.intent_type == "cancel_order" and self.fail_cancel:
            raise RuntimeError("transport lost during cancel")
        if intent.intent_type == "cancel_order":
            payload = dict(intent.payload.get("order") or {})
            result = {
                "order_id": str(payload.get("order_id") or ""),
                "status": self.cancel_status,
            }
            if self.cancel_filled_quantity is not None:
                result["filled_quantity"] = int(self.cancel_filled_quantity)
            return {"result": result}
        return {"result": {"order_id": f"O-{len(self.intents)}"}}

    def intents_of(self, kind: str):
        return [intent for intent, _ctx in self.intents if intent.intent_type == kind]


def _adapter(*, broker=None, submissions=None, fill_reader=None, tick_reader=0.05):
    return LivePlanAdapter(
        session_factory=lambda: None,
        admission=object(),
        approvals=object(),
        ledger=object(),
        barrier=object(),
        submissions=submissions if submissions is not None else _FakeSubmissions(),
        intent_handler=broker if broker is not None else _FakeBroker(),
        fill_reader=fill_reader,
        clock=lambda: NOW,
        tick_reader=(None if tick_reader is None else (lambda plan, leg: tick_reader)),
    )


def _quote(**overrides):
    quote = {"instrument_id": "inst-REL", "ltp": 100.0, "as_of": NOW.isoformat()}
    quote.update(overrides)
    return quote


class DerivationTests(unittest.TestCase):
    """The shared derivation: admit and refusal twins per gate."""

    def test_a_buy_and_a_sell_are_bounded_and_rounded_to_the_passive_side(self):
        buy = derive_bounded_limit(
            "BUY", 100.0, {"ask": 100.2, "bid": 99.9, "ltp": 100.0}, 0.005, 0.05
        )
        self.assertEqual(buy["order_type"], "LIMIT")
        self.assertEqual(buy["reference_source"], "ask")
        self.assertEqual(buy["price"], 100.2)
        self.assertLessEqual(buy["price"], buy["bound_price_inr"] + 1e-9)

        sell = derive_bounded_limit(
            "SELL", 100.0, {"bid": 99.8, "ask": 100.2, "ltp": 100.0}, 0.005, 0.05
        )
        self.assertEqual(sell["reference_source"], "bid")
        self.assertEqual(sell["price"], 99.8)
        self.assertGreaterEqual(sell["price"], sell["bound_price_inr"] - 1e-9)

    def test_market_and_optional_limit_on_the_same_thin_book(self):
        """Compare immediate executions only. No fill assumed for resting size."""
        from decimal import Decimal
        from backend.paper_runtime.service import PaperTradingService

        paper = PaperTradingService(repository=Mock(), instruments_repository=Mock())
        asks = [{"quantity": 2, "price": 100.20}, {"quantity": 8, "price": 101.00}]
        limit = derive_bounded_limit("BUY", 100, {"ask": asks[0]["price"]}, 0.005, 0.05)

        def simulate(order_type, price=None):
            # Replay each available level as the new touch. The paper runtime
            # prices a fill but does not itself cap size at displayed depth.
            request = dict(order_type=order_type, transaction_type="BUY", price=price)
            order = SimpleNamespace(**request)
            remaining, adverse_inr = 10, Decimal(0)
            for ask in asks:
                snapshot = {"last_price": 100, "depth": {"sell": [ask]}}
                if not paper._request_should_fill_immediately(request=request, market_snapshot=snapshot):
                    break
                quantity = min(remaining, ask["quantity"])
                fill = paper._raw_fill_price(order, market_snapshot=snapshot, fallback=Decimal(100))
                adverse_inr += (fill - 100) * quantity
                remaining -= quantity
            return 10 - remaining, remaining, adverse_inr

        self.assertEqual(simulate("MARKET"), (10, 0, Decimal("8.40")))
        self.assertEqual(simulate(limit["order_type"], str(limit["price"])), (2, 8, Decimal("0.40")))

    def test_a_book_side_beyond_the_band_is_clamped_not_widened(self):
        buy = derive_bounded_limit("BUY", 100.0, {"ask": 130.0, "ltp": 130.0}, 0.005, 0.05)
        self.assertEqual(buy["price"], 100.5)
        self.assertEqual(buy["price"], buy["bound_price_inr"])

        sell = derive_bounded_limit("SELL", 148.55, {"bid": 146.5, "ltp": 146.55}, 0.005, 0.05)
        self.assertEqual(sell["bound_price_inr"], 147.80725)
        self.assertEqual(sell["price"], 147.85)

    def test_an_absent_book_side_uses_the_fresh_ltp_as_reference(self):
        buy = derive_bounded_limit("BUY", 100.0, {"ltp": 100.0}, 0.005, 0.05)
        self.assertEqual(buy["reference_source"], "ltp")
        self.assertEqual(buy["price"], 100.5)

    def test_price_unavailable_and_bound_exceeded_are_named_twins(self):
        with self.assertRaises(LimitOrderRefusal) as unavailable:
            derive_bounded_limit("BUY", 100.0, {"bid": 99.0}, 0.005, 0.05)
        self.assertEqual(unavailable.exception.reason_code, LIVE_LIMIT_PRICE_UNAVAILABLE)

        with self.assertRaises(LimitOrderRefusal) as bound:
            derive_bounded_limit("BUY", 1500.0, {"ltp": 1520.0}, 0.005, 0.05)
        self.assertEqual(bound.exception.reason_code, LIVE_LIMIT_PRICE_BOUND_EXCEEDED)

        with self.assertRaises(LimitOrderRefusal) as sell_bound:
            derive_bounded_limit("SELL", 148.55, {"bid": None, "ltp": 146.55}, 0.005, 0.05)
        self.assertEqual(sell_bound.exception.reason_code, LIVE_LIMIT_PRICE_BOUND_EXCEEDED)

    def test_buy_credit_uses_the_frozen_drift_allowance(self):
        buy = derive_bounded_limit(
            "BUY", 100.0, {"ask": 110.0}, 0.005, 0.01, net_band_credit_inr=2.5,
        )
        self.assertEqual(buy["bound_price_inr"], 103.0)
        self.assertEqual(buy["price"], 103.0)

    def test_an_unknown_tick_refuses_rather_than_guessing_a_grid(self):
        with self.assertRaises(LimitOrderRefusal) as refusal:
            derive_bounded_limit("BUY", 100.0, {"ltp": 100.0}, 0.005, None)
        self.assertEqual(refusal.exception.reason_code, LIVE_LIMIT_TICK_UNKNOWN)

        with self.assertRaises(LimitOrderRefusal) as zero:
            derive_bounded_limit("BUY", 100.0, {"ltp": 100.0}, 0.005, 0.0)
        self.assertEqual(zero.exception.reason_code, LIVE_LIMIT_TICK_UNKNOWN)

        self.assertEqual(round_toward_passive(100.49, "BUY", 0.05), 100.45)
        self.assertEqual(round_toward_passive(99.51, "SELL", 0.05), 99.55)

    def test_only_dependent_release_rules_take_the_bounded_limit_path(self):
        self.assertTrue(is_gated_limit_release_rule(RULE_STAGED_FUNDING_GATE))
        self.assertTrue(is_gated_limit_release_rule(RULE_HEDGE_FILL_GATE))
        self.assertTrue(is_gated_limit_release_rule(RULE_OPTION_ROLL_RELEASE_GATE))
        self.assertFalse(is_gated_limit_release_rule(RULE_IMMEDIATE))
        self.assertFalse(is_gated_limit_release_rule(RULE_MIS_SQUAREOFF))

    def test_every_registered_dependent_rule_and_every_option_gate_is_limit_classified(self):
        for rule in RELEASE_RULES:
            with self.subTest(rule=rule):
                self.assertEqual(
                    is_gated_limit_release_rule(rule),
                    rule not in (RULE_IMMEDIATE, RULE_MIS_SQUAREOFF),
                )
                spec = _spec(lane="option_structure", release_rule=rule)
                self.assertEqual(
                    is_gated_limit_step(lane="option_structure", spec=spec),
                    rule != RULE_IMMEDIATE,
                )

    def test_configuration_defaults_and_names_are_shared(self):
        saved = {
            key: os.environ.pop(key, None)
            for key in (
                "LIVE_OPTION_LIMIT_MAX_DRIFT_PCT",
                "LIVE_STAGED_BUY_MAX_PRICE_DRIFT_PCT",
                "LIVE_GATED_LIMIT_TIMEOUT_SECONDS",
            )
        }
        try:
            self.assertEqual(option_limit_max_drift_pct(), 0.005)
            self.assertEqual(staged_buy_max_price_drift_pct(), 0.005)
            self.assertEqual(gated_limit_timeout_seconds(), 10.0)
            os.environ["LIVE_GATED_LIMIT_TIMEOUT_SECONDS"] = "3"
            self.assertEqual(gated_limit_timeout_seconds(), 3.0)
            os.environ["LIVE_GATED_LIMIT_TIMEOUT_SECONDS"] = "not-a-number"
            self.assertEqual(gated_limit_timeout_seconds(), 10.0)
        finally:
            for key, value in saved.items():
                os.environ.pop(key, None)
                if value is not None:
                    os.environ[key] = value


class GatedDispatchTests(unittest.TestCase):
    """A gated leg leaves as a LIMIT at the derived price; a plain leg does not."""

    def test_a_c11_staged_cnc_dependent_buy_is_sent_as_a_bounded_limit(self):
        broker = _FakeBroker()
        submissions = _FakeSubmissions()
        adapter = _adapter(broker=broker, submissions=submissions)

        outcome = asyncio.run(
            adapter.dispatch_step(
                {"plan_id": "plan-1", "account_id": "kite:A", "plan_kind": "target_weights"},
                _spec(),
                binding={"strategy_run_id": "run-1"},
                account_id="kite:A",
                strategy_id="stg-A",
                released_by="live-sequence",
                quote=_quote(ask=100.2, bid=99.9, ltp=100.0),
            )
        )
        self.assertEqual(outcome["state"], "pending")
        placed = broker.intents_of("place_order")
        self.assertEqual(len(placed), 1)
        order = placed[0].payload["order"]
        self.assertEqual(order["order_type"], "LIMIT")
        self.assertEqual(order["price"], 100.2)
        self.assertEqual(order["quantity"], 100)

        evidence = outcome["detail"]["execution_order"]
        self.assertEqual(evidence["order_type"], "LIMIT")
        self.assertEqual(evidence["reference_price_inr"], 100.0)
        self.assertEqual(evidence["bound_price_inr"], 100.5)
        self.assertEqual(evidence["tick_size"], 0.05)
        self.assertEqual(evidence["tick_source"], "catalog")
        self.assertEqual(evidence["reference_source"], "ask")
        self.assertEqual(evidence["max_drift_env"], "LIVE_STAGED_BUY_MAX_PRICE_DRIFT_PCT")
        self.assertTrue(evidence["submitted_at"])

    def test_an_option_gated_short_uses_the_option_drift_env(self):
        os.environ["LIVE_OPTION_LIMIT_MAX_DRIFT_PCT"] = "0.02"
        try:
            broker = _FakeBroker()
            adapter = _adapter(broker=broker)
            outcome = asyncio.run(
                adapter.dispatch_step(
                    {
                        "plan_id": "plan-1",
                        "account_id": "kite:A",
                        "plan_kind": "option_structure",
                    },
                    _spec(
                        side="SELL",
                        lane="option_structure",
                        release_rule=RULE_HEDGE_FILL_GATE,
                        quantity=75,
                        notional_inr=7500.0,
                    ),
                    binding={"strategy_run_id": "run-1"},
                    account_id="kite:A",
                    strategy_id="stg-A",
                    released_by="live-sequence",
                    quote=_quote(ltp=100.0),
                )
            )
        finally:
            os.environ.pop("LIVE_OPTION_LIMIT_MAX_DRIFT_PCT", None)
        order = broker.intents_of("place_order")[0].payload["order"]
        self.assertEqual(order["order_type"], "LIMIT")
        self.assertEqual(order["price"], 98.0)
        self.assertEqual(
            outcome["detail"]["execution_order"]["max_drift_env"],
            "LIVE_OPTION_LIMIT_MAX_DRIFT_PCT",
        )

    def test_a_future_option_release_gate_cannot_fall_back_to_market(self):
        broker = _FakeBroker()
        adapter = _adapter(broker=broker)
        outcome = asyncio.run(
            adapter.dispatch_step(
                {"plan_id": "plan-1", "account_id": "kite:A", "plan_kind": "option_structure"},
                _spec(
                    side="SELL",
                    lane="option_structure",
                    release_rule="option_new_generation_release",
                    detail={"option": {"step_class": "option_future_release"}},
                ),
                binding={"strategy_run_id": "run-1"},
                account_id="kite:A",
                strategy_id="stg-A",
                quote=_quote(ltp=100.0),
            )
        )
        order = broker.intents_of("place_order")[0].payload["order"]
        self.assertEqual(order["order_type"], "LIMIT")
        self.assertEqual(order["price"], 99.5)
        self.assertEqual(outcome["detail"]["execution_order"]["release_rule"], "option_new_generation_release")

    def test_a_non_gated_leg_keeps_its_market_dispatch(self):
        broker = _FakeBroker()
        adapter = _adapter(broker=broker)
        asyncio.run(
            adapter.dispatch_step(
                {"plan_id": "plan-1", "account_id": "kite:A", "plan_kind": "target_weights"},
                _spec(step_no=1, release_rule=RULE_IMMEDIATE, depends_on=()),
                binding={"strategy_run_id": "run-1"},
                account_id="kite:A",
                strategy_id="stg-A",
                quote=_quote(),
            )
        )
        order = broker.intents_of("place_order")[0].payload["order"]
        self.assertEqual(order["order_type"], "MARKET")
        self.assertNotIn("price", order)

    def test_tick_unknown_and_price_refusals_reach_the_adapter_by_name(self):
        for tick_reader, quote, expected in (
            (None, _quote(), LIVE_LIMIT_TICK_UNKNOWN),
            (0.05, _quote(ltp=0.0), LIVE_LIMIT_PRICE_UNAVAILABLE),
            (0.05, _quote(ltp=1520.0), LIVE_LIMIT_PRICE_BOUND_EXCEEDED),
        ):
            with self.subTest(expected=expected):
                broker = _FakeBroker()
                adapter = _adapter(broker=broker, tick_reader=tick_reader)
                with self.assertRaises(LiveRefusal) as refusal:
                    asyncio.run(
                        adapter.dispatch_step(
                            {
                                "plan_id": "plan-1",
                                "account_id": "kite:A",
                                "plan_kind": "target_weights",
                            },
                            _spec(notional_inr=150000.0),
                            binding={"strategy_run_id": "run-1"},
                            account_id="kite:A",
                            strategy_id="stg-A",
                            released_by="live-sequence",
                            quote=quote,
                        )
                    )
                self.assertEqual(refusal.exception.reason_code, expected)
                self.assertEqual(broker.intents, [], "a refused leg reached the broker")


@pytest.fixture
def hedged_entry():
    hedge = _spec(
        step_no=1, lane="option_structure", release_rule=RULE_IMMEDIATE, depends_on=(),
        quantity=75, notional_inr=196.05 * 75,
        detail={"option": {"phase": "entry", "option_run_id": "option-run", "run_leg_id": "hedge"}},
    )
    short = _spec(
        side="SELL", lane="option_structure", release_rule=RULE_HEDGE_FILL_GATE,
        quantity=75, notional_inr=148.55 * 75,
        detail={"reference_price": 148.55, "option": {"phase": "entry", "option_run_id": "option-run"}},
    )
    parent = {
        "plan_id": "plan-1", "step_spec": [hedge, short],
        "detail": {"legs": {"1": {"outcome": "filled", "filled_quantity": 75}}},
    }
    fill = {
        "source": "hosted_live_ingestion", "plan_id": "plan-1", "step_no": 1,
        "leg_id": "hedge", "transaction_type": "BUY", "price": 193.55, "quantity": 75,
    }
    return parent, short, fill


@pytest.mark.parametrize("increases,bid,price", [
    (True, 146.00, None),
    (True, 147.50, 147.50),
    (False, 146.00, 147.00),
])
def test_sell_dispatch_checks_touch_only_for_entry(monkeypatch, increases, bid, price):
    monkeypatch.setenv("LIVE_OPTION_LIMIT_MAX_DRIFT_PCT", "0.02")
    broker = _FakeBroker()
    release_rule = RULE_HEDGE_FILL_GATE if increases else RULE_HEDGE_RELEASE_WITHHELD
    spec = replace(_spec(
        side="SELL", lane="option_structure", release_rule=release_rule,
        detail={"reference_price": 150.0},
    ), increases_exposure=increases)
    dispatch = _adapter(broker=broker).dispatch_step(
        {"plan_id": "plan-1", "plan_kind": "option_structure"}, spec,
        binding={}, account_id="kite:A", strategy_id="stg-A", quote=_quote(ltp=148.0, bid=bid),
    )
    if price is None:
        with pytest.raises(LiveRefusal) as refusal:
            asyncio.run(dispatch)
        assert refusal.value.reason_code == LIVE_LIMIT_PRICE_BOUND_EXCEEDED
        assert isinstance(refusal.value.__cause__, LimitOrderRefusal)
        assert refusal.value.detail["reason"] == "touch_outside_band"
        assert refusal.value.detail["bid"] == 146.0
        assert refusal.value.detail["bound_price_inr"] == 147.0
        assert broker.intents == []
    else:
        assert asyncio.run(dispatch)["state"] == "pending"
        [placed] = broker.intents_of("place_order")
        assert placed.payload["order"]["order_type"] == "LIMIT"
        assert placed.payload["order"]["price"] == price


@pytest.fixture
def entry_release(hedged_entry, monkeypatch):
    parent, short, fill = hedged_entry
    broker = _FakeBroker()
    submissions = _FakeSubmissions([{"plan_id": "plan-1", "step_no": 2, "state": "withheld"}])
    row = submissions.rows[("plan-1", 2)]
    submissions.get = Mock(side_effect=lambda **kwargs: dict(row))
    submissions._dialect = Mock(return_value="postgresql")
    adapter = _adapter(broker=broker, submissions=submissions)
    session = Mock()
    result = Mock(rowcount=1)
    result.first.return_value = None
    session.scalar.return_value = None

    def execute(statement, params=None):
        sql = str(statement)
        if "SET state = 'releasing'" in sql:
            row["state"] = "releasing"
        if "SET state = 'withheld'" in sql:
            row["state"] = "withheld"
        return result

    session.execute.side_effect = execute
    monkeypatch.delenv("LIVE_OPTION_LIMIT_MAX_DRIFT_PCT", raising=False)
    monkeypatch.setattr(adapter, "session_factory", lambda: session)
    monkeypatch.setattr(adapter, "barrier", Mock())
    monkeypatch.setattr(adapter, "_step_states", lambda *args: {1: "filled", 2: "withheld"})
    monkeypatch.setattr(adapter, "_check_authority", Mock())
    monkeypatch.setattr(adapter, "_approval_pin_state", lambda plan: ({}, [], {}))
    monkeypatch.setattr(adapter, "_check_approval_binding", Mock())
    monkeypatch.setattr(adapter, "_check_reservation", lambda plan: {"reserved_notional_inr": 30000})
    monkeypatch.setattr(adapter, "_check_admission", Mock())
    monkeypatch.setattr(LivePlanSequence, "get_execution", lambda *args, **kwargs: parent)
    run = SimpleNamespace(strategy_run_id="option-run", status="entering", metadata={}, trades=[fill])
    monkeypatch.setattr(DurableOptionRunStore, "get_run_in_session", lambda *args: run)

    return adapter, broker, row


def test_delayed_entry_rechecks_each_quote_against_the_same_hedge(hedged_entry, entry_release, monkeypatch):
    """Replay the 37 s gap in the Dec 16 T6 report. Intervening bids are synthetic."""
    from tests.strategies.faults import Faults

    parent, short, fill = hedged_entry
    adapter, broker, row = entry_release
    clock = Faults()
    adapter._clock = lambda: clock.now
    monkeypatch.delenv("OPTION_SHORT_RELEASE_DEADLINE_SECONDS", raising=False)
    filled_at = clock.now
    parent["detail"]["legs"]["1"]["filled_at"] = filled_at.isoformat()
    fill.update(order_id="hedge-1", trade_id="fill-1")

    def release_after(seconds, bid):
        clock.advance(seconds)
        clock.publish(short.instrument_id, bid)
        tick = clock.ticks[short.instrument_id]
        return asyncio.run(adapter.release_step(
            {"plan_id": parent["plan_id"], "account_id": "kite:A", "plan_kind": "option_structure"}, short,
            binding={"strategy_run_id": "run-1"}, authority={},
            quote=_quote(ltp=tick["last_price"], bid=bid, as_of=tick["timestamp"].isoformat()),
            parent=parent, all_specs=parent["step_spec"],
        ))

    for elapsed, bid in [(0, 145.00), (34, 145.30)]:
        with pytest.raises(LiveRefusal) as refused:
            release_after(elapsed, bid)
        assert refused.value.reason_code == LIVE_LIMIT_PRICE_BOUND_EXCEEDED
        assert refused.value.detail["bound_price_inr"] == 145.31975
        assert row["state"] == "withheld" and not broker.intents

    assert release_after(3, 149.45)["state"] == "pending"
    [intent] = broker.intents_of("place_order")
    assert intent.dedupe_key == short.step_ref
    assert intent.payload["order"]["price"] == 149.45
    assert (row["plan_id"], row["step_no"], row["broker_order_ids"]) == ("plan-1", 2, ["O-1"])
    evidence = row["detail"]["execution_order"]
    assert datetime.fromisoformat(evidence["submitted_at"]) - filled_at == timedelta(seconds=37)
    assert evidence["net_band_credit_inr"] == 2.50


@pytest.mark.parametrize("fill_price,ltp,bid,credit,bound,limit", [
    (193.55, 146.55, 146.50, 2.50, 145.31975, 146.50),
    (193.55, 146.55, 145.30, 2.50, 145.31975, None),
    (193.55, 146.55, None, 2.50, 145.31975, 145.85),
    (193.55, 145.30, None, 2.50, 145.31975, None),
    (198.00, 146.55, None, 0.0, 147.80725, None),
    (None, 146.55, None, None, 147.80725, None),
])
def test_entry_release_uses_confirmed_hedge_price(
    hedged_entry, entry_release, fill_price, ltp, bid, credit, bound, limit,
):
    parent, short, fill = hedged_entry
    fill["price"] = fill_price
    adapter, broker, row = entry_release
    release = adapter.release_step(
        {"plan_id": "plan-1", "account_id": "kite:A", "plan_kind": "option_structure"}, short,
        binding={"strategy_run_id": "run-1"}, authority={}, quote=_quote(ltp=ltp, bid=bid),
        parent=parent, all_specs=parent["step_spec"],
    )
    if limit is None:
        with pytest.raises(LiveRefusal) as refusal:
            asyncio.run(release)
        assert refusal.value.reason_code == LIVE_LIMIT_PRICE_BOUND_EXCEEDED
        assert broker.intents == []
        assert row["state"] == "withheld"
        evidence = refusal.value.detail
        assert evidence["reason"] == (
            "touch_outside_band" if bid is not None else "ltp_below_the_frozen_sell_band"
        )
    else:
        assert asyncio.run(release)["state"] == "pending"
        [placed] = broker.intents_of("place_order")
        assert placed.payload["order"]["order_type"] == "LIMIT"
        assert placed.payload["order"]["price"] == limit
        evidence = row["detail"]["execution_order"]

    assert evidence["bound_price_inr"] == bound
    assert evidence.get("net_band_credit_inr") == credit
    if credit is not None:
        [hedge] = evidence["net_band_hedges"]
        assert hedge["reference_price_inr"] == 196.05
        assert hedge["avg_fill_price_inr"] == fill_price


def test_entry_credit_scales_with_quantity_without_reuse(hedged_entry):
    parent, short, fill = hedged_entry
    short = replace(short, quantity=25)
    parent["step_spec"][1] = short
    assert option_entry_net_band_evidence(short, parent, [fill])["net_band_credit_inr"] == 7.50

    sibling = replace(short, step_no=3, quantity=50)
    parent["step_spec"].append(sibling)
    for dependent in (short, sibling):
        evidence = option_entry_net_band_evidence(dependent, parent, [fill])
        assert evidence["net_band_credit_inr"] == 2.50
    assert option_entry_net_band_evidence(short, parent, [{**fill, "plan_id": "other"}]) == {}


@pytest.mark.parametrize("dependent,change,reason", [
    (False, "incident", "OPTION_MANUAL_INTERVENTION"),
    (True, "incident", "OPTION_MANUAL_INTERVENTION"),
    (True, "held", None),
    (True, "sold", "OPTION_HEDGE_NO_LONGER_HELD"),
    (True, "selling", "OPTION_HEDGE_UNVERIFIED"),
    (True, "repurchased", "OPTION_HEDGE_UNVERIFIED"),
    (True, "prior_cycle", None),
    (True, "pending_close", "OPTION_HEDGE_UNVERIFIED"),
    (True, "expired", "OPTION_SHORT_RELEASE_DEADLINE_EXCEEDED"),
    (True, "exiting", "OPTION_RUN_EXITING"),
    (False, "stale", "OPTION_ENTRY_QUOTE_STALE"),
    (False, "future", "OPTION_ENTRY_QUOTE_STALE"),
])
def test_option_increase_rechecks_incident_at_writer(hedged_entry, monkeypatch, dependent, change, reason):
    from contextlib import nullcontext
    from backend.broker_api.orders import admission
    from backend.options.execution import entry_abort
    from backend.options.protection import backup_stop
    from backend.strategies import financing, manual_intervention

    parent, short, fill = hedged_entry
    hedge = parent["step_spec"][0]
    hedge.detail["option"]["broker_token"] = 42
    parent["step_spec"][0] = replace(hedge, broker_exchange="NFO", broker_symbol="HEDGE", product="NRML")
    parent["detail"]["legs"]["1"]["filled_at"] = NOW.isoformat()
    run = SimpleNamespace(strategy_run_id="option-run", status="entering", metadata={}, trades=[fill])
    db = Mock(scalar=Mock(return_value=None))
    position = dict(exchange="NFO", tradingsymbol="HEDGE", product="NRML", instrument_token=42,
                    quantity=75, day_buy_quantity=75, day_sell_quantity=0)
    orders = []
    if change == "selling":
        orders.append({**position, "transaction_type": "SELL", "status": "OPEN"})
    if change in ("repurchased", "prior_cycle"):
        position.update(day_sell_quantity=75, day_buy_quantity=150)
        sale = NOW + timedelta(seconds=1 if change == "repurchased" else -60)
        orders.append({**position, "transaction_type": "SELL", "status": "COMPLETE",
                       "filled_quantity": 75, "exchange_update_timestamp": sale})
    kite = SimpleNamespace(positions=lambda: {"net": [] if change == "sold" else [position]}, orders=lambda: orders)
    monkeypatch.setattr(LivePlanSequence, "get_execution", lambda *args, **kwargs: parent)
    monkeypatch.setattr(DurableOptionRunStore, "get_run_in_session", lambda *args: run)
    monkeypatch.setattr(entry_abort, "request_entry_exit", Mock())
    monkeypatch.setattr(admission, "open_claims", Mock(return_value=[{"side": "SELL"}] if change == "pending_close" else []))
    monkeypatch.setenv("OPTION_SHORT_RELEASE_DEADLINE_SECONDS", "60")

    class Broker(_FakeBroker):
        async def handle(self, intent, *, context=None):
            context["on_claim"](db, "claim")
            if change == "incident":
                intervention.return_value = {"reason": "OPTION_MANUAL_INTERVENTION"}
            if change == "expired":
                adapter._clock = lambda: NOW + timedelta(seconds=60)
            await context["before_send"](kite)
            if change == "exiting":
                run.metadata[entry_abort.EXIT_MARKER] = {"reason": "owner"}
            if change == "stale":
                adapter._clock = lambda: NOW + timedelta(seconds=6)
            if change == "future":
                adapter._clock = lambda: NOW - timedelta(seconds=6)
            context["send_guard"]()
            return await super().handle(intent, context=context)

    intervention = Mock(return_value=None)
    monkeypatch.setattr(financing, "option_direction_conflict", Mock(return_value=None))
    monkeypatch.setattr(manual_intervention, "manual_intervention_blocker", intervention)
    monkeypatch.setattr(backup_stop, "backup_increase_blocker", Mock(return_value=None))
    broker = Broker()
    adapter = _adapter(broker=broker)
    adapter.session_factory = lambda: nullcontext(db)
    adapter.submissions.fence_placement = Mock()
    adapter._check_trading_funding = Mock()
    adapter.barrier = Mock()
    adapter.admission = SimpleNamespace(market_session_state=lambda *_: {"open": True})
    spec = replace(short if dependent else parent["step_spec"][0],
                   product="NRML", broker_exchange="NFO", broker_symbol="OPTION")
    plan = dict(parent, plan_kind="option_structure", strategy_id="stg-A", account_id="kite:A")
    result = asyncio.run(adapter.dispatch_step(
        plan, spec, binding={}, account_id="kite:A", strategy_id="stg-A",
        quote=_quote(ltp=148.55, bid=148.55) if dependent else _quote(ltp=196.05, ask=196.05),
    ))
    intervention.assert_called_once_with(db, strategy_id="stg-A", account_id="kite:A")
    if reason:
        assert result["state"] == "rejected" and result["detail"]["not_sent"]
        if change == "incident":
            assert result["detail"]["message"]["code"] == reason
        else:
            assert result["detail"]["reason_code"] == reason
            entry_abort.request_entry_exit.assert_called_once()
        assert not broker.intents
    else:
        assert result["state"] == "pending" and len(broker.intents_of("place_order")) == 1


@pytest.mark.parametrize("case,cash,error", [
    ("existing", 1500, None),
    ("funded", 1500, None),
    ("cash_changed", 1499, "ACCOUNT_FUNDING_EXCEEDED"),
    ("revoked", 1500, "ACCOUNT_FUNDING_UNVERIFIED"),
])
def test_trading_increase_rechecks_reserved_funding_at_writer(monkeypatch, case, cash, error):
    from contextlib import nullcontext
    from backend.strategies import shared_options

    account, strategy = "kite:A", "stg-A"
    plan = {"plan_id": "plan-1", "account_id": account, "strategy_id": strategy, "plan_kind": "target_futures"}
    policy = shared_options.normalize_policy({
        "policy_version": 1, "trading_budget_inr": 2000, "investing_reserve_inr": 300, "cash_buffer_inr": 200,
    }, account, "live")
    margin = {"as_of": NOW.isoformat(), "account_scope": account, "required_margin_inr": 1000}
    if case != "existing":
        margin["account_funding"] = policy
    holder = SimpleNamespace(
        canonical_strategy_id=strategy, plan_id=plan["plan_id"], hold_status="active", hold_notional_inr=1000,
        grant_id="grant", policy_hash="policy", version_id="version",
    )
    grant = SimpleNamespace(
        policy_snapshot={"account_funding": policy}, grant_id=holder.grant_id,
        policy_hash=holder.policy_hash, version_id=holder.version_id,
    )
    monkeypatch.setattr(shared_options, "funding_grants", Mock(
        return_value={strategy: grant} if case in {"funded", "cash_changed"} else {},
    ))
    monkeypatch.setattr(shared_options, "grant_matches_plan", Mock(return_value=True))

    class Broker(_FakeBroker):
        async def handle(self, intent, *, context=None):
            await context["before_send"](kite)
            return await super().handle(intent, context=context)

    kite = SimpleNamespace(margins=Mock(return_value={"equity": {"available": {"live_balance": cash}}}))
    broker = Broker()
    adapter = _adapter(broker=broker)
    db = Mock(get=Mock(return_value=holder), begin=nullcontext)
    db.execute.side_effect = [
        Mock(all=Mock(return_value=[(holder, {"legs": [{"product": "NRML"}]}, None, None)])),
        Mock(scalars=Mock(return_value=[])),
    ] * 2
    adapter.session_factory = lambda: nullcontext(db)
    adapter.ledger = Mock()
    adapter.admission = SimpleNamespace(market_session_state=lambda *_: {"open": True})
    adapter._check_reservation = Mock(return_value={
        "account_id": account, "strategy_id": strategy, "reservation_id": "hold",
        "reserved_notional_inr": holder.hold_notional_inr, "margin_evidence": margin,
    })
    adapter.barrier = Mock()
    spec = replace(
        _spec(lane="target_futures", release_rule=RULE_IMMEDIATE, depends_on=()),
        product="NRML", exchange="NFO", broker_exchange="NFO",
    )
    outcome = asyncio.run(adapter.dispatch_step(
        plan, spec, binding={}, account_id=account, strategy_id=strategy, quote=_quote(),
    ))
    assert kite.margins.call_count == int(case in {"funded", "cash_changed"})
    if error:
        assert outcome["state"] == "rejected"
        assert outcome["detail"]["not_sent"] and outcome["detail"]["message"] == error
        assert not broker.intents
    else:
        assert outcome["state"] == "pending" and len(broker.intents) == 1


@pytest.mark.parametrize("net,ownership,reason", [
    (-100, "clear", None),
    (-100, "shared", "OPTION_CONTRACT_OWNERSHIP_CONFLICT"),
    (-100, "unknown", "Option contract ownership could not be verified"),
    (0, "clear", "EXIT_POSITION_CHANGED"),
    (None, "clear", "EXIT_EVIDENCE_UNAVAILABLE"),
    (-100, "manual_buy", "BROKER_ORDER_WORKING"),
])
def test_live_option_reduction_checks_kite_before_placing(monkeypatch, net, ownership, reason):
    from contextlib import nullcontext
    from backend.broker_api.orders import admission
    from backend.options.protection import backup_stop, shared_exit

    coordinate = ("NFO", "OPTION", "NRML")
    peers = Mock(return_value={coordinate} if ownership == "shared" else set(),
                 side_effect=OSError() if ownership == "unknown" else None)
    monkeypatch.setattr(shared_exit, "overlapping_contracts", peers)
    monkeypatch.setattr(backup_stop, "cancel_backup_stops", Mock(return_value=True))
    pending = []
    monkeypatch.setattr(admission, "open_claims", lambda *_args, **_kwargs: pending)

    class Broker(_FakeBroker):
        async def handle(self, intent, *, context=None):
            order = intent.payload["order"]
            pending.append({"state": "pending", "side": "BUY", "broker_order_id": None,
                            "filled_quantity": 0, "client_order_ref": order["attribution"]["client_order_ref"]})
            await context["before_send"](kite)
            return await super().handle(intent, context=context)

    positions = {"net": []} if net == 0 else {"net": [{
        "exchange": "NFO", "tradingsymbol": "OPTION", "product": "NRML",
        "instrument_token": 42, "quantity": net, "day_buy_quantity": 0, "day_sell_quantity": 100,
    }]}
    manual = dict(exchange="NFO", tradingsymbol="OPTION", product="NRML", status="OPEN", transaction_type="BUY")
    kite = SimpleNamespace(positions=Mock(return_value=positions, side_effect=OSError() if net is None else None),
                           orders=lambda: [manual] if ownership == "manual_buy" else [])
    broker = Broker()
    adapter = _adapter(broker=broker)
    adapter.session_factory = nullcontext
    adapter.position_reader = lambda **_kwargs: -100
    adapter.admission = SimpleNamespace(market_session_state=lambda *_args: {"open": True})
    adapter.barrier = SimpleNamespace(record_work_event_once=Mock())
    spec = replace(
        _spec(lane="option_structure", release_rule=RULE_IMMEDIATE, depends_on=()),
        broker_exchange="NFO", broker_symbol="OPTION", product="NRML", current_quantity=-100,
        target_quantity=0, increases_exposure=False, detail={"option": {"broker_token": 42, "option_run_id": "opt-A"}},
    )
    outcome = asyncio.run(adapter.dispatch_step(
        {"plan_id": "plan-1", "plan_kind": "option_structure", "strategy_id": "stg-A", "account_id": "kite:A"}, spec,
        binding={"strategy_run_id": "run-1"}, account_id="kite:A", strategy_id="stg-A",
    ))
    if ownership == "manual_buy":
        kite.positions.assert_not_called()
    else:
        kite.positions.assert_called_once_with()
    if net == -100 and ownership != "manual_buy":
        peers.assert_called_once_with(None, account_id="kite:A", coordinates={coordinate},
                                      strategy_id="stg-A", option_run_id="opt-A")
    if reason is None:
        assert outcome["state"] == "pending"
        assert broker.intents_of("place_order")[0].payload["order"]["quantity"] == 100
    else:
        assert outcome["state"] == "rejected"
        assert outcome["detail"]["not_sent"] is True
        assert outcome["detail"]["message"] == reason
        assert broker.intents == []


@pytest.mark.parametrize(("broker_net", "owner", "working", "reason"), [
    (75, "stg-A", False, None),
    (150, "stg-A", False, "ROLL_BROKER_POSITION_CHANGED"),
    (75, "stg-B", False, "ROLL_POSITION_OWNERSHIP_UNVERIFIED"),
    (75, "stg-A", True, "BROKER_ORDER_WORKING"),
])
def test_live_roll_remainder_freezes_the_sent_size_and_rechecks_ownership(monkeypatch, broker_net, owner, working, reason):
    from contextlib import nullcontext
    from backend.broker_api.orders import admission
    from backend.strategies.live_sequence import RULE_ROLL_CLOSE_RELEASED

    leg = {"instrument_id": "old", "tradingsymbol": "OLDFUT", "exchange": "NFO",
           "broker_token": 42, "product": "NRML", "signed_quantity": -150, "reference_price": 100, "lot_size": 75}
    plan = {"plan_id": "plan-1", "plan_kind": "target_futures", "strategy_id": "stg-A", "account_id": "kite:A",
            "resolved_plan": {"legs": [leg], "roll": {"role": "close_old"}}}
    coordinate = {"exchange": "NFO", "tradingsymbol": "OLDFUT", "product": "NRML"}
    kite = SimpleNamespace(
        positions=lambda: {"net": [{**coordinate, "quantity": broker_net, "instrument_token": 42,
                                    "day_buy_quantity": 150, "day_sell_quantity": 75}]},
        orders=lambda: [{**coordinate, "status": "OPEN"}] if working else [],
    )
    pending = []
    monkeypatch.setattr(admission, "open_claims", lambda *_args, **_kwargs: pending)

    class Boundary(_FakeBroker):
        async def handle(self, intent, *, context=None):
            order = intent.payload["order"]
            attempted.append(submissions.rows[("plan-1", 1)]["delta_snapshot"]["quantity"])
            pending[:] = [{"state": "pending", "side": order["transaction_type"], "broker_order_id": None,
                           "filled_quantity": 0, "client_order_ref": order["attribution"]["client_order_ref"]}]
            await context["before_send"](kite)
            return await super().handle(intent, context=context)

    attempted = []
    submissions = _FakeSubmissions()
    adapter = _adapter(broker=Boundary(), submissions=submissions)
    adapter.position_reader = lambda **_: 75
    db = Mock()
    db.execute.return_value.mappings.return_value = [{
        "strategy_id": owner, "canonical_instrument_id": "old", "instrument_token": 42,
        "net_quantity": 75, "unresolved_reason": None,
    }]
    adapter.session_factory = lambda: nullcontext(db)
    adapter.admission = SimpleNamespace(market_session_state=lambda *_args: {"open": True})
    adapter.barrier = SimpleNamespace(record_work_event_once=Mock())
    spec = replace(
        _spec(step_no=1, lane="futures_roll", release_rule=RULE_ROLL_CLOSE_RELEASED, depends_on=()),
        broker_exchange="NFO", broker_symbol="OLDFUT", product="NRML", side="SELL",
        instrument_id="old", current_quantity=150, target_quantity=0, quantity=150, delta=-150, increases_exposure=False,
        lot_size=75,
    )
    adapter.position_reader = lambda **_: 50
    with pytest.raises(LiveRefusal) as refuse:
        adapter._roll_close_size(plan, spec, authority=None, binding={}, evidence={})
    assert refuse.value.reason_code == "ROLL_CLOSE_REMAINDER_NOT_WHOLE_LOT"
    adapter.position_reader = lambda **_: 75

    outcome = asyncio.run(adapter.dispatch_step(
        plan, spec, binding={"strategy_run_id": "run-1"}, account_id="kite:A", strategy_id="stg-A",
        quote=_quote(instrument_id="old"),
        execution_order={"order_type": "LIMIT", "price": 100},
    ))

    assert attempted == [75]
    assert outcome["delta_snapshot"]["quantity"] == 75
    assert outcome["detail"]["frozen_quantity"] == 150
    if reason:
        assert outcome["state"] == "rejected" and outcome["detail"]["message"] == reason
        assert not adapter.intent_handler.intents
    else:
        assert outcome["state"] == "pending"
        assert [intent.payload["order"]["quantity"] for intent, _ in adapter.intent_handler.intents] == [75]


@pytest.mark.parametrize(("old_net", "new_net"), [(150, 0), (75, 0), (150, 75)])
def test_new_roll_contract_needs_unchanged_old_inventory_and_acquisition_size(monkeypatch, old_net, new_net):
    from contextlib import nullcontext
    from backend.broker_api.orders import admission
    from backend.broker_api.orders.writer import OrderNotSent

    old = {"instrument_id": "old", "exchange": "NFO", "tradingsymbol": "OLDFUT", "product": "NRML",
           "broker_token": 42, "signed_quantity": 150}
    new = {**old, "instrument_id": "new", "tradingsymbol": "NEWFUT", "broker_token": 43}
    plan = {"plan_id": "plan-1", "strategy_id": "stg-A", "account_id": "kite:A",
            "resolved_plan": {"target_kind": "target_futures", "roll": {"role": "open_new"},
                              "legs": [new], "old_legs": [old]}}
    positions = [{
        "exchange": leg["exchange"], "tradingsymbol": leg["tradingsymbol"], "product": leg["product"],
        "instrument_token": leg["broker_token"], "quantity": net, "day_buy_quantity": net, "day_sell_quantity": 0,
    } for leg, net in [(old, old_net), (new, new_net)] if net]
    kite = SimpleNamespace(positions=lambda: {"net": positions}, orders=lambda: [])
    monkeypatch.setattr(admission, "open_claims", lambda *_args, **_kwargs: [])
    adapter = _adapter()
    adapter.position_reader = lambda **_: 150

    def read(_query, params):
        rows = [] if params["symbol"] == "NEWFUT" else [{
            "strategy_id": "stg-A", "canonical_instrument_id": "old", "instrument_token": 42,
            "net_quantity": 150, "unresolved_reason": None,
        }]
        return SimpleNamespace(mappings=lambda: rows)

    adapter.session_factory = lambda: nullcontext(SimpleNamespace(execute=read))
    spec = _spec(quantity=150)
    check = adapter._check_roll_open_at_handoff(kite, plan, spec, 150, "BUY")
    if old_net == 150 and new_net == 0:
        asyncio.run(check)
    else:
        with pytest.raises(OrderNotSent) as exc:
            asyncio.run(check)
        assert exc.value.detail == "ROLL_BROKER_POSITION_CHANGED"


class LimitTimeoutTests(unittest.TestCase):
    """The timeout lifecycle: cancel once, explicit outcomes, no replacement."""

    def _row(self, *, state="pending", age_seconds=30, increases_exposure=True, quantity=100):
        return {
            "plan_id": "plan-1",
            "step_no": 2,
            "step_ref": "live-plan:plan-1:step:2",
            "state": state,
            "broker_order_ids": ["O-1"],
            "delta_snapshot": {
                "quantity": quantity,
                "increases_exposure": increases_exposure,
            },
            "detail": {
                "execution_order": {
                    "order_type": "LIMIT",
                    "price": 100.5,
                    "quantity": quantity,
                    "session_id": "sess-1",
                    "variety": "regular",
                    "submitted_at": (NOW - timedelta(seconds=age_seconds)).isoformat(),
                }
            },
        }

    def test_a_working_limit_inside_its_timeout_is_left_alone(self):
        submissions = _FakeSubmissions([self._row(age_seconds=3)])
        broker = _FakeBroker()
        counts = asyncio.run(
            _adapter(broker=broker, submissions=submissions).expire_timed_out_limits()
        )
        self.assertEqual(counts["expired"], 0)
        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(broker.intents, [])

    def test_a_zero_filled_cancel_is_terminal_and_releases_no_dependent(self):
        submissions = _FakeSubmissions([self._row()])
        broker = _FakeBroker(cancel_status="CANCELLED", cancel_filled_quantity=0)
        adapter = _adapter(broker=broker, submissions=submissions, fill_reader=lambda **_: [])

        counts = asyncio.run(adapter.expire_timed_out_limits())
        self.assertEqual(counts["expired"], 1)
        self.assertEqual(counts["declared"][0]["outcome"], "rejected")
        cancels = broker.intents_of("cancel_order")
        self.assertEqual(len(cancels), 1)
        self.assertEqual(cancels[0].payload["order"]["order_id"], "O-1")

        stored = submissions.rows[("plan-1", 2)]
        self.assertEqual(stored["state"], "rejected")
        self.assertEqual(stored["detail"]["limit_timeout"]["terminal"], "cancelled")
        self.assertEqual(stored["detail"]["limit_timeout"]["cancel_state"], "accepted")
        self.assertFalse(stored["detail"]["limit_timeout"]["action_required"])

        dependent = _spec(step_no=3, depends_on=(2,))
        self.assertFalse(
            prerequisites_met(dependent, {2: stored["state"]}),
            "a cancelled hedge released the short it defends",
        )

    def test_a_partial_fill_retains_the_remainder_and_releases_nothing(self):
        submissions = _FakeSubmissions([self._row(quantity=100)])
        broker = _FakeBroker(cancel_status="CANCELLED", cancel_filled_quantity=40)
        adapter = _adapter(
            broker=broker,
            submissions=submissions,
            fill_reader=lambda **_: [{"quantity": 40}],
        )
        counts = asyncio.run(adapter.expire_timed_out_limits())
        self.assertEqual(counts["partial"], 1)
        stored = submissions.rows[("plan-1", 2)]
        self.assertEqual(stored["state"], "partial")
        self.assertEqual(stored["detail"]["limit_timeout"]["filled_quantity"], 40)
        self.assertEqual(stored["detail"]["limit_timeout"]["residual_quantity"], 60)
        self.assertEqual(
            stored["detail"]["limit_timeout"]["blocking"],
            "limit_timeout_partial_residual_retained",
        )
        dependent = _spec(step_no=3, depends_on=(2,))
        self.assertFalse(prerequisites_met(dependent, {2: stored["state"]}))

    def test_an_unfilled_risk_reduction_becomes_named_action_required(self):
        submissions = _FakeSubmissions([self._row(increases_exposure=False)])
        broker = _FakeBroker(cancel_status="CANCELLED", cancel_filled_quantity=0)
        adapter = _adapter(broker=broker, submissions=submissions, fill_reader=lambda **_: [])
        counts = asyncio.run(adapter.expire_timed_out_limits())
        self.assertEqual(counts["expired"], 1)
        self.assertEqual(counts["declared"][0]["outcome"], "repair_required")
        stored = submissions.rows[("plan-1", 2)]
        self.assertEqual(stored["state"], "repair_required")
        self.assertTrue(stored["detail"]["limit_timeout"]["action_required"])
        self.assertEqual(
            stored["detail"]["limit_timeout"]["blocking"], "limit_timeout_reduction_unfilled"
        )

    def test_an_uncertain_cancel_is_fenced_and_never_repeated(self):
        submissions = _FakeSubmissions([self._row()])
        broker = _FakeBroker(fail_cancel=True)
        adapter = _adapter(broker=broker, submissions=submissions, fill_reader=lambda **_: [])
        first = asyncio.run(adapter.expire_timed_out_limits())
        second = asyncio.run(adapter.expire_timed_out_limits())
        self.assertEqual(first["uncertain"], 1)
        self.assertEqual(second["uncertain"], 0)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(len(broker.intents_of("cancel_order")), 1, "the cancel was repeated")
        stored = submissions.rows[("plan-1", 2)]
        self.assertEqual(stored["state"], "pending", "uncertain work must stay unresolved")
        self.assertEqual(stored["detail"]["limit_timeout"]["cancel_state"], "uncertain")

    def test_writer_refusal_leaves_the_order_working_and_records_cancel_not_sent(self):
        from backend.broker_api.orders.writer import KiteWriteNotSent

        class RefusingWriter(_FakeBroker):
            async def handle(self, intent, **kwargs):
                raise KiteWriteNotSent("KITE_WRITER_NOT_OWNED")

        submissions = _FakeSubmissions([self._row()])
        adapter = _adapter(broker=RefusingWriter(), submissions=submissions, fill_reader=lambda **_: [])
        counts = asyncio.run(adapter.expire_timed_out_limits())
        self.assertEqual(counts["uncertain"], 0)
        stored = submissions.rows[("plan-1", 2)]
        self.assertEqual(stored["state"], "pending")
        self.assertEqual(stored["detail"]["limit_timeout"]["cancel_state"], "not_sent")

    def test_a_restarted_process_never_sends_a_second_cancel(self):
        submissions = _FakeSubmissions([self._row()])
        broker = _FakeBroker(fail_cancel=True)
        first_adapter = _adapter(broker=broker, submissions=submissions, fill_reader=lambda **_: [])
        asyncio.run(first_adapter.expire_timed_out_limits())

        # A restart: a NEW adapter object over the SAME durable claim.
        restarted = _adapter(broker=broker, submissions=submissions, fill_reader=lambda **_: [])
        counts = asyncio.run(restarted.expire_timed_out_limits())
        self.assertEqual(counts["uncertain"], 0)
        self.assertEqual(len(broker.intents_of("cancel_order")), 1)

    def test_a_cancel_that_raced_a_complete_fill_leaves_ingestion_the_outcome(self):
        submissions = _FakeSubmissions([self._row(quantity=100)])
        broker = _FakeBroker(cancel_status="COMPLETE", cancel_filled_quantity=100)
        adapter = _adapter(
            broker=broker,
            submissions=submissions,
            fill_reader=lambda **_: [{"quantity": 100}],
        )
        counts = asyncio.run(adapter.expire_timed_out_limits())
        self.assertEqual(counts["filled"], 1)
        stored = submissions.rows[("plan-1", 2)]
        self.assertEqual(stored["state"], "pending")
        self.assertEqual(stored["detail"]["limit_timeout"]["filled_quantity"], 100)

    def test_an_unreadable_fill_source_refuses_to_claim_a_terminal_outcome(self):
        submissions = _FakeSubmissions([self._row()])
        broker = _FakeBroker()
        adapter = _adapter(broker=broker, submissions=submissions, fill_reader=None)
        counts = asyncio.run(adapter.expire_timed_out_limits())
        self.assertEqual(counts["uncertain"], 1)
        self.assertEqual(submissions.rows[("plan-1", 2)]["state"], "pending")

    def test_a_cancel_without_broker_order_state_is_never_a_zero_fill(self):
        submissions = _FakeSubmissions([self._row()])
        broker = _FakeBroker(cancel_status="success", cancel_filled_quantity=0)
        adapter = _adapter(broker=broker, submissions=submissions, fill_reader=lambda **_: [])
        counts = asyncio.run(adapter.expire_timed_out_limits())
        stored = submissions.rows[("plan-1", 2)]
        self.assertEqual(counts["uncertain"], 1)
        self.assertEqual(stored["state"], "pending")
        self.assertIn(
            "not proven terminal refused",
            stored["detail"]["limit_timeout"]["note"],
        )

    def test_a_late_broker_partial_fill_is_not_recorded_as_a_zero_fill(self):
        """A fill fact can lag the cancel; the boundary still reports the trade."""
        submissions = _FakeSubmissions([self._row(quantity=75)])
        broker = _FakeBroker(cancel_status="CANCELLED", cancel_filled_quantity=25)
        adapter = _adapter(broker=broker, submissions=submissions, fill_reader=lambda **_: [])
        counts = asyncio.run(adapter.expire_timed_out_limits())
        stored = submissions.rows[("plan-1", 2)]
        self.assertEqual(counts["partial"], 1)
        self.assertEqual(stored["state"], "partial")
        self.assertEqual(stored["detail"]["limit_timeout"]["filled_quantity"], 25)
        self.assertEqual(stored["detail"]["limit_timeout"]["residual_quantity"], 50)

    def test_a_consumer_leased_claim_is_not_read_or_cancelled_by_the_sweep(self):
        row = self._row()
        row["consumer_token"] = "outcome-consumer"
        row["consumer_until"] = NOW + timedelta(seconds=60)
        submissions = _FakeSubmissions([row])
        broker = _FakeBroker(cancel_status="CANCELLED", cancel_filled_quantity=0)
        counts = asyncio.run(
            _adapter(broker=broker, submissions=submissions).expire_timed_out_limits()
        )
        stored = submissions.rows[("plan-1", 2)]
        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(broker.intents, [])
        self.assertEqual(stored["state"], "pending")
        self.assertNotIn("limit_timeout", stored["detail"])
        self.assertEqual(stored["consumer_token"], "outcome-consumer")


if __name__ == "__main__":
    unittest.main()


class _RaisingBroker(_FakeBroker):
    def __init__(self, exc):
        super().__init__()
        self.exc = exc

    async def handle(self, intent, *, context=None):
        self.intents.append((intent, dict(context or {})))
        raise self.exc


class _RecordingBarrier:
    def __init__(self):
        self.events = []

    def record_work_event_once(self, **kwargs):
        self.events.append(kwargs)


class _DefiniteRejection(Exception):
    definite_rejection = True


class BrokerRejectionTests(unittest.TestCase):
    """A definite broker refusal settles the step; any other failure stays uncertain."""

    def _dispatch(self, exc):
        submissions = _FakeSubmissions()
        adapter = _adapter(broker=_RaisingBroker(exc), submissions=submissions)
        barrier = _RecordingBarrier()
        adapter.barrier = barrier
        outcome = asyncio.run(
            adapter.dispatch_step(
                {"plan_id": "plan-1", "account_id": "kite:A", "plan_kind": "target_weights"},
                _spec(),
                binding={"strategy_run_id": "run-1"},
                account_id="kite:A",
                strategy_id="stg-A",
                released_by="live-sequence",
                quote=_quote(ask=100.2, bid=99.9, ltp=100.0),
            )
        )
        return outcome, barrier

    def test_a_definite_broker_rejection_is_rejected_not_uncertain(self):
        outcome, barrier = self._dispatch(
            _DefiniteRejection("Market orders without market protection are not allowed via API.")
        )
        self.assertEqual(outcome["state"], "rejected")
        self.assertTrue(outcome["detail"]["broker_rejection"])
        self.assertEqual([e["event"] for e in barrier.events], ["work_resolved"])

    def test_a_transport_failure_stays_uncertain(self):
        outcome, barrier = self._dispatch(RuntimeError("connection reset"))
        self.assertEqual(outcome["state"], "uncertain")
        self.assertEqual(barrier.events, [])

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from backend.options.execution.models import OptionRunState
from backend.options.protection.live_metrics import derive_live_option_protection_metrics
from backend.options.protection.evaluator import evaluate_option_rules
from backend.options.protection.exit_builder import (
    build_grouped_exit_orders,
    build_structure_exit_orders,
)
from backend.options.protection.runtime import evaluate_option_protection_state


def test_evaluate_option_rules_returns_first_matching_rule_by_precedence():
    rule = evaluate_option_rules(
        metrics={"combined_premium": 310, "strategy_mtm": -1200},
        rules=[
            {
                "key": "target",
                "metric": "combined_premium",
                "operator": "lte",
                "threshold": 200,
                "role": "profit_target",
            },
            {
                "key": "stop",
                "metric": "strategy_mtm",
                "operator": "lte",
                "threshold": -1000,
                "role": "hard_stop",
            },
        ],
        precedence=["hard_stop", "profit_target"],
    )

    assert rule is not None
    assert rule["key"] == "stop"


def test_build_grouped_exit_orders_maps_long_and_short_positions_to_exits():
    orders, skipped = build_grouped_exit_orders(
        [
            {
                "exchange": "NFO",
                "tradingsymbol": "NIFTY26MAY25000CE",
                "net_quantity": 75,
                "product": "MIS",
            },
            {
                "exchange": "NFO",
                "tradingsymbol": "NIFTY26MAY25000PE",
                "net_quantity": -75,
                "product": "MIS",
            },
            {
                "exchange": "NFO",
                "tradingsymbol": "NIFTY26MAY25100CE",
                "net_quantity": 0,
                "product": "MIS",
            },
        ]
    )

    assert skipped == 1
    assert orders == [
        {
            "exchange": "NFO",
            "tradingsymbol": "NIFTY26MAY25000CE",
            "transaction_type": "SELL",
            "variety": "regular",
            "product": "MIS",
            "order_type": "MARKET",
            "quantity": 75,
        },
        {
            "exchange": "NFO",
            "tradingsymbol": "NIFTY26MAY25000PE",
            "transaction_type": "BUY",
            "variety": "regular",
            "product": "MIS",
            "order_type": "MARKET",
            "quantity": 75,
        },
    ]


def _option_run():
    return OptionRunState(
        strategy_run_id="opt_run_metrics",
        strategy_name="metrics_guard",
        product="MIS",
        legs=[
            {
                "leg_id": "short_ce",
                "transaction_type": "SELL",
                "tradingsymbol": "NIFTY22500CE",
                "quantity": 75,
                "instrument_token": 101,
                "price": 100.0,
            },
            {
                "leg_id": "long_pe",
                "transaction_type": "BUY",
                "tradingsymbol": "NIFTY22300PE",
                "quantity": 75,
                "instrument_token": 102,
                "price": 60.0,
            },
        ],
        protection={
            "underlying": "NIFTY",
            "rules": [
                {"metric": "index_ltp", "operator": "lte", "threshold": 22000.0, "action": "exit"}
            ],
        },
    )


def test_live_option_metrics_use_signed_premium_and_own_fill_mtm():
    now = datetime(2026, 4, 25, 12, 0, tzinfo=timezone.utc)

    async def index_token(_underlying, _exchange):
        return 1

    async def read_tick(token):
        ticks = {
            1: {"last_price": 21900.0, "received_at": now.isoformat()},
            101: {"last_price": 140.0, "received_at": now.isoformat()},
            102: {"last_price": 80.0, "received_at": now.isoformat()},
        }
        return ticks.get(token)

    run = _option_run()
    run.trades = [
        {
            "leg_id": "short_ce",
            "transaction_type": "SELL",
            "quantity": 75,
            "price": 100.0,
            "phase": "entry",
        },
        {
            "leg_id": "long_pe",
            "transaction_type": "BUY",
            "quantity": 75,
            "price": 60.0,
            "phase": "entry",
        },
    ]

    metrics, errors = asyncio.run(derive_live_option_protection_metrics(
        run,
        index_token_resolver=index_token,
        index_tick_loader=read_tick,
        option_tick_loader=read_tick,
        now=now,
    ))

    assert metrics["index_ltp"] == 21900.0
    # Short credit minus long debit, per one 75-quantity structure unit.
    assert metrics["combined_premium"] == 60.0
    # (60 - 40) / 40.
    assert metrics["combined_premium_change_pct"] == 50.0
    # Short lost 75*40, long gained 75*20.
    assert metrics["strategy_mtm"] == -1500.0
    assert metrics["open_quantity"] == 150
    assert errors == {}


def test_live_option_metrics_derive_all_greeks_from_signed_units():
    now = datetime(2026, 4, 25, 12, 0, tzinfo=timezone.utc)

    async def index_token(_underlying, _exchange):
        return 1

    async def read_tick(token):
        ticks = {
            1: {"last_price": 21900.0, "received_at": now.isoformat()},
            101: {"last_price": 140.0, "received_at": now.isoformat()},
            102: {"last_price": 80.0, "received_at": now.isoformat()},
        }
        return ticks.get(token)

    received = now + timedelta(milliseconds=10)

    async def greeks_loader(underlying, expiry_key):
        assert underlying == "NIFTY"
        assert expiry_key == "2026-05-26"
        return {
            "contracts": [
                {
                    "strike": 22500,
                    "ce": {
                        "tsym": "NIFTY22500CE", "token": 101,
                        "delta": 0.4,
                        "gamma": 0.001,
                        "theta": -2.0,
                        "vega": 8.0,
                        "updated_at": received.isoformat(),
                    },
                },
                {
                    "strike": 22300,
                    "pe": {
                        "tsym": "NIFTY22300PE", "token": 102,
                        "delta": -0.3,
                        "gamma": 0.0009,
                        "theta": -1.4,
                        "vega": 6.5,
                        "updated_at": received.isoformat(),
                    },
                },
            ],
        }

    run = _option_run()
    for leg in run.legs:
        leg["expiry_key"] = "2026-05-26"
    run.trades = [
        {
            "leg_id": "short_ce",
            "transaction_type": "SELL",
            "quantity": 75,
            "price": 100.0,
            "phase": "entry",
        },
        {
            "leg_id": "long_pe",
            "transaction_type": "BUY",
            "quantity": 75,
            "price": 60.0,
            "phase": "entry",
        },
    ]

    metrics, errors = asyncio.run(derive_live_option_protection_metrics(
        run,
        index_token_resolver=index_token,
        index_tick_loader=read_tick,
        option_tick_loader=read_tick,
        option_greeks_loader=greeks_loader,
        now=now, clock=lambda: received,
    ))

    # Short 75 CE, long 75 PE.
    assert metrics["net_delta"] == -75.0 * 0.4 + 75.0 * -0.3
    assert metrics["net_gamma"] == -75.0 * 0.001 + 75.0 * 0.0009
    assert metrics["net_theta"] == 45.0
    assert metrics["net_vega"] == -75.0 * 8.0 + 75.0 * 6.5
    assert "net_delta" not in errors
    assert "net_vega" not in errors


def test_live_option_metrics_omit_all_greeks_when_a_leg_is_stale():
    now = datetime(2026, 4, 25, 12, 0, tzinfo=timezone.utc)

    async def index_token(_underlying, _exchange):
        return 1

    async def read_tick(token):
        return {"last_price": 100.0, "received_at": now.isoformat()}

    async def greeks_loader(_underlying, _expiry_key):
        return {
            "contracts": [
                {
                    "strike": 22500,
                    "ce": {
                        "tsym": "NIFTY22500CE", "token": 101,
                        "delta": 0.4,
                        "gamma": 0.001,
                        "theta": -2.0,
                        "vega": 8.0,
                        # 30 seconds stale, past the 10-second freshness bound.
                        "updated_at": "2026-04-25T11:59:30+00:00",
                    },
                },
                {
                    "strike": 22300,
                    "pe": {
                        "tsym": "NIFTY22300PE", "token": 102,
                        "delta": -0.3,
                        "gamma": 0.0009,
                        "theta": -1.4,
                        "vega": 6.5,
                        "updated_at": now.isoformat(),
                    },
                },
            ],
        }

    run = _option_run()
    for leg in run.legs:
        leg["expiry_key"] = "2026-05-26"
    run.trades = [
        {"leg_id": "short_ce", "transaction_type": "SELL", "quantity": 75, "price": 100.0, "phase": "entry"},
        {"leg_id": "long_pe", "transaction_type": "BUY", "quantity": 75, "price": 60.0, "phase": "entry"},
    ]

    metrics, errors = asyncio.run(derive_live_option_protection_metrics(
        run,
        index_token_resolver=index_token,
        index_tick_loader=read_tick,
        option_tick_loader=read_tick,
        option_greeks_loader=greeks_loader,
        now=now,
    ))

    assert "net_delta" not in metrics
    assert "net_vega" not in metrics
    assert "older than 10 seconds" in errors["net_delta"]
    for name in ("net_vega", "net_theta", "net_gamma"):
        assert name not in metrics
        assert errors[name] == errors["net_delta"]


@pytest.mark.parametrize("short_fill", [None, {}, {"transaction_type": "BUY"}, {"quantity": 1.5},
                                        {"instrument_token": 999}])
def test_unconfirmed_legs_do_not_fabricate_greeks_or_block_the_index_guard(short_fill):
    from unittest.mock import AsyncMock

    now = datetime(2026, 4, 25, 12, 0, tzinfo=timezone.utc)
    run = _option_run()
    for leg in run.legs:
        leg["expiry_key"] = "2026-05-26"
    if short_fill is not None:
        run.trades = [{"leg_id": "long_pe", "transaction_type": "BUY", "quantity": 75, "price": 60}]
        if short_fill:
            run.trades.append({"leg_id": "short_ce", "transaction_type": "SELL", "quantity": 75,
                               "price": 100, **short_fill})
    loader = AsyncMock()
    tick = AsyncMock(return_value={"last_price": 21900.0, "received_at": now.isoformat()})
    metrics, errors = asyncio.run(derive_live_option_protection_metrics(
        run, index_token_resolver=AsyncMock(return_value=1), index_tick_loader=tick,
        option_tick_loader=tick, option_greeks_loader=loader, now=now,
    ))
    loader.assert_not_awaited()
    assert "net_theta" in errors and "net_delta" not in metrics
    assert evaluate_option_protection_state(run=run, metric_snapshot=metrics)["triggered"]


def test_live_option_metrics_omit_stale_market_inputs():
    now = datetime(2026, 4, 25, 12, 0, tzinfo=timezone.utc)

    async def index_token(_underlying, _exchange):
        return 1

    async def read_tick(token):
        if token == 1:
            return {"last_price": 21900.0, "received_at": "2026-04-25T11:59:45+00:00"}
        return {"last_price": 100.0, "received_at": now.isoformat()}

    metrics, errors = asyncio.run(derive_live_option_protection_metrics(
        _option_run(),
        index_token_resolver=index_token,
        index_tick_loader=read_tick,
        option_tick_loader=read_tick,
        now=now,
    ))

    assert "index_ltp" not in metrics
    # Index staleness omits only the dependent index metric; option premium is
    # independently derived from fresh option ticks.
    assert metrics["combined_premium"] == 0.0
    assert metrics["combined_premium_change_pct"] == -100.0
    assert metrics["strategy_mtm"] == 3000.0
    assert errors["index_ltp"].startswith("underlying index LTP")


def test_live_snapshot_never_backfills_a_missing_metric_from_metadata():
    run = _option_run()
    run.metadata = {
        "protection_metrics": {
            "index_ltp": 21900.0,
            "as_of": "2020-01-01T00:00:00+00:00",
        }
    }
    run.trades = [
        {
            "leg_id": "short_ce",
            "transaction_type": "SELL",
            "quantity": 75,
            "price": 100.0,
        }
    ]

    verdict = evaluate_option_protection_state(
        run=run,
        metric_snapshot={"open_quantity": 75},
    )

    assert verdict["triggered"] is False
    assert "index_ltp" not in verdict["metrics"]


def test_latest_metric_unavailability_is_exposed_for_the_increase_gate():
    from backend.api.routers.worker_protection import (
        _build_option_observation_snapshot,
        _option_gate_status,
    )

    run = _option_run()
    run.metadata = {
        "protection_metrics": {"open_quantity": 75},
        "protection_metric_observations": {
            "index_ltp": {
                "available": False,
                "observed_at": None,
                "checked_at": "2026-09-27T04:00:00+00:00",
                "reason": "underlying index LTP is missing or stale",
            }
        },
    }

    verdict = evaluate_option_protection_state(run=run)

    assert verdict["triggered"] is False
    assert verdict["unavailable_metrics"] == [
        {
            "metric": "index_ltp",
            "observed_at": None,
            "checked_at": "2026-09-27T04:00:00+00:00",
            "unavailable_since": "2026-09-27T04:00:00+00:00",
            "reason": "underlying index LTP is missing or stale",
        }
    ]
    snapshot = _build_option_observation_snapshot(run)
    assert snapshot["triggered"] is False
    assert snapshot["blocking"] is True
    assert snapshot["blocking_reason"] == "OPTIONS_PROTECTION_METRIC_UNAVAILABLE"
    assert _option_gate_status(snapshot) == "__options_protection_state_unavailable__"


def test_structure_market_exits_always_carry_market_protection():
    orders, _detail = build_structure_exit_orders(
        [
            {
                "tradingsymbol": "NIFTY26MAY25000CE",
                "side": "SELL",
                "quantity": -75,
                "exchange": "NFO",
                "product": "NRML",
            }
        ]
    )

    assert orders[0]["order_type"] == "MARKET"
    assert orders[0]["market_protection"] == -1


def test_zero_entry_premium_preserves_absolute_premium_and_mtm():
    now = datetime(2026, 4, 25, 12, 0, tzinfo=timezone.utc)
    state = _option_run()
    state.legs[1]["price"] = 100.0

    async def spot_token(_underlying, _exchange):
        return 1

    async def tick(token):
        return {"last_price": {1: 22_000, 101: 104, 102: 101}[token], "received_at": now}

    metrics, errors = asyncio.run(derive_live_option_protection_metrics(
        state, index_token_resolver=spot_token, index_tick_loader=tick, option_tick_loader=tick, now=now,
    ))

    assert metrics["combined_premium"] == 3
    assert metrics["strategy_mtm"] == -225
    assert "combined_premium_change_pct" not in metrics
    assert errors["combined_premium_change_pct"] == "entry combined premium was zero"


def test_policy_version_changes_when_the_frozen_rules_change():
    from backend.options.protection.ownership import option_protection_policy_version

    def policy(threshold):
        return {
            "structure_digest": "d",
            "protection_policy": {"naked": False, "rules": [{"key": "stop_loss", "threshold": threshold}]},
        }

    assert option_protection_policy_version(policy(-1000)) != option_protection_policy_version(policy(-2000))
    assert option_protection_policy_version(policy(-1000)) == option_protection_policy_version(policy(-1000))


def test_metric_unavailable_since_is_exposed_in_protection_status():
    from backend.api.routers.worker_protection import _build_option_observation_snapshot

    run = _option_run()
    run.metadata = {
        "protection_metrics": {"open_quantity": 75},
        "protection_metric_observations": {
            "index_ltp": {
                "available": False,
                "observed_at": None,
                "checked_at": "2026-09-27T04:05:00+00:00",
                "unavailable_since": "2026-09-27T04:00:00+00:00",
                "reason": "stale",
            }
        },
    }

    snapshot = _build_option_observation_snapshot(run)

    assert snapshot["metric_unavailable_since"] == "2026-09-27T04:00:00+00:00"
    assert snapshot["triggered"] is False



def test_staged_exit_marks_include_priced_closed_legs():
    run = _option_run()
    run.status = "exiting"
    for leg in run.legs:
        leg["quantity"] = 20
    run.trades = [
        {"leg_id": "short_ce", "transaction_type": "SELL", "quantity": 20, "price": 80},
        {"leg_id": "long_pe", "transaction_type": "BUY", "quantity": 20, "price": 100},
        {"leg_id": "short_ce", "transaction_type": "BUY", "quantity": 20, "price": 135.1},
    ]
    now = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)

    async def spot_token(*_):
        return 1

    async def tick(token):
        if token == 101:
            raise AssertionError("A closed leg needs no tick")
        return {"last_price": {1: 22000, 102: 168.9}[token], "received_at": now}

    metrics, errors = asyncio.run(derive_live_option_protection_metrics(
        run, index_token_resolver=spot_token, index_tick_loader=tick, option_tick_loader=tick, now=now,
    ))
    assert errors == {}
    assert metrics["strategy_mtm"] == 276
    assert metrics["combined_premium"] == -33.8
    assert metrics["premium_change_pct"] == 69
    assert metrics["combined_premium_change_pct"] == -69

    del run.trades[-1]["price"]
    metrics, errors = asyncio.run(derive_live_option_protection_metrics(
        run, index_token_resolver=spot_token, index_tick_loader=tick, option_tick_loader=tick, now=now,
    ))
    assert "strategy_mtm" not in metrics
    assert "confirmed option exit fill prices" in errors["strategy_mtm"]
    assert errors["premium_change_pct"] == errors["max_profit_captured_pct"] == errors["strategy_mtm"]


@pytest.mark.parametrize(("case", "metric", "role", "operator", "threshold", "before", "at"), [
    ("neutral_lower", "index_ltp", "hard_stop", "lte", 90, 90.01, 90),
    ("neutral_upper", "index_ltp", "hard_stop", "gte", 110, 109.99, 110),
    ("neutral_profit", "premium_change_pct", "profit_target", "gte", 50, 49.99, 50),
    ("neutral_trailing", "premium_change_pct", "trailing_stop", "lte", 30, 15.01, 15),
    ("debit_stop", "premium_change_pct", "hard_stop", "lte", -40, -39.99, -40),
    ("debit_max_profit", "max_profit_captured_pct", "profit_target", "gte", 50, 49.99, 50),
    ("long_vol_trailing", "premium_change_pct", "trailing_stop", "lte", 30, 15.01, 15),
    ("time_exit", "nse_minutes", "hard_stop", "gte", 915, 914, 915),
    ("max_loss", "strategy_mtm", "emergency_guard", "lte", -276, -275.99, -276),
])
def test_whole_strategy_thresholds_recommend_a_short_first_exit(case, metric, role, operator, threshold, before, at):
    run = _option_run()
    run.status = "entered"
    rule = dict(key=case, metric=metric, role=role, operator=operator, threshold=threshold)
    trailing_state = None
    if role == "trailing_stop":
        rule.update(activate_at=30, trail_by=15)
        armed = evaluate_option_protection_state(
            run=run, protection={"rules": [rule]}, metric_snapshot={metric: 30, "open_quantity": 150},
        )
        assert not armed["triggered"]
        trailing_state = armed["trailing_state"]
    for value in (before, at):
        verdict = evaluate_option_protection_state(
            run=run, protection={"rules": [rule]}, trailing_state=trailing_state,
            metric_snapshot={metric: value, "open_quantity": 150},
        )
        assert verdict["triggered"] == (value == at)
    assert verdict["matched_rule"]["key"] == case
    # The staged adapter's recommendation starts with the short close.
    assert verdict["recommended_exit_orders"][0]["transaction_type"] == "BUY"


@pytest.mark.parametrize(("side", "entry", "mark", "threshold"), [
    ("SELL", 100, 200, -100),
    ("BUY", 36.5, 21.9, -40),
])
def test_premium_stop_uses_actual_credit_or_debit(side, entry, mark, threshold):
    now = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)
    run = _option_run()
    run.status = "entered"
    run.legs = [{**run.legs[0], "transaction_type": side}]
    run.trades = [{"leg_id": "short_ce", "transaction_type": side, "quantity": 75, "price": entry}]

    async def spot_token(*_):
        return None

    async def tick(_):
        return {"last_price": mark, "received_at": now}

    metrics, _errors = asyncio.run(derive_live_option_protection_metrics(
        run, index_token_resolver=spot_token, index_tick_loader=tick, option_tick_loader=tick, now=now,
    ))
    assert metrics["premium_change_pct"] == threshold
    verdict = evaluate_option_protection_state(
        run=run, metric_snapshot=metrics,
        protection={"rules": [{"metric": "premium_change_pct", "operator": "lte", "threshold": threshold}]},
    )
    assert verdict["triggered"]


def test_worker_protection_retries_stale_leg_then_withholds_stalled_basket(monkeypatch):
    import json
    from datetime import timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, call

    from backend.app.background import _protection_tick_loader
    from backend.broker_api.core import redis_events

    now = datetime(2026, 12, 17, 5, 0, tzinfo=timezone.utc)

    def tick(token, price, age=0):
        stamp = (now - timedelta(seconds=age)).isoformat()
        return dict(instrument_token=token, last_price=price, received_at=stamp, exchange_timestamp=stamp)

    local = {1: tick(1, 22000), 101: tick(101, 200, 11), 102: tick(102, 80)}
    redis = AsyncMock()
    redis.mget.return_value = [json.dumps(tick(101, 140, 1))]
    monkeypatch.setattr(redis_events, "get_redis", lambda: redis)
    loader = _protection_tick_loader(SimpleNamespace(latest_ticks=local))
    run = _option_run()
    run.trades = [dict(leg, phase="entry") for leg in run.legs]

    def evaluate():
        return asyncio.run(derive_live_option_protection_metrics(
            run, index_token_resolver=AsyncMock(return_value=1),
            index_tick_loader=loader, option_tick_loader=loader, now=now,
        ))

    recovered, initial_errors = evaluate()
    now += timedelta(seconds=11)
    local.update({1: tick(1, 22001), 102: tick(102, 81)})
    stalled, errors = evaluate()
    assert "option_ltp:NIFTY22500CE" in errors
    assert "combined_premium" not in stalled and "strategy_mtm" not in stalled
    assert stalled["index_ltp"] == 22001
    assert redis.mget.await_args_list == [call(["market:tick:101"])] * 2
    assert recovered["combined_premium"] == 60
    assert recovered["strategy_mtm"] == -1500
    assert not initial_errors

    local[101] = tick(101, 150)
    redis.reset_mock()
    assert evaluate()[0]["combined_premium"] == 69
    redis.mget.assert_not_awaited()

    # Fresh receipts cannot rescue old exchange observations. One missing
    # token and one stale mark share a read, with each result verified.
    del local[1]
    local[101]["exchange_timestamp"] = tick(101, 150, 11)["exchange_timestamp"]
    redis.mget.return_value = [json.dumps(tick(1, 22002)), json.dumps(tick(102, 150))]
    metrics, errors = evaluate()
    redis.mget.assert_awaited_once_with(["market:tick:1", "market:tick:101"])
    assert metrics["index_ltp"] == 22002
    assert "option_ltp:NIFTY22500CE" in errors and "strategy_mtm" not in metrics

    redis.mget.return_value = [b"invalid", json.dumps(local[101])]
    metrics, errors = evaluate()
    assert "index_ltp" in errors and "option_ltp:NIFTY22500CE" in errors
    assert "combined_premium" not in metrics


@pytest.mark.parametrize("redis", [False, True])
def test_option_marks_use_one_completion_time_and_reject_stale_or_future_ticks(redis):
    from unittest.mock import AsyncMock

    from backend.options.protection.live_metrics import CachedTickLoader

    run = _option_run()
    run.trades = [dict(leg, phase="entry") for leg in run.legs]
    start = datetime(2026, 12, 24, 5, tzinfo=timezone.utc)

    def evaluate(receipt_ms, exchange_ms, other_ms=-100):
        def tick(token, price, received, exchanged):
            return dict(instrument_token=token, last_price=price,
                        received_at=start + timedelta(milliseconds=received),
                        exchange_timestamp=start + timedelta(milliseconds=exchanged))

        ticks = {1: tick(1, 22000, -90, -650), 101: tick(101, 140, receipt_ms, exchange_ms),
                 102: tick(102, 80, other_ms, other_ms)}
        elapsed = 8

        async def fallback(tokens):
            nonlocal elapsed
            elapsed = 15
            return {token: ticks[token] for token in tokens}

        loader = CachedTickLoader({k: v for k, v in ticks.items() if not (redis and k == 101)}, fallback)
        return asyncio.run(derive_live_option_protection_metrics(
            run, index_token_resolver=AsyncMock(return_value=1), index_tick_loader=loader,
            option_tick_loader=loader, now=start, clock=lambda: start + timedelta(milliseconds=elapsed),
        ))[0]

    metrics = evaluate(7, -1200)
    assert metrics["strategy_mtm"] == -1500
    assert evaluate_option_protection_state(
        run=run, protection={"rules": [{"metric": "strategy_mtm", "operator": "lte", "threshold": -1500}]},
        metric_snapshot=metrics,
    )["triggered"]
    for receipt, exchange in [(20, -100), (7, 20), (7, -11000), (-11000, -11000)]:
        assert "strategy_mtm" not in evaluate(receipt, exchange)
    # Valid at the first read, but expired by the time Redis returns.
    expiring = evaluate(7, -1200, -9990)
    assert ("strategy_mtm" in expiring) is (not redis)
    assert expiring["index_ltp"] == 22000


def test_worker_protection_bounds_redis_wait_and_keeps_independent_index(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from backend.app.background import _protection_tick_loader
    from backend.broker_api.core import redis_events

    now = datetime(2026, 12, 17, 5, 0, tzinfo=timezone.utc)
    local = {1: {"instrument_token": 1, "last_price": 22000, "received_at": now}}
    cancelled = False

    async def stalled_read(keys):
        nonlocal cancelled
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            cancelled = True
            raise

    redis = AsyncMock()
    redis.mget.side_effect = stalled_read
    monkeypatch.setattr(redis_events, "get_redis", lambda: redis)
    loader = _protection_tick_loader(SimpleNamespace(latest_ticks=local))
    metrics, errors = asyncio.run(derive_live_option_protection_metrics(
        _option_run(), index_token_resolver=AsyncMock(return_value=1),
        index_tick_loader=loader, option_tick_loader=loader, now=now,
    ))
    redis.mget.assert_awaited_once_with(["market:tick:101", "market:tick:102"])
    assert cancelled
    assert metrics["index_ltp"] == 22000 and "combined_premium" not in metrics
    assert "option_ltp:NIFTY22500CE" in errors and "option_ltp:NIFTY22300PE" in errors


@pytest.fixture
def protection_feed():
    from datetime import timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from backend.options.protection.live_metrics import CachedTickLoader

    run = _option_run()
    run.status = "entered"
    run.trades = [dict(leg, phase="entry") for leg in run.legs]
    now = datetime(2026, 12, 17, 5, 0, tzinfo=timezone.utc)

    def row(token, price, age=1):
        stamp = now - timedelta(seconds=age)
        return dict(instrument_token=token, last_price=price, timestamp=stamp, received_at=stamp,
                    exchange_timestamp=stamp, last_trade_time=stamp)

    local = {1: row(1, 22000), 101: row(101, 200, 20), 102: row(102, 80)}
    redis = AsyncMock(return_value={})
    rest = AsyncMock(return_value={"NFO:NIFTY22500CE": row(101, 140)})
    loader = CachedTickLoader(local, redis, quotes=rest, clock=lambda: now)

    def evaluate():
        return asyncio.run(derive_live_option_protection_metrics(
            run, index_token_resolver=AsyncMock(return_value=1),
            index_tick_loader=loader, option_tick_loader=loader, now=now,
        ))

    return SimpleNamespace(run=run, row=row, local=local, redis=redis, rest=rest, evaluate=evaluate)


def test_rest_marks_protect_known_levels_without_advancing_trailing_history(protection_feed):
    feed = protection_feed
    # Both legs missing. One read, with Kite wall time decoded as IST.
    del feed.local[102]
    feed.rest.return_value["NFO:NIFTY22300PE"] = feed.row(102, 80)
    feed.rest.return_value["NFO:NIFTY22500CE"]["last_trade_time"] = "2026-12-17 10:29:59"
    marks, errors = feed.evaluate()
    feed.rest.assert_awaited_once_with(["NFO:NIFTY22500CE", "NFO:NIFTY22300PE"])
    assert not errors and marks["strategy_mtm"] == -1500
    assert marks["quote_coverage"]["status"] == "degraded"
    assert marks["quote_coverage"]["legs"]["short_ce"] == {
        "symbol": "NFO:NIFTY22500CE", "source": "rest", "age_seconds": 1.0,
    }
    assert feed.local[101]["last_price"] == 200 and 102 not in feed.local
    assert "net_delta" not in marks
    trail = dict(metric="strategy_mtm", role="trailing_stop", threshold=1000, operator="lte",
                 activate_at=1000, trail_by=500)

    def verdict(snapshot, previous=None):
        return evaluate_option_protection_state(
            run=feed.run, protection={"rules": [trail]}, metric_snapshot=snapshot, trailing_state=previous,
        )

    peak = verdict({"strategy_mtm": 1200, "open_quantity": 150})["trailing_state"]
    high = dict(marks, strategy_mtm=4000)
    assert not verdict(high)["trailing_state"]
    assert verdict(high, peak)["trailing_state"] == peak
    breached = verdict(marks, peak)
    assert breached["triggered"] and not breached["trailing_observed"]


@pytest.mark.parametrize("failure", ["missing", "wrong_token", "stale_trade", "future", "skew", "throttled"])
def test_unverified_rest_marks_withhold_basket_and_leave_time_exit_active(protection_feed, failure):
    feed = protection_feed
    quote = feed.rest.return_value["NFO:NIFTY22500CE"]
    if failure == "missing":
        feed.rest.return_value = {}
    elif failure == "wrong_token":
        quote["instrument_token"] = 102
    elif failure == "stale_trade":
        quote["last_trade_time"] = feed.row(101, 140, 11)["timestamp"]
    elif failure == "future":
        quote["timestamp"] = feed.row(101, 140, -1)["timestamp"]
    elif failure == "skew":
        quote.update(feed.row(101, 140, 5))
    else:
        feed.rest.side_effect = RuntimeError("429")
    metrics, errors = feed.evaluate()
    assert metrics["quote_coverage"]["status"] == "unavailable"
    assert "strategy_mtm" in errors and "strategy_mtm" not in metrics
    assert "combined_premium" not in metrics and metrics["index_ltp"] == 22000
    assert evaluate_option_protection_state(
        run=feed.run, metric_snapshot=dict(metrics, nse_minutes=900),
        protection={"rules": [{"metric": "nse_minutes", "operator": "gte", "threshold": 890}]},
    )["triggered"]


@pytest.mark.parametrize("source", ["local", "redis"])
def test_recovered_stream_wins_over_late_rest_without_overwriting_cache(protection_feed, source):
    feed = protection_feed

    async def late(keys):
        recovered = feed.row(101, 130, 0)
        if source == "local":
            feed.local[101] = recovered
        else:
            feed.redis.return_value = {101: recovered}
        return {"NFO:NIFTY22500CE": feed.row(101, 999)}

    feed.rest.side_effect = late
    metrics, errors = feed.evaluate()
    assert not errors and metrics["combined_premium"] == 50
    assert metrics["quote_coverage"]["legs"]["short_ce"]["source"] == source
    feed.evaluate()
    feed.rest.assert_awaited_once()


def test_worker_rest_reader_is_opt_in_and_uses_priority_batcher(monkeypatch):
    from unittest.mock import AsyncMock

    from backend.app.background import _protection_tick_loader
    from backend.market.sources.kite_source import KiteSource

    quote = AsyncMock(return_value={})
    monkeypatch.setattr(KiteSource, "quote", quote)
    monkeypatch.delenv("PROTECTION_REST_QUOTES", raising=False)
    assert _protection_tick_loader(None).quotes is None
    monkeypatch.setenv("PROTECTION_REST_QUOTES", "1")
    reader = _protection_tick_loader(None)
    asyncio.run(reader.quotes(["NFO:NIFTY22500CE"]))
    quote.assert_awaited_once_with(["NFO:NIFTY22500CE"], protection=True)


def test_rest_requires_confirmed_exposure_and_verified_fill_prices(protection_feed):
    feed = protection_feed
    del feed.run.trades[0]["price"]
    metrics, errors = feed.evaluate()
    assert "strategy_mtm" not in metrics and "fill prices" in errors["strategy_mtm"]
    feed.run.trades.clear()
    feed.rest.reset_mock()
    assert "strategy_mtm" not in feed.evaluate()[0]
    feed.rest.assert_not_awaited()


def test_residual_stop_uses_entry_vwap_and_keeps_realized_profit_separate():
    from backend.options.protection.live_metrics import open_option_positions
    from backend.options.protection.metrics import option_pnl_metrics
    from examples.hosted_platform.options_scale_out import scale_out_policy

    run = _option_run()
    run.status = "entered"
    for leg in run.legs:
        leg.update(exchange="NFO", product="MIS", lot_size=75)
    run.completed_legs = ["short_ce", "long_pe"]
    previous = [dict(leg, quantity=150) for leg in run.legs]
    run.metadata.update(structure_generation=2, structure_generation_history=[{"generation": 1, "legs": previous}])
    run.trades = [
        dict(leg_id="short_ce", transaction_type="SELL", quantity=75, price=90),
        dict(leg_id="short_ce", transaction_type="SELL", quantity=75, price=110),
        dict(leg_id="long_pe", transaction_type="BUY", quantity=150, price=60),
        dict(leg_id="short_ce", transaction_type="BUY", quantity=75, price=80),
        dict(leg_id="long_pe", transaction_type="SELL", quantity=75, price=55),
    ]
    policy = scale_out_policy(
        guard={"key": "index_guard", "role": "emergency_guard", "metric": "index_ltp", "operator": "lte",
               "threshold": 22000}, remaining_units=1, gross_floor_inr=1200, cost_allowance_inr=25,
    )

    def observed(short_mark):
        return option_pnl_metrics(run, open_option_positions(run), {"short_ce": short_mark, "long_pe": 60})[0]

    def matched(metrics):
        return evaluate_option_protection_state(run=run, protection=policy, metric_snapshot=metrics)["matched_rule"]

    metrics = observed(100)
    assert metrics["residual_mtm"] == 0 and metrics["strategy_mtm"] == 1125
    assert matched(metrics)["key"] == "remaining_at_entry"
    assert matched(observed(99))["key"] == "run_floor"
    assert not matched(observed(98))
    run.status = "adjusting"
    assert "residual_mtm" not in observed(100)
    assert matched({**observed(100), "index_ltp": 21900})["key"] == "index_guard"
    run.status = "entered"
    previous[0]["instrument_token"] = 999
    assert "residual_mtm" not in observed(100)
    previous[0]["instrument_token"] = 101
    del run.trades[0]["price"]
    assert "residual_mtm" not in observed(100)

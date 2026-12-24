"""Trailing stop: pure ratchet, evaluator precedence and durable best value."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.options.execution.durable_store import DurableOptionRunStore
from backend.options.execution.models import OptionRunCreateRequest, OptionRunState
from backend.options.protection.evaluator import advance_trailing_state, evaluate_option_rules, trailing_state_key
from backend.options.protection.runtime import evaluate_option_protection_state, normalize_protection_config

TRAIL = {
    "key": "trailing_stop", "metric": "strategy_mtm", "role": "trailing_stop", "operator": "lte",
    "threshold": 1000.0, "activate_at": 1000.0, "trail_by": 500.0, "action": "exit",
}
TRAIL_KEY = trailing_state_key(TRAIL)
HARD = {"key": "stop", "metric": "strategy_mtm", "role": "hard_stop", "operator": "lte", "threshold": -2000.0}
TARGET = {"key": "target", "metric": "strategy_mtm", "role": "profit_target", "operator": "gte", "threshold": 5000.0}


def _step(state, mtm, rules=(TRAIL,), precedence=("hard_stop", "trailing_stop")):
    metrics = {"strategy_mtm": mtm}
    state = advance_trailing_state(metrics=metrics, rules=rules, state=state)
    hit = evaluate_option_rules(metrics=metrics, rules=rules, precedence=precedence, trailing_state=state)
    return state, hit


def test_trailing_is_inactive_below_activation_and_never_fires():
    state, hit = _step({}, 900.0)
    assert state == {} and hit is None
    state, hit = _step(state, -300.0)
    assert state == {} and hit is None


def test_trailing_activates_then_ratchets_up_only():
    state, hit = _step({}, 1200.0)
    assert state[TRAIL_KEY]["best"] == 1200.0 and hit is None
    state, hit = _step(state, 1800.0)
    assert state[TRAIL_KEY]["best"] == 1800.0
    assert state[TRAIL_KEY]["stop_level"] == 1300.0
    state, hit = _step(state, 1500.0)  # falling back never lowers best
    assert state[TRAIL_KEY]["best"] == 1800.0 and hit is None


def test_trailing_fires_at_best_minus_trail_and_not_before():
    state, _ = _step({}, 1800.0)
    state, hit = _step(state, 1301.0)
    assert hit is None
    state, hit = _step(state, 1300.0)
    assert hit is not None and hit["key"] == "trailing_stop"


def test_trailing_stays_armed_after_falling_below_activation():
    state, _ = _step({}, 1100.0)
    state, hit = _step(state, 600.0)
    assert hit is not None


def test_a_missing_metric_neither_moves_nor_fires():
    state, _ = _step({}, 1800.0)
    metrics = {"strategy_mtm": None}
    assert advance_trailing_state(metrics=metrics, rules=[TRAIL], state=state) == state
    assert advance_trailing_state(metrics={}, rules=[TRAIL], state=state) == state
    assert evaluate_option_rules(
        metrics=metrics, rules=[TRAIL], precedence=["trailing_stop"], trailing_state=state
    ) is None


def test_no_state_means_no_fire():
    assert evaluate_option_rules(
        metrics={"strategy_mtm": -9999.0}, rules=[TRAIL], precedence=["trailing_stop"], trailing_state=None
    ) is None


def test_precedence_is_emergency_hard_trailing_target():
    config = normalize_protection_config({"rules": [dict(TARGET), dict(TRAIL), dict(HARD)]})
    assert config["precedence"][:3] == ["hard_stop", "trailing_stop", "profit_target"]
    # An explicit precedence is kept as the caller wrote it.
    kept = normalize_protection_config({"rules": [dict(TRAIL)], "precedence": ["trailing_stop"]})
    assert kept["precedence"] == ["trailing_stop"]


def test_new_policy_precedence_is_applied_after_merging_sources():
    from backend.api.services.protection_runtime import WorkerProtectionRuntime
    from backend.options.protection.runtime import OPTION_EXIT_PRECEDENCE

    emergency = {**HARD, "key": "emergency", "role": "emergency_guard", "metric": "index_ltp"}
    owner = {"policy": {
        "protection_policy": {"rules": [TARGET], "precedence": list(OPTION_EXIT_PRECEDENCE)},
        "rules": [HARD, emergency],
    }}
    run = _run()
    assert WorkerProtectionRuntime._option_rule_config(run, owner)["precedence"] == list(OPTION_EXIT_PRECEDENCE)
    run.protection = None
    assert WorkerProtectionRuntime._option_rule_config(run, owner)["precedence"] == [
        "emergency_guard", "hard_stop", "profit_target",
    ]


def test_trailing_rule_validation():
    with pytest.raises(ValueError, match="needs trail_by"):
        normalize_protection_config({"rules": [{**TRAIL, "trail_by": None}]})
    with pytest.raises(ValueError, match="above zero"):
        normalize_protection_config({"rules": [{**TRAIL, "trail_by": 0}]})
    with pytest.raises(ValueError, match="strategy_mtm"):
        normalize_protection_config({"rules": [{**TRAIL, "metric": "index_ltp"}]})
    rule = normalize_protection_config({"rules": [dict(TRAIL)]})["rules"][0]
    assert (rule["activate_at"], rule["trail_by"], rule["role"]) == (1000.0, 500.0, "trailing_stop")


def _run(metadata=None):
    return OptionRunState(
        strategy_run_id="opt_run_trail", strategy_name="t", product="NRML", status="entered",
        legs=[{"leg_id": "a", "transaction_type": "SELL", "tradingsymbol": "NIFTY25000CE", "quantity": 75}],
        trades=[{"leg_id": "a", "transaction_type": "SELL", "quantity": 75, "price": 100.0, "phase": "entry"}],
        protection={"rules": [dict(TRAIL)]}, metadata=dict(metadata or {}),
    )


def test_state_evaluation_reads_stored_best_and_reports_the_change():
    run = _run({"trailing_stops": _step({}, 1800.0)[0]})
    ok = evaluate_option_protection_state(run=run, metric_snapshot={"strategy_mtm": 1400.0})
    assert not ok["triggered"] and not ok["trailing_changed"]
    fire = evaluate_option_protection_state(run=run, metric_snapshot={"strategy_mtm": 1300.0})
    assert fire["triggered"] and fire["matched_rule"]["key"] == "trailing_stop"
    up = evaluate_option_protection_state(run=run, metric_snapshot={"strategy_mtm": 2000.0})
    assert up["trailing_changed"] and up["trailing_state"][TRAIL_KEY]["best"] == 2000.0


def test_without_a_live_snapshot_trailing_never_fires_or_moves():
    run = _run({"trailing_stops": {"trailing_stop": {"best": 1800.0}}})
    run.metadata["protection_metrics"] = {"strategy_mtm": 100.0}
    verdict = evaluate_option_protection_state(run=run)
    assert not verdict["triggered"] and not verdict["trailing_changed"]


def test_trailing_requires_complete_entry_and_resets_for_generation_or_rule_change():
    run = _run()
    for status, pending, failed in [("partial_entry", [], []), ("entered", ["b"], []), ("entered", [], ["b"])]:
        run.status, run.pending_legs, run.failed_legs = status, pending, failed
        partial = evaluate_option_protection_state(run=run, metric_snapshot={"strategy_mtm": 1800.0})
        assert not partial["trailing_changed"] and not partial["triggered"]
    run.failed_legs = []
    assert not evaluate_option_protection_state(run=run, metric_snapshot={"strategy_mtm": 1050.0})["triggered"]

    run.metadata["trailing_stops"] = _step({}, 1800.0)[0]
    run.metadata["structure_generation"] = 2
    new = evaluate_option_protection_state(run=run, metric_snapshot={"strategy_mtm": 1050.0})
    assert not new["triggered"]
    assert new["trailing_state"][TRAIL_KEY]["best"] == 1050.0
    assert new["trailing_state"][TRAIL_KEY]["generation"] == 2
    run.metadata["trailing_stops"] = new["trailing_state"]
    changed = {**TRAIL, "activate_at": 2000.0, "trail_by": 50.0}
    verdict = evaluate_option_protection_state(
        run=run, protection={"rules": [changed]}, metric_snapshot={"strategy_mtm": 950.0},
    )
    assert not verdict["triggered"]
    with pytest.raises(ValueError, match="Duplicate protection rule key"):
        normalize_protection_config({"rules": [TRAIL, changed]})


@pytest.fixture
def factory():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def attach(connection, _record):
        connection.executescript("""
            ATTACH DATABASE ':memory:' AS public;
            CREATE TABLE public.option_run_states (
                strategy_run_id TEXT PRIMARY KEY, strategy_name TEXT, product TEXT, status TEXT,
                legs TEXT, protection TEXT, metadata TEXT, orders TEXT, trades TEXT,
                completed_legs TEXT, failed_legs TEXT, pending_legs TEXT, updated_at TIMESTAMP
            );
        """)

    yield sessionmaker(bind=engine)
    engine.dispose()


def test_best_survives_stale_saves_and_a_restart(factory):
    store = DurableOptionRunStore(session_factory=factory)
    created = store.create_run(OptionRunCreateRequest(
        strategy_run_id="opt_run_trail", strategy_name="t", product="NRML",
        legs=[{"leg_id": "a", "transaction_type": "SELL", "tradingsymbol": "NIFTY25000CE", "quantity": 75}],
        metadata={"trailing_stops": {"trailing_stop": {"best": 99999}}},
    ))
    assert "trailing_stops" not in store.get_run(created.strategy_run_id).metadata  # callers cannot seed it

    created.status = "entered"
    store.save_run(created)
    stale = store.get_run(created.strategy_run_id)  # read before the best is written
    high, low = _step({}, 1800.0)[0], _step({}, 1200.0)[0]
    store.update_trailing_stops(created.strategy_run_id, high, generation=1)
    merged = store.update_trailing_stops(created.strategy_run_id, low, generation=1)
    assert merged.metadata["trailing_stops"] == high
    stale.status = "exiting"
    store.save_run(stale)  # lifecycle write from an older read

    reopened = DurableOptionRunStore(session_factory=factory).get_run(created.strategy_run_id)
    assert reopened.status == "exiting"
    assert reopened.metadata["trailing_stops"] == high

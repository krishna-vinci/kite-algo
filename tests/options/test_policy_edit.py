from datetime import datetime, time, timezone

import pytest
from fastapi import HTTPException

from backend.options.execution.models import OptionRunState
from backend.options.protection import policy_edit
from backend.options.strategy.ready_made import ExitsRequest, StrategyExits, _whole_strategy_rules


NOW = datetime(2026, 12, 16, 6, 30, tzinfo=timezone.utc)  # 12:00 IST


def _spread_run(rules):
    return OptionRunState(
        strategy_run_id="opt_run_spread",
        product="NRML",
        status="entered",
        legs=[
            {"leg_id": "buy", "tradingsymbol": "NIFTY26000CE", "exchange": "NFO", "strike": 26000,
             "option_type": "CE", "transaction_type": "BUY", "quantity": 65, "lot_size": 65},
            {"leg_id": "sell", "tradingsymbol": "NIFTY26100CE", "exchange": "NFO", "strike": 26100,
             "option_type": "CE", "transaction_type": "SELL", "quantity": 65, "lot_size": 65},
        ],
        trades=[
            {"leg_id": "buy", "transaction_type": "BUY", "quantity": 65, "price": 80},
            {"leg_id": "sell", "transaction_type": "SELL", "quantity": 65, "price": 30},
        ],
        protection={"protection_policy": {"rules": rules}},
    )


def test_policy_edit_detects_a_debit_spread_and_resets_only_changed_trailing_parameters():
    current = StrategyExits(
        premium_stop_pct=40, premium_target_pct=50,
        trailing_pct={"activate_pct": 30, "giveback_pct": 15}, max_loss_inr=2000,
    )
    run = _spread_run(_whole_strategy_rules(
        ExitsRequest(**current.model_dump()), debit_spread=True,
    ))

    edited = StrategyExits(**{**current.model_dump(), "max_loss_inr": 3000})
    updated = policy_edit._replacement(run, edited, NOW)
    rules = {rule["key"]: rule for rule in updated["rules"]}
    assert rules["premium_target"]["metric"] == "max_profit_captured_pct"
    assert rules["premium_target"]["threshold"] == 50
    assert rules["max_loss_inr"]["threshold"] == -3000
    assert rules["trailing_stop"]["metric"] == "premium_change_pct"

    run.protection = {"protection_policy": updated}
    changed = StrategyExits(**{
        **edited.model_dump(), "trailing_pct": {"activate_pct": 40, "giveback_pct": 15},
    })
    rebuilt = policy_edit._replacement(run, changed, NOW)
    trailing = next(rule for rule in rebuilt["rules"] if rule.get("role") == "trailing_stop")
    assert trailing["key"] != "trailing_stop"


def test_policy_edit_validates_time_exit_against_the_ist_session(monkeypatch):
    monkeypatch.setattr(policy_edit, "verified_session_window", lambda *_: (time(9, 15), time(15, 30)))
    run = OptionRunState(
        strategy_run_id="opt_run_time", product="NRML", status="entered",
        legs=[{"leg_id": "a", "transaction_type": "BUY", "quantity": 65}],
        trades=[{"leg_id": "a", "transaction_type": "BUY", "quantity": 65, "price": 5}],
        protection={"protection_policy": {"rules": []}},
    )

    with pytest.raises(HTTPException) as past:
        policy_edit._replacement(run, StrategyExits(time_exit="11:30"), NOW)
    assert past.value.status_code == 422
    assert past.value.detail["code"] == "READY_MADE_EXIT_INVALID"

    with pytest.raises(HTTPException):
        policy_edit._replacement(run, StrategyExits(time_exit="15:45"), NOW)

    rebuilt = policy_edit._replacement(run, StrategyExits(time_exit="13:00"), NOW)
    assert next(rule for rule in rebuilt["rules"] if rule["key"] == "time_exit")["threshold"] == 780

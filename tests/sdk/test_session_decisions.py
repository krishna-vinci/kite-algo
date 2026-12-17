"""Offline hosted decision examples. All transports are in memory."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kite_algo_worker.decisions import checkpoint, decide, request_decision_execution


@pytest.fixture
def ctx():
    return SimpleNamespace(
        run_id="run", template_id="hosted:setup", execution_mode="paper",
        session=SimpleNamespace(schedule_id="clock", date="2026-12-17"),
        run=SimpleNamespace(session_nonce="test-only", config=SimpleNamespace(account_scope="kite:paper")),
        client=Mock(), request_execution=Mock(),
    )


def test_retry_computes_from_frozen_state_and_never_submits_an_execution_implicitly(ctx):
    ctx.client.begin_decision.return_value = {
        "status": "claimed", "trigger_key": "seconds:1", "evaluation_id": "session:clock:2026-12-17:0",
        "revision": 0, "state": {"n": 0}, "decision_time": "2026-12-17T05:00:00Z",
        "snapshot": {"price": 100}, "watermark": {"slot": 1}, "lease_epoch": 4,
    }
    args = dict(trigger_key="seconds:1", snapshot={"price": 100}, watermark={"slot": 1})
    with pytest.raises(RuntimeError):
        decide(ctx, **args, callback=Mock(side_effect=RuntimeError("crash before commit")))
    ctx.client.commit_decision.assert_not_called()

    def compute(inputs):
        assert inputs["snapshot"]["price"] == 100
        inputs["state"]["n"] += 1
        return {"next_state": inputs["state"], "proposal": None}

    noop = {"status": "noop", "revision": 1}
    ctx.client.commit_decision.return_value = noop
    assert decide(ctx, **args, callback=compute) == noop
    assert ctx.client.begin_decision.return_value["state"] == {"n": 0}
    ctx.client.commit_decision.assert_called_once_with({
        "strategy_run_id": "run", "schema_version": 1, "trigger_key": "seconds:1",
        "evaluation_id": "session:clock:2026-12-17:0", "revision": 0, "lease_epoch": 4,
        "next_state": {"n": 1}, "proposal": None,
    }, session_nonce="test-only")
    ctx.client.begin_decision.return_value = noop
    assert decide(ctx, **args, callback=pytest.fail) == noop
    checkpoint(ctx)
    ctx.client.decision_checkpoint.assert_called_once_with(
        {"strategy_run_id": "run", "schema_version": 1}, session_nonce="test-only",
    )
    with pytest.raises(ValueError):
        request_decision_execution(ctx, noop)
    ctx.request_execution.assert_not_called()


def test_retry_after_lost_request_ack_uses_only_bound_decision_and_plan_identity(ctx):
    delivered = {
        "status": "delivered", "strategy_run_id": "run", "execution_environment": "paper",
        "evaluation_id": "session:clock:2026-12-17:7",
        "proposal_result": {"status": "validated", "proposal_id": "proposal", "plan": {
            "plan_id": "frozen", "proposal_id": "proposal", "strategy_id": "setup", "account_id": "kite:paper",
        }},
    }
    requests = {}

    def send(plan_id, *, idempotency_key):
        key = (plan_id, idempotency_key)
        if key not in requests:
            requests[key] = {"request_id": "original", "status": "awaiting_approval"}
            raise TimeoutError("acknowledgement lost")
        return requests[key]

    ctx.request_execution.side_effect = send
    with pytest.raises(TimeoutError):
        request_decision_execution(ctx, delivered)
    assert request_decision_execution(ctx, dict(delivered, attempt=123))["request_id"] == "original"
    assert len(requests) == 1
    for invalid in (
        {"status": "pending"}, {"strategy_run_id": "another"}, {"execution_environment": "live"},
        {"evaluation_id": "session:other:2026-12-17:7"},
    ):
        with pytest.raises(ValueError):
            request_decision_execution(ctx, dict(delivered, **invalid))
    assert ctx.request_execution.call_count == 2

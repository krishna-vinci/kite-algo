"""Hosted child bootstrap — loading the strategy and building ``ctx``.

No network: ``build_context`` is monkeypatched so only the local import and the
``ctx`` shape are exercised.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs(stub_kite_orders=False)

SDK_ROOT = Path(__file__).resolve().parents[2] / "sdk" / "python"
if str(SDK_ROOT) not in sys.path:
    sys.path.insert(0, str(SDK_ROOT))

from kite_algo_worker import hosted as hosted_bootstrap  # noqa: E402
from kite_algo_worker.hosted import ChildContext, load_strategy_main  # noqa: E402


def test_load_strategy_main_returns_callable(tmp_path):
    source = tmp_path / "strat.py"
    source.write_text("def main(ctx):\n    return 7\n")
    main = load_strategy_main(str(source))
    assert main(None) == 7


def test_load_strategy_main_requires_main(tmp_path):
    source = tmp_path / "strat.py"
    source.write_text("value = 1\n")
    with pytest.raises(RuntimeError):
        load_strategy_main(str(source))


#: A real strategy shape: future annotations plus ``@dataclass``. Before the
#: loader registered the module in ``sys.modules`` this raised
#: ``AttributeError: 'NoneType' object has no attribute '__dict__'`` from
#: ``dataclasses`` -- the supplied Nifty-500 momentum source failed on exactly
#: this line, inside the real runner, before any strategy code ran.
_DATACLASS_STRATEGY = '''\
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Sequence


class RegimeState(StrEnum):
    RISK_ON = "RISK_ON"


@dataclass(frozen=True)
class Candle:
    session: str
    close: float
    final: bool = True


@dataclass(frozen=True)
class Decision:
    previous_state: RegimeState
    state: RegimeState
    candles: Sequence[Candle] = ()


def main(ctx):
    decision = Decision(RegimeState.RISK_ON, RegimeState.RISK_ON, (Candle("2026-09-23", 10.0),))
    ctx.progress(decision.state.value)
    return 0
'''


def test_dataclass_source_with_string_annotations_loads(tmp_path):
    """The loader registers its module, so ``@dataclass`` can resolve annotations."""
    source = tmp_path / "momentum_like.py"
    source.write_text(_DATACLASS_STRATEGY)
    main = load_strategy_main(str(source))

    import dataclasses

    notes: list = []
    assert main(type("Ctx", (), {"progress": lambda self, note=None: notes.append(note)})()) == 0
    assert notes == ["RISK_ON"]

    module = sys.modules["hosted_strategy"]
    fields = [field.name for field in dataclasses.fields(module.Decision)]
    assert fields == ["previous_state", "state", "candles"]


def test_failed_load_does_not_leave_a_module_behind(tmp_path):
    """A source that dies mid-import must not leave a half-built module registered."""
    sys.modules.pop("hosted_strategy", None)
    source = tmp_path / "explodes.py"
    source.write_text(_DATACLASS_STRATEGY + "\nraise RuntimeError('boom')\n")
    with pytest.raises(RuntimeError):
        load_strategy_main(str(source))
    assert "hosted_strategy" not in sys.modules


def test_failed_load_restores_a_previous_module(tmp_path):
    """The failure path puts back whatever occupied the name before."""
    sentinel = object()
    sys.modules["hosted_strategy"] = sentinel
    try:
        source = tmp_path / "explodes.py"
        source.write_text("raise RuntimeError('boom')\n")
        with pytest.raises(RuntimeError):
            load_strategy_main(str(source))
        assert sys.modules["hosted_strategy"] is sentinel
    finally:
        sys.modules.pop("hosted_strategy", None)


def test_child_context_progress_delegates_to_managed_run(tmp_path):
    class FakeRun:
        def __init__(self):
            self.notes = []

        def progress(self, note=None):
            self.notes.append(note)
            return {"recorded": True}

    run = FakeRun()
    ctx = ChildContext(
        params={"lots": 1},
        client=None,
        run=run,
        scratch=tmp_path,
        template_id="hosted:hs_1",
        execution_mode="paper",
        run_id="run_1",
    )
    assert ctx.progress("tick") == {"recorded": True}
    assert run.notes == ["tick"]


def test_run_child_invokes_strategy_main(tmp_path, monkeypatch):
    source = tmp_path / "strat.py"
    source.write_text("def main(ctx):\n    return ctx.params['answer']\n")
    ctx = ChildContext(
        params={"answer": 42},
        client=None,
        run=None,
        scratch=tmp_path,
        template_id="hosted:hs_1",
        execution_mode="paper",
        run_id="run_1",
    )
    monkeypatch.setattr(hosted_bootstrap, "build_context", lambda: ctx)
    assert hosted_bootstrap.run_child(str(source)) == 42


def test_build_context_pins_live_mode_from_the_child_environment(tmp_path, monkeypatch):
    """``KITE_ALGO_MODE=live`` reaches both ``ctx`` and the attach config.

    The SDK has no allowlist that would reject live; the child's attach config
    must carry the same mode the supervisor launched it with, otherwise the
    attach consistency check would refuse a live run.
    """
    captured: dict[str, object] = {}

    def fake_attach_run(self, run_id, *, session_nonce, config):
        captured["run_id"] = run_id
        captured["session_nonce"] = session_nonce
        captured["config"] = config
        return object()

    monkeypatch.setattr("kite_algo_worker.client.KiteAlgoWorkerClient.attach_run", fake_attach_run)
    monkeypatch.setenv("KITE_ALGO_BASE_URL", "http://localhost:8000")
    monkeypatch.setenv("KITE_ALGO_WORKER_TOKEN", "kwa_test")
    monkeypatch.setenv("KITE_ALGO_RUN_ID", "run-1")
    monkeypatch.setenv("KITE_ALGO_SESSION_NONCE", "wsn_1")
    monkeypatch.setenv("KITE_ALGO_TEMPLATE_ID", "hosted:hs_1")
    monkeypatch.setenv("KITE_ALGO_ACCOUNT_SCOPE", "kite:live")
    monkeypatch.setenv("KITE_ALGO_MODE", "live")
    monkeypatch.setenv("KITE_ALGO_PARAMS", '{"lots": 1}')
    monkeypatch.setenv("KITE_ALGO_SCRATCH", str(tmp_path))

    ctx = hosted_bootstrap.build_context()

    assert ctx.execution_mode == "live"
    assert ctx.params == {"lots": 1}
    assert captured["run_id"] == "run-1"
    assert captured["session_nonce"] == "wsn_1"
    assert captured["config"].execution_mode == "live"
    assert captured["config"].account_scope == "kite:live"


_RUN_DETAIL = {
    "strategy_run_id": "run-1",
    "token_id": "worker_child",
    "template_id": "hosted:hs_1",
    "account_scope": "kite:paper",
    "execution_mode": "paper",
    "status": "open",
    "worker_session_nonce": "wsn_server_side",
}


def _set_child_env(monkeypatch, tmp_path):
    monkeypatch.setenv("KITE_ALGO_BASE_URL", "http://localhost:8000")
    monkeypatch.setenv("KITE_ALGO_WORKER_TOKEN", "kwa_test")
    monkeypatch.setenv("KITE_ALGO_RUN_ID", "run-1")
    monkeypatch.setenv("KITE_ALGO_SESSION_NONCE", "wsn_1")
    monkeypatch.setenv("KITE_ALGO_TEMPLATE_ID", "hosted:hs_1")
    monkeypatch.setenv("KITE_ALGO_ACCOUNT_SCOPE", "kite:paper")
    monkeypatch.setenv("KITE_ALGO_MODE", "paper")
    monkeypatch.setenv("KITE_ALGO_PARAMS", "{}")
    monkeypatch.setenv("KITE_ALGO_SCRATCH", str(tmp_path))


def _stub_run_detail(monkeypatch, runtime_state):
    detail = {**_RUN_DETAIL, "runtime_state": runtime_state}
    monkeypatch.setattr(
        "kite_algo_worker.client.KiteAlgoWorkerClient.get_run",
        lambda self, run_id: detail,
    )


def test_build_context_exposes_the_bound_occurrence_for_a_scheduled_child(tmp_path, monkeypatch):
    """A scheduled child reads the platform binding, not an id it invented.

    The lifecycle persists ``runtime_state["hosted"]``; the attach merges that
    into the config, so ``ctx.occurrence`` / ``ctx.run.config.hosted_occurrence``
    carry exactly the evaluation the proposal route will accept.
    """
    occurrence = {
        "job_id": "job-1",
        "strategy_id": "stg-1",
        "attempt": 1,
        "version_id": "ver-1",
        "occurrence_key": "sch-1:2026-10-10",
        "evaluation_id": "sched:sch-1:2026-10-10",
        "evaluation_kind": "scheduled_occurrence",
        "due_at": "2026-10-10T03:45:00+05:30",
    }
    _set_child_env(monkeypatch, tmp_path)
    _stub_run_detail(monkeypatch, {"hosted": occurrence})

    ctx = hosted_bootstrap.build_context()

    expected = {
        "job_id": "job-1",
        "occurrence_key": "sch-1:2026-10-10",
        "evaluation_id": "sched:sch-1:2026-10-10",
        "evaluation_kind": "scheduled_occurrence",
        "due_at": "2026-10-10T03:45:00+05:30",
    }
    assert ctx.run.config.hosted_occurrence == expected
    assert ctx.occurrence == expected


def test_build_context_occurrence_is_none_for_a_run_now_child(tmp_path, monkeypatch):
    """A run-now child's hosted block carries no occurrence, so both reads are None."""
    _set_child_env(monkeypatch, tmp_path)
    _stub_run_detail(
        monkeypatch,
        {
            "hosted": {
                "job_id": "job-2",
                "strategy_id": "stg-1",
                "attempt": 1,
                "occurrence_key": None,
                "evaluation_id": None,
                "evaluation_kind": None,
                "due_at": None,
            }
        },
    )

    ctx = hosted_bootstrap.build_context()

    assert ctx.run.config.hosted_occurrence is None
    assert ctx.occurrence is None


def test_build_context_exposes_a_session_and_mints_valid_ids(tmp_path, monkeypatch):
    """Session children get the clock and an id helper for this exact job/day."""
    from datetime import datetime

    occurrence = {
        "job_id": "job-3",
        "strategy_id": "stg-1",
        "attempt": 1,
        "version_id": "ver-1",
        "occurrence_key": "sch-1:2026-10-09",
        "schedule_id": "sch-1",
        "evaluation_id": "session:sch-1:2026-10-09:0",
        "evaluation_kind": "session_occurrence",
        "session_date": "2026-10-09",
        "opens_at": "2026-10-09T03:45:00+00:00",
        "closes_at": "2026-10-09T10:00:00+00:00",
        "stop_at": "2026-10-09T09:55:00+00:00",
    }
    _set_child_env(monkeypatch, tmp_path)
    _stub_run_detail(monkeypatch, {"hosted": occurrence})

    ctx = hosted_bootstrap.build_context()

    assert ctx.session is not None
    assert ctx.session.date == "2026-10-09"
    assert ctx.occurrence["stop_at"] == occurrence["stop_at"]
    assert ctx.session.next_evaluation_id() == "session:sch-1:2026-10-09:0"
    assert ctx.session.next_evaluation_id() == "session:sch-1:2026-10-09:1"
    assert ctx.session.market_open(now=datetime.fromisoformat("2026-10-09T05:00:00+00:00"))
    assert not ctx.session.market_open(now=datetime.fromisoformat("2026-10-09T10:01:00+00:00"))


def test_session_context_is_none_for_a_scheduled_occurrence(tmp_path, monkeypatch):
    """Only session jobs receive the session helper."""
    occurrence = {
        "job_id": "job-4",
        "occurrence_key": "sch-1:2026-10-09",
        "evaluation_id": "sched:sch-1:2026-10-09",
        "evaluation_kind": "scheduled_occurrence",
    }
    _set_child_env(monkeypatch, tmp_path)
    _stub_run_detail(monkeypatch, {"hosted": occurrence})

    ctx = hosted_bootstrap.build_context()

    assert ctx.occurrence is not None
    assert ctx.session is None


def test_child_context_exposes_the_hosted_surface(tmp_path):
    calls = []

    class FakeRun:
        def submit_proposal(self, payload):
            calls.append(("propose", dict(payload)))
            return {"plan": {"plan_id": "p1"}}

        def submit_and_request_execution(self, payload, *, idempotency_key):
            calls.append(("propose_and_execute", dict(payload), idempotency_key))
            return {"proposal": {}, "execution_request": {}}

        def execution_requests(self, *, limit=50):
            calls.append(("execution_requests", limit))
            return {"items": []}

        def log_decision_event(self, **payload):
            calls.append(("log_decision", payload))
            return {"ok": True}

    class FakeOptions:
        def get_chain(self, underlying, *, expiry=None):
            calls.append(("option_chain", underlying, expiry))
            return {"rows": []}

    class FakeClient:
        options = FakeOptions()

        def get_quotes(self, instruments, mode="quote"):
            calls.append(("quotes", list(instruments), mode))
            return {}

        def get_candles(self, instrument, interval="5minute", lookback=50):
            calls.append(("candles", instrument, interval, lookback))
            return {}

    ctx = ChildContext(
        params={}, client=FakeClient(), run=FakeRun(), scratch=tmp_path,
        template_id="hosted:hs_1", execution_mode="paper", run_id="run-1",
    )
    ctx.propose({"target_kind": "single_instrument"})
    ctx.propose_and_execute({"target_kind": "single_instrument"}, idempotency_key="k1")
    ctx.execution_requests(limit=5)
    ctx.quotes(["NSE:RELIANCE"])
    ctx.candles("NSE:RELIANCE", interval="15minute", lookback=20)
    ctx.option_chain("NIFTY", expiry="2026-10-06")
    ctx.log_decision(summary="entered")
    assert [call[0] for call in calls] == [
        "propose", "propose_and_execute", "execution_requests",
        "quotes", "candles", "option_chain", "log_decision",
    ]
    assert calls[1][2] == "k1"
    assert calls[4] == ("candles", "NSE:RELIANCE", "15minute", 20)
    assert calls[5] == ("option_chain", "NIFTY", "2026-10-06")


def test_raw_mutations_are_labelled_external_only():
    from kite_algo_worker.client import KiteAlgoWorkerClient
    from kite_algo_worker.managed_run import ManagedRun

    label = "External worker runs only"
    for name in ("place_order", "place_basket", "cancel_order", "modify_order", "create_bracket",
                 "cancel_bracket", "place_gtt", "modify_gtt", "delete_gtt", "patch_risk",
                 "update_backend_protection", "exit_run"):
        assert label in (getattr(KiteAlgoWorkerClient, name).__doc__ or ""), name
    for name in ("place_order", "place_basket", "patch_risk", "update_backend_protection", "exit_run"):
        assert label in (getattr(ManagedRun, name).__doc__ or ""), name

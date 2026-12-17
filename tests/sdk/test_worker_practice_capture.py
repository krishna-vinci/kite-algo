import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from kite_algo_worker import hosted
from kite_algo_worker.practice import CoverageError, read_recording, run_practice, run_replay
from kite_algo_worker.practice_capture import TAPE_NAME, run_recorded_practice


SOURCE = '''
def main(ctx):
    assert ctx.owned_work()["coverage"] == "known"
    instrument = ctx.client.resolve_ticker("NSE:TEST")
    quote = ctx.quotes(["NSE:TEST"])["quotes"][0]
    ctx.propose_and_execute({
        "evaluation_id": ctx.occurrence["evaluation_id"], "evaluation_kind": "scheduled_occurrence",
        "target_kind": "single_instrument", "payload": {
            "instrument_token": instrument["instrument_token"], "exchange": "NSE", "tradingsymbol": "TEST",
            "product": "CNC", "target_quantity": ctx.params["quantity"], "reference_price": quote["last_price"],
        },
    }, idempotency_key="test-evaluation")
    ctx.quotes(["NSE:TEST"])
    return 0
'''


@pytest.fixture
def setup(tmp_path):
    source = tmp_path / "strategy.py"
    source.write_text(SOURCE)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    clock = SimpleNamespace(now=datetime(2026, 12, 17, 4, tzinfo=timezone.utc))
    start = clock.now.isoformat()

    class Market:
        calls = 0

        def resolve_ticker(self, _symbol):
            return {"symbol": "NSE:TEST", "instrument_token": 1, "lot_size": 1, "session_nonce": "fake-nonce"}

        def get_quotes(self, _instruments, mode):
            self.calls += 1
            if self.calls > 1:
                clock.now += timedelta(seconds=1)
            price = 100 + self.calls
            return {"missing": [], "quotes": [{**self.resolve_ticker("NSE:TEST"), "last_price": price,
                    "received_at": clock.now.isoformat(), "is_stale": False, "secret": "fake-quote-secret",
                    "depth": {"buy": [{"price": price - 1, "quantity": 2}],
                              "sell": [{"price": price + 1, "quantity": 2}]}}]}

    class Run:
        proposals = []

        def owned_work(self):
            return {"coverage": "known", "pending": False, "positions": []}

        def submit_and_request_execution(self, proposal, *, idempotency_key):
            self.proposals.append((proposal, idempotency_key))
            return {"execution_request": {"status": "accepted", "request_id": "private-fixture-id"}}

    run = Run()
    run.config = SimpleNamespace(account_scope="kite:paper-fixture", template_id="fixture-template", execution_mode="paper",
                                 hosted_occurrence={"evaluation_id": "test-evaluation", "evaluation_kind": "scheduled_occurrence"})
    run.run = {"strategy_run_id": "private-fixture-run", "template_id": "fixture-template",
               "account_scope": "kite:paper-fixture", "execution_mode": "paper", "worker_token": "fake-worker-token"}
    params = {"quantity": 2, "password": "fake-strategy-password", "practice_recording": {
        "enabled": True, "public_params": ["quantity"], "starting_cash": "1000", "fee_bps": "2", "slippage_bps": "1",
        "contracts": [{"contract_id": "test-equity", "exchange": "NSE", "tradingsymbol": "TEST", "instrument_token": 1,
                       "product": "CNC", "lot_size": 1, "catalog_at": start, "valid_from": start,
                       "valid_through": (clock.now + timedelta(hours=6)).isoformat()}],
    }}
    ctx = hosted.ChildContext(params=params, client=Market(), run=run, scratch=scratch, template_id="fixture-template",
                              execution_mode="paper", run_id="private-fixture-run")
    return source, ctx, lambda: clock.now


def test_hosted_paper_observations_are_sanitized_and_replay_same_source(setup, monkeypatch):
    source, ctx, clock = setup
    monkeypatch.setattr(hosted, "build_context", lambda: ctx)

    # Inject the clock while exercising the same hosted entry point and loading.
    monkeypatch.setattr("kite_algo_worker.practice_capture.run_recorded_practice", lambda main, context, path:
                        run_recorded_practice(main, context, path, clock=clock))
    assert hosted.run_child(str(source)) == 0
    tape = ctx.scratch / TAPE_NAME
    data = tape.read_text()
    for raw in ("fake-worker-token", "fake-strategy-password", "fake-nonce", "fake-quote-secret",
                "kite:paper-fixture", "private-fixture-run", "private-fixture-id"):
        assert raw not in data
    assert tape.stat().st_mode & 0o777 == 0o600
    header, frames = read_recording(tape)
    assert header["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert header["environment"] == "paper"
    assert header["params"] == {"quantity": 2}
    assert [frame["type"] for frame in frames] == ["quote", "evaluate", "paper_outcome", "quote"]
    with pytest.raises(FileExistsError):
        tape.open("xb")

    replay = run_replay(source, tape)
    assert replay == run_practice(source, header, frames)
    assert replay["coverage"] == "complete"
    assert replay["evaluations"][0]["proposal"]["payload"] == ctx.run.proposals[0][0]["payload"]
    assert replay["paper_observations"][0]["state"] == "accepted"
    assert replay["journal"][0]["quantity"] == 2


@pytest.mark.parametrize("reason", ["live", "mismatch", "overflow"])
def test_capture_skips_live_and_reports_size_limits_without_stopping_paper_logic(setup, caplog, reason):
    source, ctx, clock = setup
    if reason == "live":
        ctx.execution_mode = "live"
    elif reason == "mismatch":
        ctx.run.run["execution_mode"] = "live"
    else:
        ctx.params["practice_recording"]["max_bytes"] = 1600
    main = hosted.load_strategy_main(str(source))
    assert run_recorded_practice(main, ctx, source, clock=clock) == 0
    assert len(ctx.run.proposals) == 1
    tape = ctx.scratch / TAPE_NAME
    if reason != "overflow":
        assert not tape.exists()
    else:
        assert tape.stat().st_size <= 1600
        assert json.loads(tape.read_text().splitlines()[-1])["data"]["coverage"] == "overflow"
        assert "size_limit" in caplog.text
        with pytest.raises(CoverageError, match="incomplete"):
            read_recording(tape)

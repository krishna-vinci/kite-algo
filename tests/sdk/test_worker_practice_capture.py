import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from kite_algo_worker import hosted
from kite_algo_worker import cadence as cadence_module
from kite_algo_worker.practice import CoverageError, _proposal_digest, compare_replay, read_recording, run_practice, run_replay
from kite_algo_worker.practice_capture import TAPE_NAME, run_recorded_practice


def test_paper_capture_reports_received_noops_without_private_state(capsys):
    from examples.hosted_platform.autonomy import paper_session_capture

    receipts = [{"status": "skipped"}] + [{"status": "noop"}] * 1000
    ctx = SimpleNamespace(
        execution_mode="paper",
        params={"exchange": "NSE", "symbol": "NSE:NIFTY 50"},
        cadence=lambda trigger: SimpleNamespace(stream=lambda callback, mode: iter(receipts)),
    )
    paper_session_capture.main(ctx)
    assert capsys.readouterr().out == "Observed ticks: 1000\n"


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

        def progress(self, note):
            return {"recorded": True}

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
    candidate = source.with_name("changed.py")
    candidate.write_text(SOURCE.replace('ctx.params["quantity"]', '3'))
    trial = compare_replay(source, tape, candidate=candidate)["candidate"]
    assert trial["coverage"] == "incomplete" and not trial["journal"]
    assert "paper_observations" not in trial and not trial["pending"]
    missing = run_practice(source, header, frames[:2] + frames[3:])
    assert missing["coverage"] == "incomplete" and not missing["journal"]
    assert missing["blockers"] == ["missing recorded paper response"]
    for status in ("rejected", "dispatch_unresolved"):
        frames[2]["state"] = status
        result = run_practice(source, header, frames)
        assert not result["journal"] and not result["positions"]
        assert result["coverage"] == ("complete" if status == "rejected" else "incomplete")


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


SESSION_SOURCE = '''
from kite_algo_worker.cadence import Trigger
from kite_algo_worker.decisions import request_decision_execution

def main(ctx):
    cadence = ctx.cadence(Trigger(1, "received_tick", "NSE", instruments=(1,)))

    def decide(inputs):
        count = inputs["state"].get("count", 0)
        quote = inputs["snapshot"]["input"]
        assert quote["sequence"] == quote["cursors"]["1"][1]
        proposal = None
        if count == 0:
            proposal = {"target_kind": "single_instrument", "payload": {
                "instrument_token": 1, "exchange": "NSE", "tradingsymbol": "TEST",
                "product": "CNC", "target_quantity": ctx.params["quantity"], "reference_price": quote["last_price"],
            }}
        return {"next_state": {"count": count + 1, "last_price": quote["last_price"]}, "proposal": proposal}

    for result in cadence.stream(decide):
        if result["status"] == "delivered":
            assert request_decision_execution(ctx, result)["status"] == "queued"
'''


@pytest.mark.parametrize("gap", [False, True])
def test_ordered_session_replays_real_cadence_callbacks_and_fingerprints(setup, monkeypatch, gap):
    source, ctx, clock = setup
    source.write_text(SESSION_SOURCE)
    start = clock()
    close = start + timedelta(seconds=3)
    run = ctx.run
    run.config.hosted_occurrence = {
        "evaluation_kind": "session_occurrence", "schedule_id": "private-schedule", "session_date": "2026-12-17",
        "evaluation_id": "session:private-schedule:2026-12-17:0", "opens_at": start.isoformat(),
        "due_at": start.isoformat(), "closes_at": close.isoformat(), "stop_at": close.isoformat(),
    }
    run.session_nonce = "private-session-nonce"
    ctx.template_id = "hosted:fixture-strategy"
    run.config.template_id = ctx.template_id
    run.run["template_id"] = ctx.template_id
    state = {}
    revision = 0
    requests = []
    current = start

    class Time(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(current.timestamp(), tz)

    monkeypatch.setattr(cadence_module, "datetime", Time)

    def stream(*_, **__):
        nonlocal current
        for seq in (1, 2, 3, 4):
            current = start + timedelta(seconds=seq - 1)
            if gap and seq == 2:
                yield {"reason": "FEED_GAP"}
                return
            yield {"ticks": [{
                "instrument_token": 1, "symbol": "NSE:TEST", "received_at": current.isoformat(),
                "shard_id": 1, "feed_epoch": "123", "sequence": seq, "cursors": {"1": ["123", seq]},
                "last_price": 100 + seq, "secret": "private-ordered-field",
                "depth": {"buy": [{"price": 99 + seq, "quantity": 2}],
                          "sell": [{"price": 101 + seq, "quantity": 2}]},
            }]}

    def begin(payload, **_):
        return {**payload, "status": "claimed", "revision": revision, "lease_epoch": 4, "state": dict(state),
                "evaluation_id": f"session:private-schedule:2026-12-17:{revision}", "decision_time": current.isoformat()}

    def commit(payload, **_):
        nonlocal state, revision
        state = payload["next_state"]
        revision += 1
        result = {"status": "noop", "evaluation_id": payload["evaluation_id"],
                  "strategy_run_id": ctx.run_id, "execution_environment": "paper"}
        if payload["proposal"]:
            result.update(status="delivered", proposal_result={"status": "validated", "proposal_id": "private-proposal",
                "plan": {"plan_id": "private-plan", "proposal_id": "private-proposal",
                         "account_id": run.config.account_scope, "strategy_id": "fixture-strategy"}})
        return result

    def request(plan_id, **_):
        nonlocal current
        current += timedelta(milliseconds=500)
        requests.append(plan_id)
        return {"status": "queued", "request_id": "private-request"}

    run.request_execution = request
    ctx.client.stream_ticks = stream
    ctx.client.preview_cadence = lambda *_: {
        "status": "ready", "first_at": start.isoformat(), "cutoff": close.isoformat(), "session_date": "2026-12-17",
    }
    ctx.client.decision_checkpoint = lambda *_, **__: {}
    ctx.client.begin_decision = begin
    ctx.client.commit_decision = commit
    main = hosted.load_strategy_main(str(source))
    if gap:
        with pytest.raises(RuntimeError, match="ordered feed stopped"):
            run_recorded_practice(main, ctx, source, clock=lambda: current)
        with pytest.raises(CoverageError, match="incomplete"):
            run_replay(source, ctx.scratch / TAPE_NAME)
        return

    run_recorded_practice(main, ctx, source, clock=lambda: current)
    assert requests == ["private-plan"]
    tape = ctx.scratch / TAPE_NAME
    assert "private-" not in tape.read_text()
    header, frames = read_recording(tape)
    assert [frame["type"] for frame in frames] == [
        "session_start", "quote", "session_decision", "session_execution", "quote",
        "session_decision", "quote", "session_decision",
    ]
    report = run_replay(source, tape)
    assert report == run_replay(source, tape)
    assert report["coverage"] == "complete"
    assert len(report["evaluations"]) == 3
    assert report["paper_observations"][0]["state"] == "queued"
    assert report["journal"][0]["quantity"] == 2
    candidate = source.with_name("changed.py")
    candidate.write_text(SESSION_SOURCE.replace("count + 1", "count + 2"))
    trial = compare_replay(source, tape, candidate=candidate)["candidate"]
    assert trial["coverage"] == "incomplete" and not trial["journal"]
    assert trial["evaluations"][0]["outcome"] == "state_changed"
    assert "paper_observations" not in trial
    for fault in ("network", "reject"):
        comparison = compare_replay(source, tape, fault=fault)
        assert comparison["candidate"]["journal"] == []
        assert comparison["first_divergence"]["at"] == (start + timedelta(milliseconds=500)).isoformat()
        assert comparison["candidate"]["evaluations"][0]["at"] == start.isoformat()
    interrupted = compare_replay(source, tape, fault="worker", at=2)
    assert interrupted["first_divergence"]["evaluation_id"].endswith(":1")
    assert len(interrupted["candidate"]["journal"]) == 1
    frames[2]["state_after_sha256"] = "0" * 64
    assert run_practice(source, header, frames)["coverage"] == "incomplete"


def test_supervisor_refused_tape_can_run_without_capture(setup, monkeypatch, caplog):
    source, ctx, clock = setup
    monkeypatch.setenv("KITE_ALGO_PRACTICE_TAPE_LIMIT", "0")
    main = hosted.load_strategy_main(str(source))
    assert run_recorded_practice(main, ctx, source, clock=clock) == 0
    assert len(ctx.run.proposals) == 1
    assert not (ctx.scratch / TAPE_NAME).exists()
    assert "host recording quota" in caplog.text


@pytest.mark.parametrize("catch_up", [False, True])
def test_session_clock_replays_all_committed_slots_without_waiting(setup, monkeypatch, catch_up):
    source, ctx, _ = setup
    trigger = 'Trigger(1, "weekly", "NSE", catch_up_seconds=30)' if catch_up else 'Trigger(1, "session", "NSE", every=1)'
    expected = [(0, True)] if catch_up else [(0, False), (1, False), (2, False)]
    source.write_text(f'''
from kite_algo_worker.cadence import Trigger

def main(ctx):
    cadence = ctx.cadence({trigger})
    def decide(inputs):
        return {{"proposal": None, "next_state": {{"last_slot": inputs["watermark"]["slot"],
                                                     "caught_up": inputs["watermark"].get("catch_up", False)}}}}
    slots = [(result["next_state"]["last_slot"], result.get("catch_up", False))
             for result in cadence.run_clock(decide, intended_day="2026-12-17" if {catch_up!r} else None)]
    assert slots == {expected!r}
''')
    start = datetime(2026, 12, 17, 4, tzinfo=timezone.utc)
    close = start + timedelta(seconds=45 if catch_up else 3)
    now = start + timedelta(seconds=15 if catch_up else 0)
    ctx.run.config.hosted_occurrence = {
        "evaluation_kind": "session_occurrence", "schedule_id": "fixture-clock", "session_date": "2026-12-17",
        "opens_at": start.isoformat(), "closes_at": close.isoformat(),
        "due_at": start.isoformat(), "stop_at": close.isoformat(),
    }
    ctx.run.session_nonce = "private-scope"
    ctx.run.progress = lambda _: {"recorded": True}
    ctx.client.preview_cadence = lambda *_: {
        "status": "ready", "first_at": start.isoformat(), "cutoff": close.isoformat(), "session_date": "2026-12-17",
        **({"intended_date": "2026-12-17", "period_key": "weekly:2026-W51",
            "catch_up_until": (start + timedelta(seconds=30)).isoformat()} if catch_up else {}),
    }
    ctx.client.decision_checkpoint = lambda *_, **__: {}
    revision, state = 0, {}

    def begin(payload, **_):
        return {**payload, "status": "claimed", "lease_epoch": 1, "revision": revision, "state": state,
                "decision_time": now.isoformat(), "evaluation_id": f"session:fixture-clock:2026-12-17:{revision}"}

    def commit(payload, **_):
        nonlocal revision, state
        revision += 1
        state = payload["next_state"]
        return {"status": "noop", "next_state": state}

    def advance(seconds):
        nonlocal now
        now += timedelta(seconds=seconds)

    ctx.client.begin_decision = begin
    ctx.client.commit_decision = commit
    drive = cadence_module.Cadence.run_clock
    monkeypatch.setattr(cadence_module.Cadence, "run_clock", lambda self, callback, **kwargs:
                        drive(self, callback, clock=lambda: now, sleep=advance, **kwargs))
    run_recorded_practice(hosted.load_strategy_main(str(source)), ctx, source, clock=lambda: now)
    tape = ctx.scratch / TAPE_NAME
    report = run_replay(source, tape)
    assert report["coverage"] == "complete"
    assert len(report["evaluations"]) == len(expected)
    candidate = source.with_name("same.py")
    candidate.write_text(source.read_text() + "\n# equivalent strategy")
    assert compare_replay(source, tape, candidate=candidate)["first_divergence"] is None
    header, frames = read_recording(tape)
    if catch_up:
        assert frames[1]["watermark"]["catch_up"] is True
    else:
        frames[0]["trigger"].pop("catch_up_seconds")
        assert run_practice(source, header, frames)["coverage"] == "complete"


@pytest.mark.parametrize("terms", [
    {"order_type": "LIMIT", "limit_price": 99},
    {"investment_period": "2026-12"},
    {"protection_policy": {"naked": False}},
])
def test_full_paper_fingerprint_detects_economic_terms_legacy_tapes_omitted(terms):
    source = {"target_kind": "single_instrument",
              "payload": {"instrument_token": 1, "product": "CNC", "target_quantity": 2}}
    changed = {**source, "payload": {**source["payload"], **terms}}
    assert _proposal_digest(source) == _proposal_digest(changed)
    assert _proposal_digest(source, full=True) != _proposal_digest(changed, full=True)

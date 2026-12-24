import pytest

from examples.hosted_platform.autonomy.demo import RECIPES, SOURCE, at, fixture
from kite_algo_worker.managed_run import ManagedRun
from kite_algo_worker.practice import CoverageError, Recorder, _Simulation, compare_replay, read_recording, run_practice, run_replay
from kite_algo_worker.run_config import RunConfig


@pytest.mark.parametrize("recipe", RECIPES)
def test_recipe_replays_identical_source_decisions_and_fills(recipe, tmp_path):
    header, frames = fixture(recipe)
    practice = run_practice(SOURCE, header, frames)
    tape = tmp_path / "fixture.ndjson"
    with Recorder(tape, header, max_bytes=64 * 1024) as recorder:
        for frame in frames:
            assert recorder.record(frame)
        assert recorder.record_result(practice)

    assert run_replay(SOURCE, tape) == practice
    assert practice["coverage"] == "complete"
    assert practice["positions"] == []
    assert practice["pending"] == []
    if recipe == "spread":
        assert [(row["contract_id"], row["side"], row["quantity"]) for row in practice["journal"]] == [
            ("HEDGE", "BUY", 2), ("SHORT", "SELL", 2), ("SHORT", "BUY", 1), ("HEDGE", "SELL", 1),
            ("SHORT", "BUY", 1), ("HEDGE", "SELL", 1),
        ]
    elif recipe == "monthly_etf":
        assert practice["evaluations"][0]["reason"] == "seeded_outcome"
    elif recipe == "opening_range":
        first = practice["journal"][0]
        assert first["event"] == "partial_fill"
        assert first["available_at"] > practice["evaluations"][0]["at"]
        assert first["quantity"] == 1
        assert first["price"] == "104.010400"
        assert first["fee"] == "0.020802"
        assert first["slippage"] == "1.010400"
        assert practice["journal"][1]["event"] == "strategy_reloaded"


def test_recipe_uses_hosted_binding_and_decision_log_fields(monkeypatch):
    run = ManagedRun(
        client=None,
        config=RunConfig(template_id="demo", account_scope="offline:practice"),
        run={"strategy_run_id": "offline-practice", "strategy_attribution": {
            "strategy_id": "offline-practice", "account_id": "offline:practice",
        }},
    )
    monkeypatch.setattr(_Simulation, "attribution", lambda self: run.attribution())
    header, frames = fixture("opening_range")

    report = run_practice(SOURCE, header, frames)

    assert report["coverage"] == "complete"
    entry = next(row for row in report["evaluations"] if row["evaluation_id"] == "entry")
    assert entry["proposal"]["account_scope"] == "offline:practice"
    pending = next(row for row in report["evaluations"] if row["evaluation_id"] == "pending")
    assert pending["notes"] == [{
        "decision_type": "note", "action": "skip", "summary": "still waiting for the owned request to settle",
        "metadata": {"evaluation_id": "pending"},
    }]


def test_recording_overflow_and_checksum_mismatch_are_fail_closed(tmp_path):
    header, frames = fixture("opening_range")
    tape = tmp_path / "bounded.ndjson"
    with Recorder(tape, header, max_bytes=1800) as recorder:
        assert not recorder.record(dict(frames[0], stuffing="x" * 1800))
        assert recorder.coverage == "overflow"
    assert tape.stat().st_size <= 1800
    with pytest.raises(CoverageError, match="incomplete"):
        read_recording(tape)
    clean = tmp_path / "clean.ndjson"
    with Recorder(clean, header, max_bytes=32 * 1024) as recorder:
        for frame in frames:
            assert recorder.record(frame)
    clean.write_bytes(clean.read_bytes().replace(b"synthetic_demo", b"altered_source"))
    with pytest.raises(CoverageError, match="checksum mismatch"):
        read_recording(clean)


def test_replay_rejects_changed_source_and_future_or_unfinished_observations(tmp_path):
    header, frames = fixture("opening_range")
    changed = tmp_path / "strategy.py"
    changed.write_bytes(SOURCE.read_bytes() + b"\n# source changed\n")
    with pytest.raises(CoverageError, match="source does not match"):
        run_practice(changed, header, frames)

    bad = [dict(frames[0], observed_at=at("09:21:00")), *frames[1:]]
    report = run_practice(SOURCE, header, bad)
    assert report["coverage"] == "incomplete"
    assert "future or out-of-contract observation" in report["blockers"]
    unfinished = [dict(frames[0], observed_at=at("09:19:00")), *frames[1:]]
    report = run_practice(SOURCE, header, unfinished)
    assert "unfinished or invalid bar" in report["blockers"]


def test_missing_leg_and_reused_live_token_cannot_substitute_another_premium():
    header, frames = fixture("spread")
    header["params"]["short"] = "NFO:UNRECORDED"
    report = run_practice(SOURCE, header, frames)
    assert report["coverage"] == "incomplete"
    assert report["journal"] == []
    assert "missing or ambiguous dated contract" in report["blockers"][0]

    header, frames = fixture("spread")
    header["contracts"][1]["instrument_token"] = header["contracts"][0]["instrument_token"]
    report = run_practice(SOURCE, header, frames)
    assert report["coverage"] == "incomplete"
    assert "missing or ambiguous dated contract" in report["blockers"][0]


def test_delayed_short_quote_cannot_fill_before_hedge_confirmation():
    header, frames = fixture("spread")
    # The short quote arrives later but was observed no later than the hedge's fill.
    frames[4]["observed_at"] = at("09:30:01")
    report = run_practice(SOURCE, header, frames[:5])
    assert report["pending"] == [{"contract_id": "SHORT", "quantity": 2, "side": "SELL"}]
    assert [(row["contract_id"], row["side"]) for row in report["journal"]] == [("HEDGE", "BUY")]


def test_bars_and_resting_quotes_do_not_invent_a_fill():
    header, frames = fixture("opening_range")
    header["outcomes"] = {"entry": {"limit_prices": {"DEMOETF": "100"}}}
    report = run_practice(SOURCE, header, frames)
    assert report["coverage"] == "incomplete"
    assert report["pending"] == [{"contract_id": "DEMOETF", "quantity": 2, "side": "BUY"}]
    assert not any(row["event"] in {"fill", "partial_fill"} for row in report["journal"])


def test_delivery_restriction_blocks_sale_of_current_book():
    header, frames = fixture("opening_range")
    header["contracts"][0]["sell_authorized"] = False
    report = run_practice(SOURCE, header, frames)
    assert report["evaluations"][-1]["reason"] == "recorded_delivery_restriction"
    assert report["positions"][0]["net_quantity"] == 2
    assert all(row.get("side") != "SELL" for row in report["journal"])


def test_signal_only_retains_proposal_without_fills_or_cash():
    header, frames = fixture("opening_range")
    header["signal_only"] = True
    report = run_practice(SOURCE, header, frames[:4])
    assert report["mode"] == "signal_only"
    assert report["evaluations"][0]["proposal"]["target_kind"] == "single_instrument"
    assert report["journal"] == []
    assert "cash" not in report


@pytest.fixture
def tape(tmp_path):
    header, frames = fixture("opening_range")
    path = tmp_path / "opening.ndjson"
    with Recorder(path, header, max_bytes=65536) as recorder:
        for frame in frames:
            recorder.record(frame)
        recorder.record_result(run_practice(SOURCE, header, frames))
    return path


def test_compare_changed_targets_on_synthetic_depth_without_changing_recording(tape, tmp_path):
    candidate = tmp_path / "v2.py"
    candidate.write_text(SOURCE.read_text().replace('ctx.params["quantity"] if quote', '3 if quote'))
    unchanged = tape.read_bytes()
    comparison = compare_replay(SOURCE, tape, candidate=candidate)
    assert comparison["coverage"] == "complete"
    assert comparison["first_divergence"]["evaluation_id"] == "entry"
    assert comparison["candidate"]["journal"][-1]["quantity"] == 3
    assert comparison["baseline"] == run_replay(SOURCE, tape)
    assert tape.read_bytes() == unchanged
    with pytest.raises(CoverageError, match="source does not match"):
        compare_replay(candidate, tape, candidate=SOURCE)
    tape.write_bytes(unchanged.replace(b"synthetic_demo", b"edited"))
    with pytest.raises(CoverageError, match="checksum"):
        compare_replay(SOURCE, tape, candidate=candidate)


@pytest.mark.parametrize("fault,result", [("network", "acceptance_unknown"), ("reject", "rejected")])
def test_simulated_request_fault_stops_before_any_fill(tape, tmp_path, fault, result):
    candidate = tmp_path / "handler.py"
    candidate.write_text(SOURCE.read_text() + """
original = main
def main(ctx):
    try:
        original(ctx)
    except Exception:
        return 0
""")
    comparison = compare_replay(SOURCE, tape, candidate=candidate, fault=fault)
    assert comparison == compare_replay(SOURCE, tape, candidate=candidate, fault=fault)
    trial = comparison["candidate"]
    assert trial["interruption"]["outcome"] == result
    assert trial["coverage"] == "incomplete" and len(trial["evaluations"]) == 1
    assert trial["journal"] == trial["positions"] == []
    with pytest.raises(CoverageError, match="not reached"):
        compare_replay(SOURCE, tape, fault=fault, at=2)


def test_worker_interruption_keeps_only_observed_partial_depth_and_costs(tape):
    comparison = compare_replay(SOURCE, tape, fault="worker", at=2, slippage_bps=5)
    assert comparison["first_divergence"]["section"] == "journal"
    trial = comparison["candidate"]
    assert trial["interruption"]["evaluation_id"] == "pending"
    assert trial["pending"] == [{"contract_id": "DEMOETF", "quantity": 1, "side": "BUY"}]
    fill, = trial["journal"]
    assert (fill["event"], fill["quantity"], fill["slippage"]) == ("partial_fill", 1, "1.052000")


def test_fill_difference_precedes_a_later_request_failure():
    from kite_algo_worker.practice import _first_divergence

    decision = dict(evaluation_id="next", at=at("09:20:00"), proposal={"target": 3}, notes=[])
    fill = dict(evaluation_id="prior", available_at=at("09:20:01"), event="partial_fill", quantity=1)
    baseline = dict(evaluations=[dict(decision, outcome="scheduled")], journal=[dict(fill, price="100")])
    trial = dict(evaluations=[dict(decision, outcome="acceptance_unknown")], journal=[dict(fill, price="101")],
                 interruption=dict(evaluation_id="next", fault="network", at=at("09:20:03")))
    first = _first_divergence(baseline, trial)
    assert (first["section"], first["at"]) == ("journal", at("09:20:01"))

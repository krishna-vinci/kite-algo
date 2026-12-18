import pytest

from examples.hosted_platform.autonomy.demo import RECIPES, SOURCE, at, fixture
from kite_algo_worker.managed_run import ManagedRun
from kite_algo_worker.practice import CoverageError, Recorder, _Simulation, read_recording, run_practice, run_replay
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

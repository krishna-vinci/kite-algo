import hashlib
import json

import pytest

from scripts import autonomy_qualification as qualification


SESSIONS = ["2025-01-30", "2025-01-31", "2025-02-03", "2025-02-04", "2025-02-05"]


def _raw(root, name, value):
    data = json.dumps(value).encode()
    (root / name).write_bytes(data)
    return {"path": name, "sha256": hashlib.sha256(data).hexdigest()}


def _metrics(seconds, samples, rate):
    count = 5 * samples + 10 * seconds + 5
    baseline = dict(p50=0.1, p95=0.2, p99=0.3, max=0.5)
    latency = dict(p50=70, p95=250, p99=1000, max=1100)
    return dict(scheduled_seconds=seconds, seconds=seconds + 0.1, drain_ms=100, platform="fixture",
                baseline_probes=3000, loaded_probes=100 * seconds + 10,
                logical_cpus=2, peak_rss_kib=200000, cpu_seconds=seconds / 2, pooled=True, setups=20,
                stream_samples=samples, stream_hz=rate, decision_threads=2,
                offered=count, commits=count, ledger_row_writes=count * 2, gaps=0, blocked=0, missed_10ms=0,
                queue_ms=baseline, commit_ms=latency, tick_commit_ms=latency,
                protection_baseline_ms=baseline, protection_loaded_ms=dict(baseline, p99=0.33))


@pytest.fixture
def bundle(tmp_path):
    # These are synthetic unit-test inputs for the manifest format. They never leave tmp_path.
    scope = {"category": "H2", "action": "scheduled_etf", "account": "fixture-account", "setup_id": "fixture-setup",
             "version_id": "fixture-version", "revision": "fixture-revision", "source_sha256": "a" * 64,
             "policy_sha256": "b" * 64}

    def make(kind, source, *, checks=(), synthetic=False, outcome="pass", **fields):
        value = dict(kind=kind, source=source, synthetic=synthetic, outcome=outcome, scope=scope, reviewer="fixture",
                     record_ref=f"fixture-{kind}", checks=dict.fromkeys(checks, True), **fields)
        return _raw(tmp_path, f"{kind}-{fields.get('session', '')}.json", value)

    refs = {
        day: make("practice", "live_data_practice", session=day, live_writes=0, observed_due_execution=index == 0,
                  checks=("shadow_matches", "zero_unresolved", "no_safety_failure"))
        for index, day in enumerate(SESSIONS)
    }
    approval = make("owner_approval", "owner_approval", outcome="approved", owner="Krishna", authority="bounded_proof",
                    proof="lifecycle", instrument="TEST-ETF", side="BUY", max_quantity=1,
                    loss_bound_or_disclosure="Synthetic fixture", fees="Synthetic fixture", margin_buffer="Synthetic fixture",
                    exit="Synthetic fixture", abort="Synthetic fixture", approved_at="2025-02-06T09:00:00+05:30",
                    entry_start="2025-02-06T09:15:00+05:30", entry_end="2025-02-06T15:30:00+05:30",
                    expires_at="2025-02-07T15:30:00+05:30")
    proof = make("live_proof", "supervised_real_money", proof="lifecycle", approval_ref="fixture-owner_approval",
                 started_at="2025-02-06T09:31:00+05:30", ended_at="2025-02-07T09:31:00+05:30",
                 max_observed_quantity=1, instrument="TEST-ETF", side="BUY",
                 checks=("preflight_verified", "no_duplicate_effects", "no_unexplained_exposure", "no_unresolved_claims",
                         "orders_trades_book_charges_journal_matched", "next_session_reconciled", "carried_across_sessions",
                         "holdings_delta_verified", "sell_authority_verified"))
    candidate = dict(scope, blockers=[], cadence="daily", review_date=SESSIONS[-1], practice_sessions=refs,
                     proofs={"lifecycle": dict(approval=approval, evidence=proof)})
    window = dict(exchange="NSE", opens_at="2025-02-05T09:15:00+05:30", closes_at="2025-02-05T15:30:00+05:30")
    candidate["calendar"] = make("calendar", "exchange_calendar", through=SESSIONS[-1], sessions=SESSIONS,
                                 longest_session=window,
                                 checks=("all_completed_sessions_through_review_date", "longest_supported_session_verified"))
    candidate["verification"] = make("verification", "fault_harness", synthetic=True, checks=(
        "phases_a_to_e_and_relevant_f_g", "matrix_and_required_intersections", "no_skipped_prerequisites",
        "restart_verified", "partial_fill_verified", "zero_unresolved"))
    offsets = list(range(0, 1_200_000, 500))
    source = _raw(tmp_path, "offsets.json", offsets)
    replay = dict(_metrics(600, len(offsets), "recorded_2x"), peak_offsets_sha256=source["sha256"])
    candidate["load"] = make("load", "load_harness", synthetic=True,
                             soak=_raw(tmp_path, "soak.json", _metrics(22500, 67500, [2, 4])),
                             peak=_raw(tmp_path, "peak.json", replay), peak_offsets=source,
                             checks=("twenty_setups_five_streaming", "decision_latency_measured", "protection_not_starved"))
    candidate["rollback"] = make("rollback", "rollback_rehearsal", synthetic=True, checks=(
        "increases_frozen", "protection_retained", "pending_work_reconciled", "alerts_inventoried",
        "one_compatible_writer", "broker_and_grants_revalidated"))
    return candidate


def revise(root, ref, **changes):
    path = root / ref["path"]
    record = json.loads(path.read_bytes())
    data = json.dumps(dict(record, **changes)).encode()
    path.write_bytes(data)
    ref["sha256"] = hashlib.sha256(data).hexdigest()


def test_complete_candidate_does_not_qualify_a_sibling_or_authorize_live(bundle, tmp_path):
    sibling = dict(bundle, category="H3", action="rebalance")
    report = qualification.build_report({"schema_version": 1, "candidates": [bundle, sibling]}, tmp_path)
    assert report["status"] == "unqualified"
    assert report["authorizes_live"] is False
    first, second = report["candidates"]
    assert first["status"] == "evidence_complete_for_manual_review"
    assert second["status"] == "unqualified"
    assert "fault matrix: evidence kind or candidate scope mismatch" in second["blockers"]


def test_practice_requires_latest_five_verified_market_sessions(bundle, tmp_path):
    bundle["practice_sessions"].pop(SESSIONS[1])
    result = qualification.report_candidate(bundle, tmp_path)
    assert result["status"] == "unqualified"
    assert result["blockers"] == ["practice: need evidence for each of the latest five completed market sessions"]


@pytest.mark.parametrize("run,changes", [
    ("soak", {"seconds": 22499.999}),
    ("soak", {"scheduled_seconds": 6}),
    ("peak", {"seconds": 599.99}),
    ("peak", {"drain_ms": 110}),
    ("peak", {"stream_hz": [2, 4]}),
    ("peak", {"stream_samples": 1}),
    ("peak", {"baseline_probes": 2999}),
    ("soak", {"loaded_probes": 2249999}),
    ("peak", {"offered": 20, "commits": 20}),
    ("soak", {"blocked": 1}),
    ("soak", {"gaps": False}),
    ("peak", {"missed_10ms": 1}),
    ("peak", {"tick_commit_ms.p95": 250.001}),
    ("soak", {"tick_commit_ms.p99": 1001}),
    ("peak", {"tick_commit_ms.p95": float("nan")}),
    ("soak", {"tick_commit_ms.p99": None}),
    ("peak", {"protection_baseline_ms.p99": float("inf")}),
    ("peak", {"protection_baseline_ms.max": 12}),
    ("soak", {"protection_loaded_ms.p99": 0.331}),
    ("peak", {"protection_loaded_ms.max": 10.001}),
    ("peak", {"platform": "faster-machine"}),
])
def test_load_rejects_rehashed_invalid_metrics(bundle, tmp_path, run, changes):
    load = json.loads((tmp_path / bundle["load"]["path"]).read_bytes())
    metrics = json.loads((tmp_path / load[run]["path"]).read_bytes())
    for field, value in changes.items():
        name, _, key = field.partition(".")
        if key:
            metrics[name][key] = value
        else:
            metrics[name] = value
    revise(tmp_path, load[run], **metrics)
    revise(tmp_path, bundle["load"], **load)
    report = qualification.build_report({"schema_version": 1, "candidates": [bundle]}, tmp_path)
    assert report["status"] == "unqualified" and report["authorizes_live"] is False
    assert report["candidates"][0]["blockers"][0].startswith("load:")


def test_load_requires_raw_metrics_and_matching_peak_source(bundle, tmp_path):
    load = json.loads((tmp_path / bundle["load"]["path"]).read_bytes())
    revise(tmp_path, bundle["load"], soak=None)
    assert qualification.report_candidate(bundle, tmp_path)["status"] == "unqualified"
    revise(tmp_path, bundle["load"], **load)
    (tmp_path / "offsets.json").write_text("[]")
    assert "SHA-256 mismatch" in qualification.report_candidate(bundle, tmp_path)["blockers"][0]
    swapped = list(range(1, 1_200_000, 500))
    revise(tmp_path, bundle["load"], peak_offsets=_raw(tmp_path, "offsets.json", swapped))
    assert "submitted recording" in qualification.report_candidate(bundle, tmp_path)["blockers"][0]
    revise(tmp_path, bundle["load"], peak_offsets=_raw(tmp_path, "offsets.json", [0, 500, 1000]))
    assert "twenty minutes" in qualification.report_candidate(bundle, tmp_path)["blockers"][0]


def test_load_requires_full_verified_calendar_window(bundle, tmp_path):
    window = dict(exchange="MCX", opens_at="2025-02-05T09:00:00+05:30", closes_at="2025-02-05T23:55:00+05:30")
    revise(tmp_path, bundle["calendar"], longest_session=window)
    assert qualification.report_candidate(bundle, tmp_path)["status"] == "unqualified"
    load = json.loads((tmp_path / bundle["load"]["path"]).read_bytes())
    load["soak"] = _raw(tmp_path, "soak.json", _metrics(53700, 161100, [2, 4]))
    revise(tmp_path, bundle["load"], **load)
    report = qualification.build_report({"schema_version": 1, "candidates": [bundle]}, tmp_path)
    assert report["status"] == "evidence_complete_for_manual_review" and report["authorizes_live"] is False


@pytest.mark.parametrize(("changes", "blocker"), [
    ({"synthetic": True}, "required source"),
    ({"live_writes": False}, "zero live writes"),
    ({"observed_due_execution": False}, "quiet sessions"),
    ({"checks": {"no_safety_failure": False}}, "missing verified checks"),
])
def test_practice_rejects_fake_or_unverified_sessions(bundle, tmp_path, changes, blocker):
    revise(tmp_path, bundle["practice_sessions"][SESSIONS[0]], **changes)
    result = qualification.report_candidate(bundle, tmp_path)
    assert result["status"] == "unqualified"
    assert blocker in result["blockers"][0]


def test_approval_requires_matching_issuer_and_window_and_intact_digest(bundle, tmp_path):
    proof = bundle["proofs"]["lifecycle"]
    revise(tmp_path, proof["approval"], authority="standing_grant")
    result = qualification.report_candidate(bundle, tmp_path)
    assert result["blockers"] == ["lifecycle: a separate matching, owner-authorized proof is required"]
    revise(tmp_path, proof["approval"], authority="bounded_proof", expires_at="2025-02-06T16:00:00+05:30")
    result = qualification.report_candidate(bundle, tmp_path)
    assert result["blockers"] == ["lifecycle: proof falls outside its approved, completed window"]
    (tmp_path / proof["evidence"]["path"]).write_text("{}")
    result = qualification.report_candidate(bundle, tmp_path)
    assert result["blockers"] == ["lifecycle: evidence SHA-256 mismatch"]


def test_monthly_candidate_requires_missed_period_replay(bundle, tmp_path):
    bundle["cadence"] = "monthly"
    result = qualification.report_candidate(bundle, tmp_path)
    assert result["status"] == "unqualified"
    assert result["blockers"] == ["practice: weekly and monthly triggers require missed-period replay evidence"]


def test_cli_template_and_invalid_manifest_are_fail_closed(tmp_path, capsys):
    path = tmp_path / "manifest.json"
    assert qualification.main(["--template"]) == 0
    path.write_text(capsys.readouterr().out)
    assert qualification.main([str(path)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert {row["scope"]["category"] for row in report["candidates"]} == qualification.PROOFS.keys()
    assert all(row["status"] == "unqualified" for row in report["candidates"])
    path.write_text("[]")
    assert qualification.main([str(path)]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "unqualified"

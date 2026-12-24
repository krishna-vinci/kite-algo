"""Review a redacted autonomy evidence bundle without connecting to the platform."""

import argparse
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path


PROOFS = {
    "H1": {"two_leg_spread": ("hedge_confirmed", "server_only", "short_closed_before_hedge")},
    "H1a": {action: ("exact_basket", "no_hedge_in_basket", "no_orphan_alerts", "staged_exit_verified")
            for action in ("single_short", "multi_short")},
    "H1b": {"intentional_uncovered": ("uncovered_quantity_authorized", "server_protection", "buyback_verified")},
    "H1c": {action: ("both_stages_reconciled", "residual_protection", "charges_verified")
            for action in ("single_leg", "hedged_spread")},
    "H2": {action: ("carried_across_sessions", "holdings_delta_verified", "sell_authority_verified")
           for action in ("scheduled_cnc", "scheduled_etf")},
    "H3": {"rebalance": ("screen_snapshot_verified", "weighted_targets_verified", "funds_verified", "allocation_once")},
    "H4": {"intraday": ("cutoff_met", "no_conversion", "no_overnight_residue")},
    "H5": {"entry_exit": ("multiplier_verified", "margin_verified"),
           "roll": ("multiplier_verified", "margin_verified", "old_contract_flat", "new_exposure_within_grant")},
    "H6": {"session_exit": ("exchange_cutoff_met", "watchdog_verified", "alert_only_disclosed")},
}
IDENTITY = ("category", "action", "account", "setup_id", "version_id", "revision", "source_sha256", "policy_sha256")
IST = timezone(timedelta(hours=5, minutes=30))
ABORT = (
    "Stop new risk and alert Krishna on stale data, missing protection, unexpected exposure, grant mismatch or a breached limit.",
    "Keep protection, ingestion and reconciliation running. Use the approved scoped exit or escalate if unavailable.",
    "Match broker orders and trades to positions, holdings, reservations, charges and journal at close and the next session.",
)
ROLLBACK = (
    "Freeze increases. Preserve active exits, reconcile pending work and inventory broker alerts before switching versions.",
    "Keep one active writer epoch. Use a compatible release or retain compatible protection and roll forward a fix.",
    "Preserve evidence and verify broker state and grants before reopening. A restored database never authorizes resumption.",
)


def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def sha256_text(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def iso_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("expected YYYY-MM-DD")
    return date.fromisoformat(value)


def instant(value):
    if not isinstance(value, str):
        raise ValueError("expected a timestamp with offset")
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("expected a timestamp with offset") from None
    if result.utcoffset() is None:
        raise ValueError("expected a timestamp with offset")
    return result


def require_checks(record, required):
    checks = record.get("checks")
    if not isinstance(checks, dict) or any(checks.get(check) is not True for check in required):
        missing = [check for check in required if not isinstance(checks, dict) or checks.get(check) is not True]
        raise ValueError("missing verified checks: " + ", ".join(missing))


def evidence_json(ref, root):
    if not isinstance(ref, dict) or not nonblank(ref.get("path")) or not sha256_text(ref.get("sha256")):
        raise ValueError("missing evidence path or SHA-256")
    relative = Path(ref["path"])
    path = (root / relative).resolve()
    if relative.is_absolute() or not path.is_relative_to(root) or not path.is_file():
        raise ValueError("expected an evidence file within the bundle")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != ref["sha256"]:
        raise ValueError("evidence SHA-256 mismatch")
    return json.loads(data)


def artifact(ref, root, scope, kind, source, *, synthetic=False):
    record = evidence_json(ref, root)
    if not isinstance(record, dict) or record.get("scope") != scope or record.get("kind") != kind:
        raise ValueError("evidence kind or candidate scope mismatch")
    outcome = "approved" if kind == "owner_approval" else "pass"
    if (record.get("source") != source or record.get("synthetic") is not synthetic
            or record.get("outcome") != outcome or not nonblank(record.get("reviewer"))
            or not nonblank(record.get("record_ref"))):
        raise ValueError("evidence lacks a passing, reviewed record of the required source")
    return record


def _measurement(row, key, low, high, *, integer=False):
    value = row.get(key)
    if type(value) not in ((int,) if integer else (int, float)) or not low <= value <= high:
        raise ValueError(f"missing, invalid or out-of-budget measurement {key}")
    return value


def _load_run(metrics, seconds, samples, rate):
    """Reconcile both the schedule and its actual measurements with the D3 harness."""
    if not isinstance(metrics, dict) or metrics.get("stream_hz") != rate:
        raise ValueError("wrong or missing load profile")
    if not nonblank(metrics.get("platform")) or type(metrics.get("pooled")) is not bool:
        raise ValueError("missing load host or pool configuration")
    cpus = _measurement(metrics, "logical_cpus", 1, 65536, integer=True)
    _measurement(metrics, "peak_rss_kib", 1, 2**50, integer=True)
    _measurement(metrics, "cpu_seconds", 0.001, (seconds + 5) * cpus)
    elapsed = _measurement(metrics, "seconds", seconds, seconds + 5)
    drain = _measurement(metrics, "drain_ms", 0, 5000)
    # The harness rounds elapsed seconds and drain milliseconds to three decimals.
    if (elapsed - seconds) * 1000 + 0.501 < drain:
        raise ValueError("draining cannot count towards the scheduled load")
    # Five stream consumers, ten one-second consumers (interval and event)
    # and five scheduled decisions. Each commit requires a claim and a write.
    offered = 5 * samples + 10 * seconds + 5
    expected = dict(scheduled_seconds=seconds, setups=20, stream_samples=samples, offered=offered,
                    commits=offered, ledger_row_writes=2 * offered, blocked=0, gaps=0, missed_10ms=0)
    for key, value in expected.items():
        _measurement(metrics, key, value, value, integer=True)
    _measurement(metrics, "decision_threads", 2, 2, integer=True)
    _measurement(metrics, "baseline_probes", 3000, 3500, integer=True)
    _measurement(metrics, "loaded_probes", 100 * seconds, 100 * (seconds + 5) + 1, integer=True)
    for name in ("queue_ms", "commit_ms", "tick_commit_ms", "protection_baseline_ms", "protection_loaded_ms"):
        stats = metrics.get(name)
        if not isinstance(stats, dict):
            raise ValueError(f"missing distribution {name}")
        previous = 0
        for key in ("p50", "p95", "p99", "max"):
            previous = _measurement(stats, key, previous, 1000 * (seconds + 5))
        if name != "queue_ms" and not stats["p95"]:
            raise ValueError(f"missing positive p95 for {name}")
    tick = metrics["tick_commit_ms"]
    if tick["p95"] > 250 or tick["p99"] > 1000:
        raise ValueError("tick decision latency exceeds 250 ms p95 or 1000 ms p99")
    baseline, loaded = metrics["protection_baseline_ms"], metrics["protection_loaded_ms"]
    if (max(baseline["max"], loaded["max"]) > 10
            or Decimal(str(loaded["p99"])) > Decimal(str(baseline["p99"])) * Decimal("1.1")):
        raise ValueError("protection exceeds the 10 ms deadline or 10% p99 regression budget")
    return tuple(metrics[k] for k in ("platform", "logical_cpus", "pooled", "decision_threads"))


def check_load(record, candidate, root, scope):
    calendar = artifact(candidate.get("calendar"), root, scope, "calendar", "exchange_calendar")
    require_checks(calendar, ("longest_supported_session_verified",))
    window = calendar.get("longest_session")
    if not isinstance(window, dict) or not nonblank(window.get("exchange")):
        raise ValueError("missing longest supported session")
    duration = (instant(window.get("closes_at")) - instant(window.get("opens_at"))).total_seconds()
    if not duration.is_integer() or not 600 < duration <= 82800:
        raise ValueError("invalid full session duration")
    seconds = int(duration)
    samples = 2 * (seconds // 2) + 4 * (seconds - seconds // 2)
    soak = _load_run(evidence_json(record.get("soak"), root), seconds, samples, [2, 4])
    offsets = evidence_json(record.get("peak_offsets"), root)
    if (not isinstance(offsets, list) or not 1 <= len(offsets) <= 2_000_000
            or any(type(ms) is not int or not 0 <= ms < 1_200_000 for ms in offsets)
            or offsets[0] >= 2000 or offsets[-1] < 1_198_000
            or any(a > b for a, b in zip(offsets, offsets[1:]))):
        raise ValueError("expected twenty minutes of ordered recorded peak offsets")
    peak_report = evidence_json(record.get("peak"), root)
    peak = _load_run(peak_report, 600, len(offsets), "recorded_2x")
    if peak_report.get("peak_offsets_sha256") != record["peak_offsets"]["sha256"]:
        raise ValueError("replay did not use the submitted recording")
    if soak != peak:
        raise ValueError("load host or worker configuration changed between runs")


def report_candidate(candidate, root):
    blockers = []
    if not isinstance(candidate, dict):
        return {"status": "unqualified", "blockers": ["candidate must be an object"]}
    scope = {key: candidate.get(key) for key in IDENTITY}
    category, action = scope["category"], scope["action"]
    if (not all(nonblank(value) for value in scope.values()) or not sha256_text(scope["source_sha256"])
            or not sha256_text(scope["policy_sha256"])):
        blockers.append("candidate identity is incomplete")
    if not isinstance(category, str) or not isinstance(action, str) or action not in PROOFS.get(category, {}):
        blockers.append("unknown proof category or action")
    if blockers:
        return {"scope": scope, "status": "unqualified", "blockers": blockers}

    def review(label, check):
        try:
            return check()
        except (ValueError, OSError, RuntimeError) as exc:
            # Avoid printing paths, parser context or other contents of the bundle.
            reason = str(exc) if type(exc) is ValueError else "cannot read or parse the evidence"
            blockers.append(f"{label}: {reason}")
            return None

    def read(field, source, checks=(), *, synthetic=False):
        record = artifact(candidate.get(field), root, scope, field, source, synthetic=synthetic)
        require_checks(record, checks)
        return record

    review("fault matrix", lambda: read("verification", "fault_harness", (
        "phases_a_to_e_and_relevant_f_g", "matrix_and_required_intersections",
        "no_skipped_prerequisites", "restart_verified", "partial_fill_verified", "zero_unresolved",
    ), synthetic=True))
    review("load", lambda: check_load(read("load", "load_harness", (
        "twenty_setups_five_streaming", "decision_latency_measured", "protection_not_starved",
    ), synthetic=True), candidate, root, scope))
    review("rollback", lambda: read("rollback", "rollback_rehearsal", (
        "increases_frozen", "protection_retained", "pending_work_reconciled", "alerts_inventoried",
        "one_compatible_writer", "broker_and_grants_revalidated",
    ), synthetic=True))
    practice_end = review("practice", lambda: practice(candidate, root, scope))

    proof_kinds = ("arm_disarm", "supervised_trigger") if category == "H1a" else ("lifecycle",)
    proof_records = []
    evidence = candidate.get("proofs")
    for proof_kind in proof_kinds:
        proof = evidence.get(proof_kind) if isinstance(evidence, dict) else None
        record = review(proof_kind, lambda: live_proof(proof, root, scope, proof_kind, practice_end))
        if record is not None:
            proof_records.append(record)
    approval_refs = [record[0] for record in proof_records]
    if len(set(approval_refs)) != len(approval_refs):
        blockers.append("each real-money proof needs a distinct approval reference")
    if category == "H1a" and len(proof_records) == 2:
        (_, _, arm_end), (_, trigger_start, _) = proof_records
        if arm_end > trigger_start:
            blockers.append("supervised trigger must follow completed arm, read-back and disarm")
    operator_blockers = candidate.get("blockers")
    if not isinstance(operator_blockers, list) or not all(nonblank(value) for value in operator_blockers):
        blockers.append("operator blockers have not been reviewed")
    else:
        blockers.extend(operator_blockers)

    return {"scope": scope, "review_date": candidate.get("review_date"),
            "status": "unqualified" if blockers else "evidence_complete_for_manual_review", "blockers": blockers,
            "approval_refs": approval_refs}


def practice(candidate, root, scope):
    calendar = artifact(candidate.get("calendar"), root, scope, "calendar", "exchange_calendar")
    require_checks(calendar, ("all_completed_sessions_through_review_date",))
    review_date = iso_date(candidate.get("review_date"))
    if iso_date(calendar.get("through")) != review_date or review_date > datetime.now(IST).date():
        raise ValueError("calendar must cover the declared review date")
    sessions = calendar.get("sessions")
    if not isinstance(sessions, list):
        raise ValueError("missing completed exchange sessions")
    dates = [iso_date(value) for value in sessions]
    if dates != sorted(set(dates)) or len(dates) < 5 or dates[-1] > review_date:
        raise ValueError("calendar needs five or more ordered, unique completed sessions")
    refs = candidate.get("practice_sessions")
    if not isinstance(refs, dict) or set(refs) != set(sessions[-5:]):
        raise ValueError("need evidence for each of the latest five completed market sessions")
    cadence = candidate.get("cadence")
    if cadence not in ("intraday", "daily", "weekly", "monthly"):
        raise ValueError("cadence must be intraday, daily, weekly or monthly")
    observed_execution = False
    for day in sessions[-5:]:
        record = artifact(refs[day], root, scope, "practice", "live_data_practice")
        if record.get("session") != day or type(record.get("live_writes")) is not int or record["live_writes"] != 0:
            raise ValueError(f"{day} requires same-session evidence and zero live writes")
        require_checks(record, ("shadow_matches", "zero_unresolved", "no_safety_failure"))
        observed_execution |= record.get("observed_due_execution") is True
    if not observed_execution:
        raise ValueError("quiet sessions alone do not prove execution")
    if cadence in ("weekly", "monthly"):
        if not candidate.get("missed_period_replay"):
            raise ValueError("weekly and monthly triggers require missed-period replay evidence")
        replay = artifact(candidate.get("missed_period_replay"), root, scope,
                          "missed_period_replay", "fault_harness", synthetic=True)
        require_checks(replay, ("missed_period_replayed", "no_duplicate_execution"))
    return dates[-1]


def live_proof(proof, root, scope, proof_kind, practice_end):
    if not isinstance(proof, dict):
        raise ValueError("missing separate approval and lifecycle evidence")
    approval = artifact(proof.get("approval"), root, scope, "owner_approval", "owner_approval")
    lifecycle = artifact(proof.get("evidence"), root, scope, "live_proof", "supervised_real_money")
    if (approval.get("owner") != "Krishna" or approval.get("authority") != "bounded_proof"
            or approval.get("proof") != proof_kind or lifecycle.get("proof") != proof_kind
            or lifecycle.get("approval_ref") != approval["record_ref"]):
        raise ValueError("a separate matching, owner-authorized proof is required")
    for field in ("instrument", "side", "loss_bound_or_disclosure", "fees", "margin_buffer", "exit", "abort"):
        if not nonblank(approval.get(field)):
            raise ValueError(f"approval is missing {field}")
    quantity = approval.get("max_quantity")
    if type(quantity) is not int or quantity < 1:
        raise ValueError("approval needs a positive maximum quantity")
    approved_at = instant(approval.get("approved_at"))
    entry_start = instant(approval.get("entry_start"))
    entry_end = instant(approval.get("entry_end"))
    expires_at = instant(approval.get("expires_at"))
    started_at = instant(lifecycle.get("started_at"))
    ended_at = instant(lifecycle.get("ended_at"))
    if not (approved_at <= entry_start <= started_at <= entry_end <= expires_at
            and started_at <= ended_at <= expires_at and ended_at <= datetime.now(ended_at.tzinfo)):
        raise ValueError("proof falls outside its approved, completed window")
    if practice_end is not None and started_at.astimezone(IST).date() <= practice_end:
        raise ValueError("proof must follow the five completed practice sessions")
    observed = lifecycle.get("max_observed_quantity")
    minimum, maximum = (0, 0) if proof_kind == "arm_disarm" else (1, quantity)
    if type(observed) is not int or not minimum <= observed <= maximum:
        raise ValueError("proof lacks a matching, bounded observed quantity")
    if (lifecycle.get("instrument") != approval["instrument"] or lifecycle.get("side") != approval["side"]):
        raise ValueError("observed instrument or side differs from the approval")
    checks = ("preflight_verified", "no_duplicate_effects", "no_unexplained_exposure", "no_unresolved_claims")
    if proof_kind == "arm_disarm":
        require_checks(lifecycle, checks + ("armed_read_back_disarmed", "no_orphan_alerts"))
    else:
        require_checks(lifecycle, checks + ("orders_trades_book_charges_journal_matched", "next_session_reconciled")
                       + PROOFS[scope["category"]][scope["action"]])
    return approval["record_ref"], started_at, ended_at


def build_report(manifest, root):
    candidates = manifest.get("candidates") if isinstance(manifest, dict) else None
    if (not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int
            or manifest["schema_version"] != 1 or not isinstance(candidates, list) or not candidates):
        return {"status": "unqualified", "blockers": ["expected a version 1 manifest with candidates"],
                "candidates": [], "abort_checklist": ABORT, "rollback_checklist": ROLLBACK, "authorizes_live": False}
    results = [report_candidate(candidate, root) for candidate in candidates]
    identities = [json.dumps(result.get("scope"), sort_keys=True) for result in results]
    approval_scopes = {}
    for index, result in enumerate(results):
        for approval_ref in result.get("approval_refs", []):
            approval_scopes.setdefault(approval_ref, set()).add(index)
    for index, result in enumerate(results):
        if identities.count(identities[index]) > 1:
            result["blockers"].append("duplicate candidate scope")
        if any(len(approval_scopes[ref]) > 1 for ref in result.get("approval_refs", [])):
            result["blockers"].append("approval reference reused across candidates")
        if result["blockers"]:
            result["status"] = "unqualified"
    ready = all(result["status"] == "evidence_complete_for_manual_review" for result in results)
    return {"status": "evidence_complete_for_manual_review" if ready else "unqualified",
            "blockers": [], "candidates": results,
            "abort_checklist": ABORT, "rollback_checklist": ROLLBACK, "authorizes_live": False}


def template():
    return {"schema_version": 1, "candidates": [
        {**dict.fromkeys(IDENTITY), "category": category, "action": action, "cadence": None,
         "review_date": None, "blockers": ["Pending independent review"], "verification": None,
         "load": None, "rollback": None, "calendar": None, "practice_sessions": {},
         "missed_period_replay": None, "proofs": {}}
        for category, actions in PROOFS.items() for action in actions
    ]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("manifest", nargs="?", type=Path)
    group.add_argument("--template", action="store_true", help="print an unqualified manifest template")
    args = parser.parse_args(argv)
    if args.template:
        print(json.dumps(template(), indent=2))
        return 0
    try:
        path = args.manifest.resolve()
        manifest = json.loads(path.read_bytes())
    except (OSError, ValueError, RuntimeError):
        manifest = {}
        path = args.manifest.absolute()
    report = build_report(manifest, path.parent)
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "evidence_complete_for_manual_review" else 1


if __name__ == "__main__":
    raise SystemExit(main())

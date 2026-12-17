# Autonomy qualification evidence

Phase H requires independent evidence for each setup, version and action. The offline report checks a redacted bundle against the [verification matrix and rollout criteria](../plans/2026-12-17-autonomous-master-plan.md#49-h--real-money-proofs-and-rollout). It reads local files and prints JSON.

## Create an unqualified bundle

Run from the repository root with a new bundle directory.

```sh
mkdir -p /tmp/kite-autonomy-review
python scripts/autonomy_qualification.py --template > /tmp/kite-autonomy-review/manifest.json
python scripts/autonomy_qualification.py /tmp/kite-autonomy-review/manifest.json
```

The template lists every supported proof shape with empty identity and evidence fields. Keep the rows under review. Incomplete or invalid evidence returns `unqualified` with exit status 1 and blockers per row. Exit status 0 means all included rows have complete evidence for manual review. Every report sets `authorizes_live` to `false`.

Use the exact candidate revision, setup version, strategy source hash and policy hash. Use an unambiguous redacted account reference consistently. Keep separate rows for CNC and ETF, single-short and multi-short ATO, single-leg and hedged spread reductions, and futures entry/exit and roll. A change to the candidate identity requires fresh practice on that identity. Put human sell authorization, unavailable broker access, unexplained exposure, orphan alerts and missing required risk limits in `blockers`. Use `[]` only after checking for outstanding issues.

## Link evidence records

Each reference has a `path` relative to the manifest directory and `sha256` over the exact file bytes. For existing reports or logs, create a reviewed JSON summary and put the immutable original report ID or path in `record_ref`. Preserve the original revision, timestamps, source and reviewer. Store only redacted evidence. Calculate the lowercase digest once the file is final with `sha256sum FILE`.

Every artifact has `kind`, `source`, `synthetic`, `outcome`, `record_ref`, `reviewer` and `scope`. The scope contains exactly `category`, `action`, `account`, `setup_id`, `version_id`, `revision`, `source_sha256` and `policy_sha256`, matching the manifest row. This example is intentionally unqualified.

```json
{
  "kind": "practice",
  "source": "live_data_practice",
  "synthetic": true,
  "outcome": "pending",
  "record_ref": null,
  "reviewer": null,
  "scope": {},
  "session": "2025-02-05",
  "live_writes": 0,
  "observed_due_execution": false,
  "checks": {
    "shadow_matches": false,
    "zero_unresolved": false,
    "no_safety_failure": false
  }
}
```

The release reviewer authenticates the original owner approval, raw evidence, and calendar completeness. A local SHA-256 digest establishes file integrity. Keep fixture and demo records marked synthetic. The report stops at manual review even when all evidence fields match.

### Simulation, load and rollback

These gates accept synthetic evidence. The artifact `kind` is the manifest field name, `outcome` must be `pass`, and every listed key must be `true` in the artifact's `checks` object.

| Field | Source | Required checks |
| --- | --- | --- |
| `verification` | `fault_harness` | `phases_a_to_e_and_relevant_f_g`, `matrix_and_required_intersections`, `no_skipped_prerequisites`, `restart_verified`, `partial_fill_verified`, `zero_unresolved` |
| `load` | `load_harness` | `twenty_setups_five_streaming`, `decision_latency_measured`, `protection_not_starved` |
| `rollback` | `rollback_rehearsal` | `increases_frozen`, `protection_retained`, `pending_work_reconciled`, `alerts_inventoried`, `one_compatible_writer`, `broker_and_grants_revalidated` |
| `missed_period_replay` | `fault_harness` | `missed_period_replayed`, `no_duplicate_execution` |

Preserve matrix case IDs, refusal cases, restart and partial-fill timelines, and outstanding findings in the verification report. Keep the actual concurrency and measured latency in the load report. A skipped prerequisite is a blocker.

### Five consecutive practice sessions

Set `review_date` to the practice review date in IST and `cadence` to `intraday`, `daily`, `weekly` or `monthly`. Link a `calendar` artifact from `exchange_calendar` with `through` equal to `review_date` and `sessions` containing the ordered completed market dates. Set `checks.all_completed_sessions_through_review_date` after comparing the dates with the relevant exchange calendar. Omit holidays and sessions still in progress.

The `practice_sessions` object must contain an artifact reference for each of the latest five market dates. Calendar and practice artifacts require `synthetic: false` and `outcome: pass`. Each practice artifact uses `source: live_data_practice`, its matching `session`, integer `live_writes: 0`, and passing `shadow_matches`, `zero_unresolved` and `no_safety_failure` checks. At least one session must have `observed_due_execution: true` with an underlying practice decision and order lifecycle. Weekly and monthly cadences also require missed-period replay. A failed or missing session in the window blocks the row. Start the clean count again after a safety failure or material change.

### Separate approval and supervised proof

Populate `proofs.lifecycle` with `approval` and `evidence` references. For H1a use `proofs.arm_disarm` and `proofs.supervised_trigger`, each with its own approval. The reviewer checks Krishna's explicit authorization for each bounded attempt. A change or retry needs a fresh approval.

- The approval artifact uses `kind` and `source` equal to `owner_approval`, `synthetic: false`, `outcome: approved`, `owner: Krishna`, `authority: bounded_proof`, and a `proof` matching the enclosing proof key. Record `instrument`, `side`, positive integer `max_quantity`, `loss_bound_or_disclosure`, `fees`, `margin_buffer`, `exit`, `abort`, `approved_at`, `entry_start`, `entry_end` and `expires_at`. Use timezone-aware ISO timestamps. Include explicit disclosure of unbounded or unknown loss where applicable.
- The proof uses `kind: live_proof`, `source: supervised_real_money`, `synthetic: false`, `outcome: pass`, the matching `proof`, and an `approval_ref` matching the approval's `record_ref`. Include `started_at`, `ended_at`, `max_observed_quantity`, `instrument` and `side`. In the underlying report record starting manual lots, broker order and trade IDs, linked claims and reservations, protection, charges, holding and position deltas, and journal references.
- All proofs require `preflight_verified`, `no_duplicate_effects`, `no_unexplained_exposure` and `no_unresolved_claims`. Lifecycle and supervised trigger also require `orders_trades_book_charges_journal_matched`, `next_session_reconciled` and the shape checks in `PROOFS` in [the command](../../scripts/autonomy_qualification.py). Arm/disarm requires `armed_read_back_disarmed` and `no_orphan_alerts`.

Before any separately authorized proof, verify one writer, login, feed, calendar, clock, open orders, positions and holdings, protected residuals, cash, loss policy, authorization, alerts, independent owner access, and rollback readiness. Any uncertainty blocks the start. The command prints abort and rollback checklists with every outcome. Retain the report and manual review alongside the exact artifacts. Rollout of an approved setup or action remains a separate release decision.

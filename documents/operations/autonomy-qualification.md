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

### Load evidence for D3

Use the longest supported exchange session for the intended deployment. Check the imported calendar, including seasonal closes and special sessions. Put its exchange and offset-aware timestamps in the candidate's `calendar` artifact under `longest_session`. Set `checks.longest_supported_session_verified` only after reviewing that choice. A calendar fragment for an example NSE session follows.

```json
{
  "longest_session": {
    "exchange": "NSE",
    "opens_at": "2025-02-05T09:15:00+05:30",
    "closes_at": "2025-02-05T15:30:00+05:30"
  }
}
```

Run [the disposable PostgreSQL load harness](../../tests/integration/test_setup_load_postgres.py) twice on the same machine and worker configuration. Retain the full logs and capture the single JSON metrics line from each successful run unchanged. Set `SETUP_LOAD_PG_TEST=1`, `PYTHON_DOTENV_DISABLED=1` and `SETUP_LOAD_REQUIRE_BUDGET=1` for both runs. The reviewed synthetic `load` artifact must link three files using the same bundle-relative `path` and `sha256` references as the manifest.

| Field on the load artifact | File and measurement |
| --- | --- |
| `soak` | Raw metrics for `SETUP_LOAD_SECONDS` equal to the full verified window in seconds, with `SETUP_LOAD_PEAK_OFFSETS` unset. The example above needs 22,500 seconds. The harness runs at 2 Hz for the first half and 4 Hz for the remainder. |
| `peak_offsets` | The original redacted recorded peak as an ordered JSON array of integer millisecond offsets in [0, 1200000). Retain the original capture reference and reviewer. The first and last arrivals must be within two seconds of the respective boundaries. See [Capture a peak](#capture-a-peak). |
| `peak` | Raw `recorded_2x` metrics with `SETUP_LOAD_PEAK_OFFSETS` pointing to that file. The harness compresses 20 minutes into 600 seconds and records the SHA-256 of the bytes it consumed as `peak_offsets_sha256`. The report requires the same digest in `peak_offsets`. |

Each run needs the exact `scheduled_seconds` and at least that many elapsed `seconds`, with up to five extra seconds for draining. Smoke tests cannot qualify. The checker calculates the expected offers from five stream consumers per sample, ten interval and event consumers per second and five scheduled decisions. It requires all offers committed, two ledger writes per commit, and zero `gaps`, `blocked` and `missed_10ms`. Keep host, CPU, memory, drain and queue evidence. Report p50, p95, p99 and maximum for queue, commit, tick commit, and both protection timing distributions.

The protection timer must start before measurement, include overdue deadlines through shutdown and publish the sample counts. The report requires at least 3,000 `baseline_probes` over the 30-second baseline and 100 `loaded_probes` per scheduled second. Both counts allow up to five extra seconds. A late callback that preserves the prior state cannot count as a successful decision in this harness. The sample timings include replay dispatch lag. The event fixtures have their own clock, so a quiet stream cannot repeat an event ID.

Both runs must meet tick-to-commit p95 ≤250 ms and p99 ≤1,000 ms. Loaded protection p99 must be at most 110% of its own isolated baseline. Both baseline and loaded protection maxima must stay within 10 ms. Use end-to-end samples, since summing component percentiles cannot establish the deadline. Missing, nonfinite or contradictory measurements block review. The reviewer still authenticates the peak capture, calendar and machine, checks recovery times and workload representativeness, and verifies dispatch, acceptance and fill timing separately. Passing this offline check grants no live authority.

### Five consecutive practice sessions

Set `review_date` to the practice review date in IST and `cadence` to `intraday`, `daily`, `weekly` or `monthly`. Link a `calendar` artifact from `exchange_calendar` with `through` equal to `review_date` and `sessions` containing the ordered completed market dates. Set `checks.all_completed_sessions_through_review_date` after comparing the dates with the relevant exchange calendar. Omit holidays and sessions still in progress.

The `practice_sessions` object must contain an artifact reference for each of the latest five market dates. Calendar and practice artifacts require `synthetic: false` and `outcome: pass`. Each practice artifact uses `source: live_data_practice`, its matching `session`, integer `live_writes: 0`, and passing `shadow_matches`, `zero_unresolved` and `no_safety_failure` checks. At least one session must have `observed_due_execution: true` with an underlying practice decision and order lifecycle. Weekly and monthly cadences also require missed-period replay. A failed or missing session in the window blocks the row. Start the clean count again after a safety failure or material change.

### Separate approval and supervised proof

Populate `proofs.lifecycle` with `approval` and `evidence` references. For H1a use `proofs.arm_disarm` and `proofs.supervised_trigger`, each with its own approval. The reviewer checks Krishna's explicit authorization for each bounded attempt. A change or retry needs a fresh approval.

- The approval artifact uses `kind` and `source` equal to `owner_approval`, `synthetic: false`, `outcome: approved`, `owner: Krishna`, `authority: bounded_proof`, and a `proof` matching the enclosing proof key. Record `instrument`, `side`, positive integer `max_quantity`, `loss_bound_or_disclosure`, `fees`, `margin_buffer`, `exit`, `abort`, `approved_at`, `entry_start`, `entry_end` and `expires_at`. Use timezone-aware ISO timestamps. Include explicit disclosure of unbounded or unknown loss where applicable.
- The proof uses `kind: live_proof`, `source: supervised_real_money`, `synthetic: false`, `outcome: pass`, the matching `proof`, and an `approval_ref` matching the approval's `record_ref`. Include `started_at`, `ended_at`, `max_observed_quantity`, `instrument` and `side`. In the underlying report record starting manual lots, broker order and trade IDs, linked claims and reservations, protection, charges, holding and position deltas, and journal references.
- All proofs require `preflight_verified`, `no_duplicate_effects`, `no_unexplained_exposure` and `no_unresolved_claims`. Lifecycle and supervised trigger also require `orders_trades_book_charges_journal_matched`, `next_session_reconciled` and the shape checks in `PROOFS` in [the command](../../scripts/autonomy_qualification.py). Arm/disarm requires `armed_read_back_disarmed` and `no_orphan_alerts`.

Before any separately authorized proof, verify one writer, login, feed, calendar, clock, open orders, positions and holdings, protected residuals, cash, loss policy, authorization, alerts, independent owner access, and rollback readiness. Any uncertainty blocks the start. The command prints abort and rollback checklists with every outcome. Retain the report and manual review alongside the exact artifacts. Rollout of an approved setup or action remains a separate release decision.

### Capture a peak

Choose a representative busy 20-minute market window and instrument set before starting. Use an authorized test feed and a worker token scoped to `market:stream`. The helper uses only the ordered ticks endpoint. It cannot inspect the permissions granted to the token. Use a trusted HTTPS origin and supply the worker credential at the hidden terminal prompt. Do not save it with evidence.

Start before the window so the stream can observe each instrument. Repeat the public instrument argument for each instrument under review. Supply an offset-aware ISO start time and a new output filename.

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. .venv/bin/python -m scripts.ops.capture_peak_offsets \
  --base-url "$WORKER_ORIGIN" --start "$WINDOW_START" \
  --instrument-token "$INSTRUMENT_ID" --output "$NEW_OFFSETS_FILE"
```

The helper looks for each requested instrument before, inside and after the window. It rejects stale or reconstructed frames, disconnects, epoch changes on an observed shard and backwards observations. The server checks shard continuity before filtering by instrument, so gaps between two selected sequence numbers can be legitimate. Same-millisecond arrivals are preserved. No prices or order data go into the offsets file.

Keep the printed digest, count and window with the original source reference, scope and independent review. A successful capture is unreviewed. Confirm the feed was representative and complete before replay. The load harness delivers each arrival to five consumers. Do not thin arrivals to pass the budget. If a setup cannot keep up, record the failure and retain the original trace.

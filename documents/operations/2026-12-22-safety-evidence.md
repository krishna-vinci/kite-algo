# Safety evidence · 22 December 2026

[Master plan §4.17](../plans/2026-12-17-autonomous-master-plan.md#overall-checklist) · Offline checks against the working tree based on `c3581c0`. Synthetic prices, clocks and broker boundaries. Disposable PostgreSQL databases on loopback. No production inspection, live permission, orders, deployment or Practice credit.

**Decision. Keep live automatic restart and wider rollout on hold.** The protection timer exceeded the existing limit. Host recovery within 60 seconds and full-stack rollback remain unproven. The action inventory below found no complete current-candidate lifecycle.

## 2.2 · Protection and ownership

| Result | Evidence |
|---|---|
| Pass, synthetic | The [owner exit tests](../../tests/integration/test_option_run_owner_exit_postgres.py#L433) cover a race between exit requests, a lost response followed by recovery, and a manual intervention surviving restart with the original 60-second deadline and one claim. The [ownership suite](../../tests/integration/test_option_protection_ownership_postgres.py) covers transfer and competing owners. Together 19 passed. |
| Pass, synthetic | [Queued exits](../../tests/options/test_staged_exit_backoff.py#L134) exercise changed quantities, overlapping ownership, replacement inventory, working orders, stale evidence and dependent shorts. Worker protection, backup guard, staged exits and qualification checks together passed 146 tests plus three subtests. |
| Pass, three synthetic cases | [Cancelled partial close](../../tests/integration/test_hosted_live_phase2b_protection_postgres.py#L1308) requested 50, filled 20, then requested only the terminal remainder of 30. Separate cases cover concurrent triggers and independent protection after a worker run closes. |

A later manual order can race the final broker read. Do not infer ownership from aggregate net quantity. The historical setup discrepancies in §2.1 require their own reconciliation.

## 2.3 · Recovery and load

- **Pass, synthetic** — 52 selected tests passed across release, watchdog, supervisor lifecycle and decision recovery. They exercised worker fencing, pending decisions, restart eligibility, compatible rollback and writer handoff, stale status, login loss and notification retries to a [loopback receiver](../../tests/ops/test_watchdog.py#L51). The incident deadline for a manual close is independent of the restart target.
- **Partial, deployment** — [Prior isolated gateway tests](autonomy-engineering-review.md#stage-6i--gateway-recovery-rollback-and-phone-delivery) measured 53 ms and 103 ms to reconnect. [Default Docker isolation failed](2026-12-19-reliability-followup.md#what-is-still-open). A gateway reconnect or an app notification cannot establish host restoration or independent watchdog delivery. Rehearse worker, feed, login and host loss on an isolated matching stack with separate users and a working order. Timestamp dependency restoration and first reconciled eligible decision, require ≤60 seconds, one writer, no duplicate sends, protection continuity while the app runs, watchdog delivery during host loss and compatible rollback. Record exact blockers for ineligible restarts.
- **Failed, load** — [Mixed load](../../tests/integration/test_setup_load_postgres.py#L306) ran six seconds with 20 setups, five streaming at 2 then 4 Hz, two decision threads and no SDK processes. 155/155 committed, 310 ledger writes, no gaps, blocks or missed 10 ms probes. Tick to commit p95/p99 was 58.861/80.907 ms. Queue p99 was 178.916 ms. Timer p99 went from 0.376 to **0.928 ms** against **0.4136 ms** allowed. Wake lag p99 rose from 0.167 to 0.820 ms while evaluator p99 went from 0.212 to 0.210 ms. This short sample identifies where to measure further.
- **Pass, diagnostic** — [Scheduler through writer](../../tests/integration/test_protection_latency_postgres.py#L118) committed 85/85 concurrent decisions. All twelve synthetic exits matched claims and sends. HTTP, child processes and market transport are excluded. The six samples per row make each p99 effectively the slowest observation. The boundary excludes broker acceptance and fill time.

| Simultaneous breaches | Tick to durable claim p99 | Tick to simulated venue p99 |
|---:|---:|---:|
| 1 | 41.397 ms | 198.577 ms |
| 3 | 64.042 ms | 457.946 ms |

[Earlier full session and double-speed replay](autonomy-engineering-review.md#stage-6j--full-session-and-peak-replay) both dropped work under the harness overlap policy. [One worker later consumed all 4,785 inputs](autonomy-engineering-review.md#stage-6n--one-hosted-worker-at-twice-the-recorded-peak). [Twenty SDK processes](2026-12-19-reliability-followup.md#capacity) still exceeded the timer budget. Repeat the [full qualification runs](autonomy-qualification.md) on the same candidate and host with the verified longest session and a reviewed 20-minute peak compressed to 600 seconds. Retain raw metrics and the peak hash. Require no dropped decisions, zero missed probes and the unchanged 10% limit.

## 6.1 · Action inventory

**Partial** means relevant prior examples exist. **Missing** means no matching supervised proof was established from the reviewed records. Neither qualifies a live action. [§5.5–5.7 and §5.41](../plans/2026-12-17-autonomous-master-plan.md) are the source for historical observations. The [13 proof rows](../../scripts/autonomy_qualification.py#L12) each need their own evidence.

| Action | Status | Evidence still needed |
|---|---|---|
| H1 two-leg index spread | Partial | Historical supervised exits and synthetic stop/time exits. Prove hedge-first entry and independent server exit, short flat before hedge release. |
| H1a single short and multi-short, separately | Missing | Eligible directional structures only. Backup creation [remains disabled](../../backend/options/protection/backup_stop.py#L56). Separate approved arm/read-back/disarm and trigger proofs per shape, exact short buy-backs, no orphan alerts or orders. No ATO dependency for H1. |
| H1b intentional uncovered | Missing | Only if explicitly requested and authorized. Verify quantity, independent server protection and buy-back. |
| H1c single-leg and hedged reductions, separately | Missing | Prove two units to one to flat, remaining protection, fills and fees for each shape. Partial-fill tests cannot qualify planned changes. |
| H2 scheduled CNC and ETF, separately | Partial | Earlier delivery trades have conflicting evidence of autonomous scheduling. Prove due purchase, carry, sell authority, settlement, attributable sale and costs for each. |
| H3 portfolio rebalance | Partial | One NIFTY 500 v3 Practice run on 21 December required a publication investigation. Verify real due rebalance, snapshot, target weights, whole shares, available funds and one allocation. |
| H4 MIS | Partial | Earlier supervised trades. Prove independent intraday exit before cutoff without conversion or overnight quantity. |
| H5 futures entry/exit and roll, separately | Missing | Verify multiplier and margin. Separately prove old contract flat and replacement within grant. |
| H6 MCX session exit | Missing | Confirm segment and delivery windows, alert-only limitations, watchdog and early time exit. |

### Separate proposals once eligible

1. **Delivery** — one scheduled, fully funded unit of one approved instrument, carry across sessions, then sell only that attributable unit when authorized. Qualify ETF separately from equity.
2. **Protected options** — one approved minimum-size directional spread, one cycle, server only. Confirm hedge before the short. Close short first on the approved stop or time exit by 15:10 IST. No re-entry or adjustment.
3. **Portfolio** — two approved instruments with bounded cash, frozen screen and weights, one allocation and a later genuine rebalance. Reconcile trades and retained cash against independent targets.

These are scopes for future review. Each requires cleared release gates, five consecutive clean market Practice sessions with shadow comparison and zero live writes on the same identity, an observed due execution, and missed-period replay where applicable. Reset after a material change or safety failure. Before each attempt present the exact account, setup, version, policy, date, instrument, side, size, loss exposure, fees, margin, entry and exit conditions, abort procedure and expiry to Krishna. Obtain separate approval. On uncertainty stop new risk, alert and preserve protection and reconciliation. Verify broker orders, fills, holdings, positions, charges, reservations and journal at close and next session. Standing authority requires another decision.

## Reproduction

Run from the repository root with only disposable PostgreSQL on 15433. The ownership, lifecycle and latency fixtures create scratch databases. Set `TEST_PG_PASSWORD` to the disposable fixture password. The short load command exited 1 on this sample. Two earlier attempts timed out and receive no credit. The sandboxed worker and exit selection timed out at 120 seconds before the loopback-enabled rerun passed. The full `test_hosted_live_phase2b_protection_postgres.py` timed out at 150 seconds, so only the three explicitly selected cases below count.

```sh
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:.
export DATABASE_URL=postgresql://postgres:${TEST_PG_PASSWORD:?}@127.0.0.1:15433/kite_test
export RECONCILIATION_PG_ADMIN=postgresql://postgres:${TEST_PG_PASSWORD:?}@127.0.0.1:15433/postgres
export HOSTED_FOUNDATION_PG_URL=postgresql://postgres:${TEST_PG_PASSWORD:?}@127.0.0.1:15433/kite_test
timeout 180 .venv/bin/python -m pytest tests/integration/test_option_run_owner_exit_postgres.py tests/integration/test_option_protection_ownership_postgres.py -q --tb=short --disable-warnings -x
timeout 75 .venv/bin/python -m pytest tests/options/test_staged_exit_backoff.py tests/options/test_backup_stop.py tests/ops/test_autonomy_qualification.py tests/sdk/test_worker_protection_runtime.py -q --tb=short --disable-warnings -o faulthandler_timeout=12 -x
PGTZ=UTC KITE_TEST_NTFY_LOOPBACK=1 timeout 180 .venv/bin/python -m pytest tests/ops/test_release_postgres.py tests/ops/test_watchdog.py tests/integration/test_hosted_supervisor_lifecycle_postgres.py tests/integration/test_session_decision_recovery_postgres.py -k 'restart or watchdog or release_' -q --tb=short --disable-warnings -x
SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=6 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 120 .venv/bin/python -m pytest -s -q tests/integration/test_setup_load_postgres.py --tb=short --disable-warnings --show-capture=no
PROTECTION_LATENCY_WITH_DECISIONS=1 PROTECTION_LATENCY_ROUNDS=2 HOSTED_SUPERVISOR_CONCURRENCY=3 timeout 120 .venv/bin/python -m pytest -q -s --tb=short --disable-warnings tests/integration/test_protection_latency_postgres.py
timeout 150 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -k 'cancelled_partial or concurrent_protection_triggers or closed_worker_run' -q --tb=short --disable-warnings --durations=3 -x
```

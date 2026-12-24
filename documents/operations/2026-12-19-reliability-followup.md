# Reliability follow-up · 19 December 2026

[Master §5.13](../plans/2026-12-17-autonomous-master-plan.md#reliability-checkpoint) · Local engineering after `9373094`. No production change, broker call, ledger repair, trading authority, deployment or practice credit.

## What is still open

**Reconciliation.** Both exceptions came from 16 December. The 19 December preflight archive showed all six leg balances zero across stored fills, with the matching projected orders terminal and clean. The contracts have a 22 December expiry. An active owner remained on each run. The two-leg run still showed `entered` with action `staging`. The four-leg run showed `exiting` with action `none`. Neither setup had its own projected positions. Rows on matching contracts belonged to other setups. See [earlier timestamps](2026-12-19-practice-investing-analytics.md#historical-reconciliation).

The reproducible bug was a report of settled protection despite the active owner. The worker flag can no longer override that evidence. Preserve both owners until current broker positions, open orders, fills and outstanding exit claims can be checked together. The archived evidence does not prove current flatness or why the old owners persisted.

**Worker isolation.** Host Bubblewrap checks passed. Inside the network-disabled Compose project, child UID 10002 reached the worker gateway and the separate UID test confirmed source and state permissions. Docker 29.3.0 with its default security settings denied the Bubblewrap 0.12.0 namespace preflight. The child had zero effective capabilities. No privileged mode or security exemptions were used. The test does not identify which host policy denied namespace creation. Live restart remains disabled. Require a successful `--check-isolation` and worker recovery drill under a supported host policy before enabling it.

**Upgrade and rollback.** A disposable project used cached `08422bf` API, gateway and runner images. The candidate reused those base dependencies and overlaid the committed `9373094` code and a freshly built local wheel. The test used a loopback HTTP stand-in, real gateway and runner images, no published ports, no production data volumes and no broker or supervisor credentials. Stopping the gateway made the worker check fail. Restart restored it. The old runner failed the new health command. Using a compatible check and rolling back both images restored all three health checks. The runner release now saves unexpanded Compose files and gateway configuration from the old image's revision when available. Verify the archive and matching image tags before a rollback. A full-stack working-order rollback remains unproven. Disposable PostgreSQL tests separately verified the grant fingerprint and exclusive writer handoff across compatible schema changes.

**SDK.** Old and candidate both reported 0.14.0. Only the new wheel had `ChildContext.ready_book` and `compare_replay`. The synthetic opening-range comparison ran under UID 10002 with 5 bps slippage and returned complete coverage. Rollback restored the old feature set. No release to a package registry. The project containers, temporary image tags and socket volume were removed and the disposable test database server was stopped.

## Capacity

| 36 s run | Commits | Tick to commit p99 | Protection p99, baseline → loaded | Wake lag p99, baseline → loaded | Evaluator p99, baseline → loaded |
|---|---:|---:|---:|---:|---:|
| Original | 905/905 | 51.392 ms | 0.356 → 0.820 ms | 0.168 → 0.719 ms | 0.185 → 0.199 ms |
| 20 SDK processes | 905/905 | 49.511 ms | 0.354 → 0.584 ms | 0.171 → 0.479 ms | 0.193 → 0.185 ms |

Both runs missed zero 10 ms probes and both failed the 10% protection p99 limit. Wake delay increased while the evaluation cost was similar. The separate process diagnostic uses pipes. It retains the two decision threads and protection probe in the same process and omits HTTP and the supervisor. Keep existing limits and the small paper scope. The diagnostic cannot qualify live capacity. The MCX and contract-specific NFO calendar checks remain open.

## Changes

- `backend/strategies/reconciliation_service.py` — Report active owners, action, run status, publication time and attribution counts.
- `tests/strategies/test_reconciliation.py` — Reproduce balanced fills and a misleading settled status with a different setup on the same contract.
- `tests/integration/test_hosted_live_phase2a_routes_postgres.py` — Stub the session day lookup so imports cannot retain fake trading hours.
- `tests/integration/test_hosted_live_phase2b_protection_postgres.py` — Use a test-local calendar cache for holiday and time exits.
- `tests/execution/reduction/test_schema_postgres.py` — Limit the parity check to the DDL from the migration under test.
- `frontend-next/tests/analytics-pages.test.tsx` — Match the idea default and the response fixture to the actual page.
- `tests/strategies/test_supervisor_process.py` — Check source, scratch and state access under a second UID with a traversable test root.
- `compose.supervisor.yml` — Label runner builds with their source revision.
- `scripts/release.sh` — Save matching Compose inputs for recovery when the label is available.
- `tests/ops/test_release.py` — Check the archived revision comes from the image.
- `tests/ops/test_supervisor_packaging.py` — Check the Compose revision label.
- `tests/integration/test_setup_load_postgres.py` — Add an optional 20-process diagnostic with unchanged limits.
- `tests/integration/setup_load_worker.py` — Drive stateful SDK decisions through local pipes.
- `documents/kite-algo-platform-reference.md` — Explain protection status and release evidence.
- `documents/plans/2026-12-17-autonomous-master-plan.md` — Record the latest gates in §5.13.
- `documents/operations/2026-12-19-reliability-followup.md` — Collect this evidence and the test commands.
- `sdk/python/README.md` — Clarify the meaning of a successful request and how to check the installed build.

## Checks

Runs overlap. Commands use the private disposable PostgreSQL 17 server on loopback port 15433, with no production credentials. The fixture failure at the old time-exit assertion reproduced with Phase 2A immediately before Phase 2B. The same pair passed after the fixture change, as did the early-close and late-special-session cases.

```sh
run_checks() {
  PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short "$@"
}

# 1,448 passed, 76 subtests passed, 1 root-only case skipped. Rechecked that case in the disposable runner below.
PGTZ=UTC A1_SCHEMA_PG_TEST=1 HOSTED_ISOLATION_TEST=1 HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks \
  tests/strategies/ \
  tests/execution/reduction/test_schema_postgres.py \
  tests/ops/test_supervisor_packaging.py \
  tests/ops/test_release.py \
  tests/ops/test_release_postgres.py \
  tests/sdk/test_worker_practice.py \
  tests/sdk/test_worker_practice_capture.py \
  tests/sdk/test_paper_strategy_examples.py \
  tests/sdk/test_screening.py --show-capture=no -rs --maxfail=4

# 32 passed including two live-settlement simulations on disposable PostgreSQL.
PGTZ=UTC RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks \
  tests/strategies/test_reconciliation.py \
  tests/integration/test_hosted_live_phase1_postgres.py -k 'reconciliation or live_settlement' --show-capture=no -rs -x

# 80 passed including the formerly failing order-dependent holiday case and the three schema checks.
(bash -n scripts/release.sh && PGTZ=UTC A1_SCHEMA_PG_TEST=1 HOSTED_ISOLATION_TEST=1 HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks \
  tests/ops/test_release.py \
  tests/ops/test_release_postgres.py \
  tests/ops/test_supervisor_packaging.py \
  tests/execution/reduction/test_schema_postgres.py \
  tests/strategies/test_reconciliation.py \
  tests/strategies/test_market_session.py 'tests/integration/test_hosted_live_phase2a_routes_postgres.py::test_mis_exit_through_worker_route_and_writer[strategy]' 'tests/integration/test_hosted_live_phase2b_protection_postgres.py::test_exitsv2_frozen_preview_triggers_live_staged_exit[time-iron_condor-entry7-leg_marks7-spots7-time_exit]' -rs --show-capture=no -x)

# 49 passed, 5 skipped. Covered by the combined, loopback and cross-UID runs. Shell syntax and SDK references passed.
(bash -n scripts/release.sh && .venv/bin/python scripts/check_worker_sdk_version_refs.py && PGTZ=UTC HOSTED_ISOLATION_TEST=1 SESSION_DECISION_PG_TEST=1 ACCOUNT_LOSS_PG_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks \
  tests/ops/test_release.py \
  tests/ops/test_release_postgres.py \
  tests/ops/test_supervisor_packaging.py \
  tests/ops/test_watchdog.py \
  tests/strategies/test_supervisor_process.py \
  tests/integration/test_session_decision_rollback_postgres.py \
  tests/integration/test_account_loss_modes_postgres.py \
  tests/api/test_protection_scheduler.py -rs --show-capture=no -x)

# 52 passed, 16 deselected. Includes loopback watchdog, restart and rollback.
PGTZ=UTC KITE_TEST_NTFY_LOOPBACK=1 HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks \
  tests/ops/test_release_postgres.py \
  tests/ops/test_watchdog.py \
  tests/integration/test_session_decision_recovery_postgres.py \
  tests/integration/test_hosted_supervisor_lifecycle_postgres.py -k 'restart or watchdog or release_' -rs --show-capture=no --maxfail=2

# 12 passed. ESLint gave two existing unused-symbol warnings (render and SUMMARY_FIXTURE), no errors.
(cd frontend-next && node --input-type=module -e 'import {startVitest} from "vitest/node"; const runner=await startVitest("test",process.argv.slice(1),{run:true,watch:false},{envDir:false}); await runner.close()' \
  tests/analytics-pages.test.tsx && npx --no-install eslint \
  tests/analytics-pages.test.tsx)

# One failed budget assertion, existing harness.
SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=36 SETUP_LOAD_REQUIRE_BUDGET=1 PGTZ=UTC RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks -s \
  tests/integration/test_setup_load_postgres.py

# One failed budget assertion, separate SDK diagnostic.
SETUP_LOAD_SDK_PROCESSES=1 SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=36 SETUP_LOAD_REQUIRE_BUDGET=1 PGTZ=UTC RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks -s \
  tests/integration/test_setup_load_postgres.py
```

The disposable runner used a private copy of the supervisor process tests and pytest dependencies under `/tmp/uidtest`. This initially failed at the private parent directory. After the fixture fix, three passed including cross-UID read, write and state checks. The following commands refer only to that isolated project, which has been torn down.

```sh
docker compose exec -T -e PYTHONPATH=/tmp/uidtest:/app -e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 runner python -m pytest -q /tmp/uidtest/test_uid.py -k 'child_identity_reads or child_crash_reports_exit_code or child_runs_in_its_own_session' --tb=short
docker compose exec -T -u 10002:10002 runner python -I -m kite_algo_worker.practice /tmp/recipes.py /tmp/opening.ndjson --compare /tmp/recipes.py --slippage-bps 5
docker compose exec -T runner python /app/supervisor_entrypoint.py --check-gateway
docker compose exec -T runner python /app/supervisor_entrypoint.py --check-isolation
```

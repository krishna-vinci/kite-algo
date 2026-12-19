# Practice, investing and analytics · 19 December 2026

[Master §5.12](../plans/2026-12-17-autonomous-master-plan.md#expansion-verification) · Local changes on `development` after `a890baf`. No rollout, account changes, new live permissions, qualifying market sessions or AI features.

## What changed

| Area | Local commit | Evidence and limits |
|---|---|---|
| Recovery and release | `6ba6ab5` | Verify a single writer, stable grants and worker relay isolation. Rehearsed release controls with stubs and migrated disposable schemas. The target stack still needs a namespace test, unhealthy-dependency drill and image rollback. Keep live restart off. |
| Options | `2d5f049` | Paper tests covered 3 → 2 → 1 → 0, cooldown and re-entry across workers, a roll followed by close, and a competing exit. One structure per worker. |
| Exit ownership | `d6a4b07`, `970ddf6`, `22811b2` | Recheck claims, working orders, quantity, contract, bracket siblings and published peer inventory. Tests include an option close/reopen that changed turnover with unchanged net. Missing or ambiguous worker evidence blocks submission. Stale publications and manual actions after the last read can still need reconciliation. |
| Fundamentals | `8e47930`, `023021d` | Deduplicate metric keys and check statement scope, freshness and failed refreshes. A symbol alias fallback still requires a verified source. No refresh was run. The 151 previously failed symbols, including six unresolved pages, still need verification. |
| G6 | `22f212a` | [Reproduce the synthetic demo](../../sdk/python/README.md#compare-two-versions-offline). Compare trusted source versions on the same observations. See the first divergence and retained fills and pending units. Unavailable observations stop the run. No live or historical fill guarantees. |
| G7 | `023021d` | [Set up monthly paper rotation](../../sdk/python/README.md#rotate-a-small-paper-portfolio-monthly). The example uses a fixed pool, ROCE above 15%, weekly momentum and two equal targets. It holds on incomplete evidence, too few qualifiers or ambiguous ownership. Illustrative thresholds only. No new funding settings. |
| G8 | `8f35f01` | Journal comparison and performance display recovery relative to drawdown and counts of excluded closures. Setup guidance and timeline warning filters use existing screens. No new execution controls. |

## Historical reconciliation

The local 19 December preflight archive showed two 16 December option runs with balanced run trades and active protection owners. Neither bound setup had a stored position projection. Same-contract projection rows on three coordinates belonged to different strategies from 15 December. For the exiting run, the publication at 06:13:24 UTC preceded the imported sales at 06:13:28 UTC and the last mirrored exit at 06:38:17 UTC. Timing alone does not establish the cause. This corrects the earlier assumption that the other strategies' rows were stale rows of these runs.

Keep both exceptions open. Reconcile broker trades and positions with the account owner before any live pilot. Do not infer flatness, retire protection or place a corrective trade from the archive alone.

## Capacity

`564d370` adds opt-in dispatch measurements. A 10-second trace committed 255/255. The p99 was 139.388 ms waiting in the decision queue, 31.094 ms in dispatch, 6.742 ms of dispatch-thread CPU and 8.425 ms inside driver calls. Percentiles are independent. Driver time includes waiting.

The uninstrumented 36-second run committed 905/905 decisions across 20 setups, with zero gaps or missed 10 ms probes. Tick-to-commit p95/p99 came to 46.019/54.138 ms. **The protection gate failed** at 0.834 ms loaded versus 0.355 ms baseline, above the allowed 0.391 ms. Wake lag rose from 0.165 to 0.724 ms while evaluator p99 moved from 0.192 to 0.181 ms. This points to timing contention in the shared-process harness. The data do not justify changing SQL, production concurrency or the 10% gate.

| Concurrent breaches | Samples | Tick to durable claim p99 | Tick to simulated venue p99 |
|---|---:|---:|---:|
| 1 | 12 | 32.974 ms | 130.534 ms |
| 3 | 12 | 89.137 ms | 425.526 ms |

The protection path committed 120/120 concurrent decisions. All 12 three-breach claims overlapped a decision. These small samples exercise the scheduler and writer with a simulated broker. Actual deployment latency and exchange fills remain unmeasured. Keep the H1 pilot limited to a single paper spread with a server exit by 15:10 IST. Contract-specific NFO hours and MCX remain unqualified.

## Exceptions

- `tests/integration/test_hosted_live_phase2b_protection_postgres.py:2670` triggered early in the iron-condor time-exit case when run after Phase 2A. The case passed with the remaining tests in a fresh process. Phase 2A temporarily substitutes session hours and the protection runtime imports the function directly. An import during that patch could retain the substitute. The cause is unconfirmed. Verify time exits in isolation before qualification.

- The affected-area run exposed test order dependence. The migration test left the shared scratch schema at revision 66. The new peer test then failed on missing `strategies.idea_id`. Restoring head in teardown made the pair pass in sequence.
- `tests/execution/reduction/test_schema_postgres.py:200` failed in `test_account_close_schema_unique_open_parent_and_schema_parity` with `TypeError: sqlalchemy.cyextension.immutabledict.immutabledict is not a sequence` at `exec_driver_sql(ddl)`. The schema and this test were unchanged.
- `frontend-next/tests/analytics-pages.test.tsx:213` expects `template` for “comparison: one row per strategy plus the account total, from the v3 endpoint”. The unchanged analytics page starts on `idea`. This is separate from the new metric and timeline tests.
- The distinct-UID test at `tests/strategies/test_supervisor_process.py:148` requires root. No privilege or isolation policy was changed.

## Verification commands

These runs overlap. Do not sum the counts. Commands below use zsh from the repository
root with a disposable PostgreSQL 17 instance on loopback port 15433. The journal
rerun used a separate empty database. `run_checks` expands the shared test prefix.
Frontend checks disable Vite environment-file loading.

```sh
run_checks() {
  PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short "$@"
}

# 32 passed. One UID-switch test requires root.
(bash -n scripts/release.sh && PGTZ=UTC HOSTED_ISOLATION_TEST=1 HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test SESSION_DECISION_PG_TEST=1 ACCOUNT_LOSS_PG_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks \
  tests/ops/test_release.py \
  tests/ops/test_release_postgres.py \
  tests/ops/test_supervisor_packaging.py \
  tests/strategies/test_supervisor_process.py \
  tests/integration/test_session_decision_rollback_postgres.py \
  tests/integration/test_account_loss_modes_postgres.py -rs)

# 34 restart cases passed.
HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test run_checks \
  tests/integration/test_session_decision_recovery_postgres.py \
  tests/integration/test_hosted_supervisor_lifecycle_postgres.py -k restart -x

# 7 paper cases passed.
PGTZ=UTC PAPER_EXEC_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks \
  tests/integration/test_paper_execution_postgres.py -k 'scale_out or ready_made_protection_closes' -x --show-capture=no

# 2,535 passed, 79 subtests passed, 4 skipped. One failed before the fixture correction.
PGTZ=UTC HOSTED_ISOLATION_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres A1_EXECUTOR_PG_TEST=1 run_checks \
  tests/strategies/ \
  tests/options/ \
  tests/execution/reduction/ \
  tests/broker_api/test_bracket_runtime.py \
  tests/api/test_algo_worker_api.py \
  tests/api/test_option_run_exit_api.py \
  tests/sdk/test_worker_practice.py \
  tests/sdk/test_worker_practice_capture.py \
  tests/sdk/test_paper_strategy_examples.py \
  tests/sdk/test_screening.py \
  tests/sdk/test_worker_sdk_fundamentals.py \
  tests/workflows/test_fundamentals_context.py \
  tests/screeners/ \
  tests/api/test_worker_screeners.py \
  tests/fundamentals/ -rs --maxfail=6 --show-capture=no

# 4 passed including the migration and peer regression in sequence. One unrelated parity failure.
PGTZ=UTC A1_EXECUTOR_PG_TEST=1 A1_SCHEMA_PG_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks \
  tests/execution/reduction/test_executor_postgres.py::test_position_conversion_migration_round_trip \
  tests/execution/reduction/test_executor_postgres.py::test_queued_strategy_reduction_cannot_sell_a_peers_last_unit \
  tests/execution/reduction/test_schema_postgres.py -rs --show-capture=no

# 320 passed and 11 subtests passed on the final writer code.
PGTZ=UTC A1_ADMISSION_PG_TEST=1 A1_EXECUTOR_PG_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks \
  tests/broker_api/orders/ \
  tests/broker_api/test_orders_routes.py \
  tests/broker_api/test_bracket_runtime.py \
  tests/api/test_algo_worker_api.py \
  tests/strategies/test_live_limit_orders.py \
  tests/strategies/test_mis_squareoff_harness.py --show-capture=no -rs --maxfail=3

# 86 passed, one early time-exit assertion failed in the combined process.
PGTZ=UTC A1_EXECUTOR_PG_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks \
  tests/execution/reduction/test_executor_postgres.py::test_position_conversion_migration_round_trip \
  tests/execution/reduction/test_executor_postgres.py::test_queued_strategy_reduction_cannot_sell_a_peers_last_unit \
  tests/integration/test_hosted_live_phase2a_routes_postgres.py \
  tests/integration/test_hosted_live_phase2b_protection_postgres.py \
  tests/options/test_staged_exit_backoff.py -rs --show-capture=no -x

# 50 passed in a fresh process including the failed time case and remaining checks.
PGTZ=UTC A1_EXECUTOR_PG_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks \
  tests/integration/test_hosted_live_phase2b_protection_postgres.py \
  tests/options/test_staged_exit_backoff.py -k 'rupee-cap or rejected_ato_child_after_restart or staged_exit_backoff or (frozen_preview and time_exit)' -rs --show-capture=no

# 368 passed. The 9 legacy database cases were run separately.
PGTZ=UTC ATTRIBUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test ALERTS_TEST_DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test run_checks \
  tests/journaling/ \
  tests/api/test_strategy_journal_v3.py \
  tests/platform/test_strategy_ideas.py \
  tests/fundamentals/ \
  tests/workflows/test_fundamentals_context.py \
  tests/screeners/ \
  tests/api/test_worker_screeners.py \
  tests/sdk/test_paper_strategy_examples.py \
  tests/sdk/test_screening.py \
  tests/integration/test_screener_postgres.py -rs --maxfail=4

# 9 passed in a separate migrated disposable database.
(PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test_journal_g8 .venv/bin/python -c 'from alembic import command; from alembic.config import Config; command.upgrade(Config("backend/alembic.ini"),"head")' && TEST_DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test_journal_g8 run_checks \
  tests/journaling/test_v2_db_integration.py -x)

# Three synthetic scan checks passed using the parser's metric key.
PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test_journal_g8 .venv/bin/python - <<'PY'
import json, os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pandas as pd
import psycopg2
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fundamentals import ingestion as ing
from backend.workflows.fundamentals_context import FundamentalsLoader
from backend.workflows.parser import parse_workflow_dict
url=os.environ["DATABASE_URL"]
assert url=="postgresql://postgres:testonly@127.0.0.1:15433/kite_test_journal_g8"
ing.get_db_connection=lambda: psycopg2.connect(url)
now=datetime.now(timezone.utc)
stamp=(now-timedelta(minutes=10)).isoformat()
row=dict(period_end="2026-03-31", metric_key="roce %", metric_name="ROCE %", numeric_value=21., value_text="21%")
ing._upsert_symbol("FAKEG7","consolidated",{"ratios":pd.DataFrame([row]*120)},stamp)
doc=parse_workflow_dict(json.loads(Path("examples/hosted_platform/autonomy/monthly_rotation.scan.json").read_text()))
scan=FundamentalsLoader(sessionmaker(create_engine(url))).for_scan(doc,now)
for state,scope,ok in (("success","consolidated/",True),("failed","consolidated/",False),("unchanged","",False)):
    ing._write_symbol_state("FAKEG7","consolidated",status=state,fetched_at=stamp,etag=None,last_modified=None,fingerprint=None,source_url="https://example.test/company/FAKEG7/"+scope,error=None)
    result=scan("NSE:FAKEG7")
    print(state,scope,result)
    if ok:
        assert result["fundamentals.latest_roce_pct"]==21
    else:
        assert result is None
PY

# 49 passed, one existing failure. The shell stopped at Vitest.
(cd frontend-next && node --input-type=module -e 'import {startVitest} from "vitest/node"; const runner=await startVitest("test",process.argv.slice(1),{run:true,watch:false},{envDir:false}); await runner.close()' features/journal/lib/comparison.test.ts features/strategies/components/{timeline-feed,hosted-strategy-detail-page}.test.tsx tests/journal-v2-pages.test.tsx \
  tests/analytics-pages.test.tsx && npx --no-install eslint features/journal/components/comparison-table.tsx features/journal/components/performance-view.tsx features/journal/lib/comparison.test.ts features/journal/lib/comparison.ts features/strategies/components/hosted-setup-guide.tsx features/strategies/components/timeline-feed.tsx lib/journal/v3.ts features/strategies/components/timeline-feed.test.tsx && npx --no-install tsc --noEmit --incremental false)

# 38 passed. ESLint and TypeScript passed.
(cd frontend-next && node --input-type=module -e 'import {startVitest} from "vitest/node"; const runner=await startVitest("test",process.argv.slice(1),{run:true,watch:false},{envDir:false}); await runner.close()' features/journal/lib/comparison.test.ts features/strategies/components/{timeline-feed,hosted-strategy-detail-page}.test.tsx tests/journal-v2-pages.test.tsx && npx --no-install eslint features/journal/components/comparison-table.tsx features/journal/components/performance-view.tsx features/journal/lib/comparison.test.ts features/journal/lib/comparison.ts features/strategies/components/hosted-setup-guide.tsx features/strategies/components/timeline-feed.tsx lib/journal/v3.ts features/strategies/components/timeline-feed.test.tsx && npx --no-install tsc --noEmit --incremental false)

# Synthetic walkthrough passed. The final worker interruption intentionally returned 1.
(export PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated; demo=$(mktemp -d); src=examples/hosted_platform/autonomy/recipes.py; .venv/bin/python -m examples.hosted_platform.autonomy.demo opening_range --record "$demo/opening.ndjson" && .venv/bin/python -m kite_algo_worker.practice "$src" "$demo/opening.ndjson" --compare "$src" --slippage-bps 5 > "$demo/compare" && (.venv/bin/python -m kite_algo_worker.practice "$src" "$demo/opening.ndjson" --fault worker --at 2 > "$demo/worker"; test $? -eq 1) && head -c350 "$demo/worker")

# 10 seconds with diagnostic tracing. One functional pass.
SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=10 SETUP_LOAD_TRACE=1 PGTZ=UTC RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks -s \
  tests/integration/test_setup_load_postgres.py

# 36 seconds without tracing, followed by the protection path. Inspect both statuses.
(SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=36 SETUP_LOAD_REQUIRE_BUDGET=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks -s \
  tests/integration/test_setup_load_postgres.py; LOAD=$?; PROTECTION_LATENCY_WITH_DECISIONS=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres run_checks -s \
  tests/integration/test_protection_latency_postgres.py; echo "mixed_status=$LOAD protection_status=$?")
```

## Changed files

- `.gitignore` — Track the shared release SQL.
- `scripts/release.sh` — Check grant and writer continuity before resuming.
- `scripts/release_authority.sql` — Count the writer advisory lock and fingerprint grant rows.
- `compose.supervisor.yml` — Document the standalone isolation probe.
- `supervisor_entrypoint.py` — Check unprivileged worker-to-gateway connectivity.
- `backend/strategies/supervisor_isolation.py` — Probe the gateway through the isolated relay.
- `tests/ops/test_release.py` — Exercise release ordering and failures.
- `tests/ops/test_release_postgres.py` — Verify the release queries against scratch PostgreSQL.
- `tests/ops/test_supervisor_packaging.py` — Check supervisor packaging and isolation.
- `examples/hosted_platform/options_scale_out.py` — Demonstrate cooldown, re-entry and an expiry roll.
- `tests/integration/test_paper_execution_postgres.py` — Test the paper lifecycle across workers.
- `tests/support/ready_made_chain.py` — Provide the simulated option chain for roll tests.
- `tests/strategies/test_hosted_option_example.py` — Check example intent and protection behavior.
- `backend/options/protection/staged_exit.py` — Fence queued staged exits with option turnover evidence.
- `tests/options/test_staged_exit_backoff.py` — Exercise manual closure and replacement.
- `fundamentals/features.py` — Keep summary metrics available and undated table columns separate.
- `fundamentals/ingestion.py` — Collapse duplicate metric keys and derive features from the current page.
- `fundamentals/screener_client.py` — Validate issuer and statement scope for series fallbacks.
- `fundamentals/screener_parser.py` — Reject ambiguous company codes and preserve internal plus signs.
- `backend/app/schedulers.py` — Surface incomplete fundamentals syncs.
- `tests/fundamentals/test_fundamentals_features.py` — Check feature selection.
- `tests/fundamentals/test_fundamentals_ingestion.py` — Check collisions and refresh behavior.
- `tests/fundamentals/test_fundamentals_scheduler.py` — Check scheduled failure reporting.
- `tests/fundamentals/test_screener_client.py` — Check the statement scope and series fallbacks.
- `tests/fundamentals/test_screener_parser.py` — Check issuer and metric parsing.
- `sdk/python/kite_algo_worker/practice.py` — Add offline comparison and fault simulation.
- `sdk/python/kite_algo_worker/practice_session_replay.py` — Bind session replay to supported observations.
- `tests/sdk/test_worker_practice.py` — Check comparison, interruption and execution assumptions.
- `tests/sdk/test_worker_practice_capture.py` — Check capture provenance and limits.
- `backend/workflows/fundamentals_context.py` — Bound scan-time data age and require statement provenance.
- `backend/screeners/scheduler.py` — Use scan-time evidence for scheduled scans.
- `backend/api/routers/worker_screeners.py` — Use the same lookup for worker scans.
- `tests/workflows/test_fundamentals_context.py` — Test fresh, failed, stale and mismatched sources.
- `backend/screeners/runner.py` — Bind the complete input membership to the scan.
- `backend/workflows/universes.py` — Publish the workflow revision and input digest.
- `examples/hosted_platform/autonomy/monthly_rotation.py` — Show the monthly paper CNC rotation.
- `examples/hosted_platform/autonomy/monthly_rotation.scan.json` — Define the quality and weekly rank scan.
- `examples/hosted_platform/autonomy/monthly_rotation.schema.json` — Require a pinned workflow revision.
- `tests/screeners/test_runner.py` — Check complete membership evidence.
- `tests/screeners/test_universe_screener_kind.py` — Verify published scan provenance.
- `tests/sdk/test_paper_strategy_examples.py` — Exercise rebalance and hold conditions.
- `backend/journaling/strategy_analytics.py` — Compute closed-trade recovery and exclusions.
- `tests/journaling/test_strategy_journal_v3.py` — Check ratios and excluded closures.
- `frontend-next/features/journal/components/comparison-table.tsx` — Display recovery and coverage in comparisons.
- `frontend-next/features/journal/components/performance-view.tsx` — Display recovery and coverage for performance.
- `frontend-next/features/journal/lib/comparison.test.ts` — Check comparison metrics.
- `frontend-next/features/journal/lib/comparison.ts` — Map comparison fields.
- `frontend-next/features/strategies/components/hosted-setup-guide.tsx` — Explain practice and troubleshooting.
- `frontend-next/features/strategies/components/timeline-feed.tsx` — Filter warnings without hiding the full timeline by default.
- `frontend-next/lib/journal/v3.ts` — Type the journal additions.
- `frontend-next/features/strategies/components/timeline-feed.test.tsx` — Test timeline scope and filtering.
- `backend/api/routers/worker_execution.py` — Classify worker reductions and recheck the attributed book.
- `backend/api/routers/worker_shared.py` — Distinguish unavailable positions from an empty book.
- `backend/app/background.py` — Connect bracket checks to the writer.
- `backend/broker_api/orders/admission.py` — Revalidate competing claims and verified bracket siblings.
- `backend/broker_api/orders/bracket_runtime.py` — Recheck sibling state and ownership.
- `backend/broker_api/orders/exit_preflight.py` — Validate quantities, order evidence and peer inventory.
- `backend/broker_api/orders/service.py` — Recheck the exact pending claim.
- `backend/execution/reduction/executor.py` — Preserve peers and option turnover through queueing.
- `backend/execution/reduction/positions.py` — Read published peer inventory.
- `backend/execution/reduction/sizing.py` — Carry the option turnover evidence.
- `backend/strategies/live_adapter.py` — Recheck hosted intraday and futures exits.
- `backend/strategies/mis_squareoff.py` — Reserve peer inventory during square-off.
- `tests/api/test_algo_worker_api.py` — Test ambiguous and excessive worker reductions.
- `tests/broker_api/orders/test_admission_postgres.py` — Test claims, competing orders and bracket pairing.
- `tests/broker_api/test_bracket_runtime.py` — Test cancellation, sibling fills and manual closure.
- `tests/execution/reduction/test_executor_postgres.py` — Test peer inventory and restore the shared fixture schema.
- `tests/integration/test_hosted_live_phase2a_routes_postgres.py` — Test a working manual order through the worker route.
- `tests/integration/test_setup_load_postgres.py` — Add opt-in CPU, wall and driver measurements.
- `sdk/python/README.md` — Document the replay and monthly walkthroughs.
- `documents/plans/2026-12-17-autonomous-master-plan.md` — Record acceptance criteria and the latest checkpoint.
- `documents/kite-algo-platform-reference.md` — Document behavior and limits.
- `documents/operations/2026-12-19-practice-investing-analytics.md` — Record checks, failures and open decisions.

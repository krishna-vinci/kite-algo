# Platform essentials verification · 19 December 2026

[Master §5.10](../plans/2026-12-17-autonomous-master-plan.md#essentials-verification) · Local branch `development` from `547dc9f`. No deployment, market practice credit, real orders or new permissions.

## What the owner can try in paper

1. Run [monthly ETF](../../examples/hosted_platform/autonomy/monthly_etf.py) as an NSE session with `units_per_month`. Run [protected spread](../../examples/hosted_platform/autonomy/h1_paper_spread.py) as a finite job with `enter_above`. The two files shrank by 42 and 29 lines respectively. Unknown ownership, pending work and an expired entry window are reasons to wait. A request receipt alone cannot establish a fill.
2. Publish [the saved strength and volume scan](../../sdk/python/examples/ranked_scan.py) once. Read its resolved universe with `read_scan`. The empty tuple means zero matches. `None` means the strategy lacks usable evidence. No refresh or trade occurs on read. The sample ranks daily returns and filters on positive returns between the previous two completed weeks and unusual volume. It has no historical IV feed.
3. [Compare a hedged straddle and hedged strangles](../../examples/hosted_platform/options_compare.py) without placing orders. Check the actual legs, signed premium, displayed depth and theoretical sensitivity. Instantaneous spot and IV scenarios exclude decay, charges and slippage. The worst sampled outcome cannot bound the total risk.
4. Use a dedicated paper setup for [three-lot scale-out](../../examples/hosted_platform/options_scale_out.py). One worker may manage one structure. Confirm both legs at 3 → 2 → 1 → 0. A pre-reduction expiry roll changes the contracts, so the example closes the rolled position together at the last target. Roll estimates use paper rates. Profit stages, rolls and subsequent signals require a worker. The server retains loss, trailing and clock protection independently. A later worker needs confirmed closure, the configured cooldown, an eligible new crossing and remaining entries.
5. Inspect the existing execution card and Money panel. Cost data can be actual, estimated or unknown. Margin reflects the reservation sample when fresh. The panel groups long and short quantities by underlying, exchange, product and unit. Incompatible books and missing observations stay unavailable.

## What the tests establish

| Area | Result | Limit |
|---|---|---|
| Settlement | A stale projection, conflicting fill attribution or active protection on an apparently flat book prevents a clean settlement verdict. | Does not repair historical runs or prove broker flatness. Reconcile both rollout discrepancies before any pilot. |
| Recovery | The ETF and spread milestone recovered original work in simulation. Checked interruption, decision recovery, pending claims and late fills. | Shared-UID host fixture only. Distinct-UID isolation and the Compose namespace denial remain unresolved. Keep live restart disabled. |
| Release | Script stubs cover ordered startup and refusals. The idle query ran read-only on the migrated test schema and returned zero. A synthetic HTTP receiver exercised watchdog delivery. | No real upgrade, downgrade, deployment, or proof of delivery to an owner's device. Verify one writer, exits, grants and rollback on an isolated matching stack. |
| Greeks | Tests cover signed quantities, current-leg fills, pinned tokens, stale and future data, and independent protection. | Tokenless legacy positions still use symbols. Corrupt nonnumeric quantities may still interrupt legacy price and exit parsing. |
| Execution | A queued reduction sent nothing after a simulated manual close. At the example depth MARKET filled 10/10 and the bounded LIMIT filled 2/10. | No repricing or order-default change. Selected races cannot prove every writer path or every conflicting entry. |
| Calendar | Existing session checks and early close cases exercised. | Keep H1 at 15:10 IST or earlier. Contract-specific late NFO hours and MCX coverage remain open. |

## Capacity decision

**The 20-setup gate failed.** In 36 seconds all 905 decisions committed with zero gaps and zero probes missing 10 ms. Tick-to-commit p99 was 33.822 ms. Protection probe p99 rose from 0.383 ms to 0.978 ms, above the unchanged 1.1× limit of 0.4213 ms. Wake delay p99 rose from 0.193 to 0.875 ms and evaluator p99 from 0.201 to 0.225 ms. These percentiles cannot be added or used to assign causality. Trace scheduling and database waits under representative configured concurrency before tuning.

The separate protection-path test passed with 115/115 background decisions. Its small samples measure simulated handoff only. They do not clear the mixed-load gate or establish broker latency.

| Concurrent breaches | Samples | Tick to claim p99 | Tick to fake venue p99 |
|---|---:|---:|---:|
| 1 | 12 | 46.052 ms | 135.407 ms |
| 3 | 12 | 41.097 ms | 390.378 ms |

## Reproduction

Commands below ran from the checkout using synthetic inputs and disposable PostgreSQL 17 on loopback only. The private cluster was stopped after verification. Individual runs overlap. Do not add counts. Earlier runs exposed a missing example fixture identity, unsupported PostgreSQL 15 functions, an empty test schema and timezone-sensitive journal assertions. The fixture was corrected, the test schema migrated and UTC used for timestamp comparisons. No production database or schema was used.

### Affected backend areas · 2,226 passed, 82 subtests passed, one root-only UID test skipped

```sh
KITE_TEST_NTFY_LOOPBACK=1 HOSTED_ISOLATION_TEST=1 PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short  tests/strategies/ tests/options/ tests/screeners/ tests/sdk/test_hosted_bootstrap.py tests/sdk/test_session_decisions.py tests/sdk/test_paper_strategy_examples.py tests/sdk/test_cadence.py tests/sdk/test_worker_sdk_options_market.py tests/sdk/test_screening.py tests/sdk/test_events.py tests/sdk/test_worker_protection_runtime.py tests/workflows/test_universes.py tests/api/test_protection_scheduler.py tests/api/test_worker_screeners.py tests/platform/test_owner_views.py --maxfail=10 tests/ops/test_release.py tests/ops/test_watchdog.py tests/ops/test_supervisor_packaging.py tests/api/test_strategy_option_runs_api.py tests/api/test_option_run_exit_api.py tests/workflows/test_universes.py tests/broker_api/orders/test_writer.py tests/execution/reduction/test_sizing.py tests/execution/reduction/test_positions.py -rs
```

### Owner views and frontend · 33 passed, lint and type check passed

```sh
(cd frontend-next && node --input-type=module -e 'import {startVitest} from "vitest/node"; const runner=await startVitest("test",process.argv.slice(1),{run:true,watch:false},{envDir:false}); await runner.close()' features/strategies/components/{hosted-authorization-panel,hosted-strategy-detail-page,execution-diagnostics-card}.test.tsx && npx --no-install eslint features/strategies/components/{execution-diagnostics-card,execution-diagnostics-card.test,hosted-authorization-panel,hosted-authorization-panel.test,hosted-strategy-detail-page}.tsx lib/owner/strategies-v2.ts lib/hosted-strategies/types.ts && npx --no-install tsc --noEmit --incremental false)
```

### Ownership, costs and limit races · 27 passed. Selected staged protection and roll tests · 10 passed, 110 deselected

```sh
RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short tests/integration/test_execution_diagnostics_postgres.py tests/integration/test_live_limit_races_postgres.py tests/integration/test_option_protection_ownership_postgres.py -x
RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short tests/integration/test_hosted_live_phase1_postgres.py tests/integration/test_hosted_live_phase2b_protection_postgres.py tests/integration/test_live_options_c1_2_postgres.py -k 'three_unit_scale_out or live_roll_partial_acquisition or protective_exit_restart or closed_worker_run or durable_trailing_peak or concurrent_protection_triggers or option_structure_protection_exit_executes_short_first or live_settlement'
```

### Milestone and reconciliation barrier · 7 passed, one attribution suite skipped without its URL. Explicit UTC attribution rerun · 38 passed

```sh
PGTZ=UTC RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short  tests/integration/test_autonomy_milestone_postgres.py tests/integration/test_durable_strategy_attribution_postgres.py tests/integration/test_reconciliation_barrier_toctou_postgres.py
PGTZ=UTC ATTRIBUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short tests/integration/test_durable_strategy_attribution_postgres.py
```

### Screeners against the migrated disposable database · 23 passed

```sh
(export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. PGTZ=UTC DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test ALERTS_TEST_DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test; .venv/bin/python -c 'from alembic import command; from alembic.config import Config; command.upgrade(Config("backend/alembic.ini"),"head")' && .venv/bin/python -m pytest -q --disable-warnings --tb=short tests/integration/test_screener_postgres.py tests/integration/test_screener_candle_warming_postgres.py)
```

### Final targeted rerun · shell syntax passed, 365 tests and 3 subtests passed

```sh
(bash -n scripts/release.sh && PGTZ=UTC ALERTS_TEST_DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short tests/screeners/ tests/workflows/test_universes.py tests/sdk/test_screening.py tests/ops/test_release.py tests/api/test_worker_screeners.py tests/integration/test_screener_postgres.py tests/integration/test_screener_candle_warming_postgres.py tests/integration/test_execution_diagnostics_postgres.py tests/options/test_options_market_greeks.py tests/options/test_options_protection_evaluator.py tests/options/test_options_resource_behavior.py tests/options/test_staged_exit_backoff.py tests/sdk/test_worker_protection_runtime.py tests/options/test_ready_made_builder.py tests/api/test_strategy_option_runs_api.py tests/options/test_options_protection_routes.py tests/api/test_option_run_exit_api.py -rs)
```

### Release preflight SQL only · zero active items

```sh
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -c 'from pathlib import Path; import psycopg2; query = Path("scripts/release.sh").read_text().split("active=$(psql_ro \"")[1].split("\")")[0]; c = psycopg2.connect("postgresql://postgres:testonly@127.0.0.1:15433/kite_test", options="-c default_transaction_read_only=on"); cur=c.cursor(); cur.execute(query); print(cur.fetchone())'
```

### Mixed load · one failed. Separate protection path · one passed

```sh
(SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=36 SETUP_LOAD_REQUIRE_BUDGET=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short  -s tests/integration/test_setup_load_postgres.py; LOAD=$?; PROTECTION_LATENCY_WITH_DECISIONS=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short  -s tests/integration/test_protection_latency_postgres.py; echo "mixed_status=$LOAD protection_status=$?")
```

### Additional focused worker runs

The workers ran these with the same disposable server and disabled dotenv loading. The snippets show their test selectors. The first two runs passed 37 and 4 tests. The reduction checks passed 22 and 3 tests with overlap. The last Greek and protection pass covered 219 tests and 3 subtests and is included in the final targeted rerun above.

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated
HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/postgres .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py tests/integration/test_session_decision_recovery_postgres.py -q -k 'session_restart or restart_resolves or orphan_recovery or supervisor_closes_orphan' -x --tb=short
PGTZ=UTC SESSION_DECISION_PG_TEST=1 PLATFORM_TELEMETRY_PG_TEST=1 .venv/bin/python -m pytest tests/integration/test_session_decisions_postgres.py tests/integration/test_platform_telemetry_postgres.py -q --tb=short --show-capture=no
A1_ADMISSION_PG_TEST=1 A1_EXECUTOR_PG_TEST=1 .venv/bin/python -m pytest tests/broker_api/orders/test_admission_postgres.py tests/execution/reduction/test_executor_postgres.py -k 'unknown_and_unaccounted_claims or two_reductions or existing_exit_checks or bracket_stop_waits or queue_head or coordinate_working or flatten_and_hosted_claim or executor_leaves_working_protection or strategy_book_is_republished or (owner_flatten_cnc_delivery and (mixed or open_sell))' -q -x --tb=short
A1_EXECUTOR_PG_TEST=1 .venv/bin/python -m pytest tests/execution/reduction/test_executor_postgres.py -k 'manual_mis_close or queue_head_resizes' -q -x --tb=short
.venv/bin/python -m pytest tests/options/test_options_market_greeks.py tests/options/test_options_protection_evaluator.py tests/options/test_options_resource_behavior.py tests/options/test_staged_exit_backoff.py tests/sdk/test_worker_protection_runtime.py tests/options/test_ready_made_builder.py tests/api/test_strategy_option_runs_api.py tests/options/test_options_protection_routes.py tests/api/test_option_run_exit_api.py -q -x --tb=short
```

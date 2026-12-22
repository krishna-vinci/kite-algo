# Practice and strategy reporting release · 22 December 2026

The [master plan](../plans/2026-12-17-autonomous-master-plan.md#overall-checklist) owns scope and progress. This is the verification record for the code through `da5eb67`. The five preceding commits from `b99932a` to `c3581c0` capture earlier deployments documented in §5.35–42. No new real-money authorization.

## Evidence and limits

- **Practice** — The ten-share test reproduced an empty projected book before the fix. Without a manual rebuild, the first owner read and journal for a hosted portfolio agree on 15 simulated holdings, three shares each, costs and quantities. The test issued the request after a clean worker release. An outstanding approval at release still blocks continuation. No authorization guard was relaxed.
- **Portfolio** — 54 comparisons against v3 at `c3581c0` across three budgets, three prices and six allocation or overlap transitions produced the same proposals and next states. Reports use decision-time estimates. Requests, confirmed fills and unresolved quantities come separately from recorded CNC steps. No reliable step fees are available. The existing hosted version remains unchanged.
- **Ownership** — A read-only check of seven nonzero NFO NRML rows across four setups found two terminal, independently attributed fills per row. All seven net to zero by setup. No orphan fill, conflicting order attribution or token mismatch appeared on the examined contracts. Five exit IDs also match the option ledger. Two exits have no matching explicit order/trade pair there. All linked structures are marked exited. The cached account rows did not supply a fresh net. Treat the seven positions as stale relative to recorded fills. Require independent broker confirmation and scoped permission before any correction. No broker access or repairs. The private SQL, full IDs and per-setup results remain under `_local/phase-20261222/`.
- **Capacity and recovery** — See [action inventory and commands](2026-12-22-safety-evidence.md). 221 checks and three subtests passed. The 20-setup timer check failed. Do not grant live autonomy or expand capacity on this evidence. See also [research and journal](2026-12-22-assistant-pilot.md).

## Focused validation

Counts are per invocation. Reruns overlap. The database in these commands was a disposable local PostgreSQL 16 instance, removed after validation. Substitute its ephemeral test password for `TEST_PG_PASSWORD`. No production URL is used.

```sh
export PYTHON_DOTENV_DISABLED=1
export DATABASE_URL=postgresql://postgres:${TEST_PG_PASSWORD:?}@127.0.0.1:15433/kite_test
.venv/bin/python -m alembic -c backend/alembic.ini upgrade head
# 71, 3, 10 and 13 passed respectively, including reruns for the extended gap repair
.venv/bin/python -m pytest tests/broker_api/test_exchange_calendar.py tests/broker_api/test_nse_calendar_source.py tests/broker_api/test_daily_candle_finalization.py tests/app/test_index_refresh.py tests/broker_api/test_index_ingestion.py tests/assistant/test_candles.py -q -x --tb=short
.venv/bin/python -m pytest tests/api/test_algo_worker_api.py -k worker_market_calendar -q -x --tb=short
ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest tests/integration/test_index_ingestion_postgres.py tests/integration/test_assistant_candles_postgres.py -q -x --tb=short
ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest tests/integration/test_assistant_candles_postgres.py tests/broker_api/test_daily_candle_finalization.py tests/assistant/test_candles.py -q -x --tb=short
# 1,420 passed, 2 skipped and 76 subtests passed
.venv/bin/python -m pytest tests/strategies/ tests/paper_runtime/ tests/algo_runtime/test_paper_executor.py tests/algo_runtime/test_paper_market_engine.py tests/api/test_strategy_owner_and_binding.py::OwnerStrategyApiTests::test_positions_read_and_rebuild_are_owner_scoped -q --tb=short
# 14 passed, then 4 passed after the charge metadata change
PAPER_EXEC_PG_URL=$DATABASE_URL .venv/bin/python -m pytest tests/integration/test_paper_execution_postgres.py -q --tb=short -k 'portfolio_worker_exits or rejected_paper_order or publication_failure_and_delayed or end_to_end_proposal or invested_cnc or interval_buys_and_sells or capacity_after_consumption or concurrent_execute or refusal_of_a_second_execution or settled_assessment' --show-capture=no
PAPER_EXEC_PG_URL=$DATABASE_URL .venv/bin/python -m pytest tests/integration/test_paper_execution_postgres.py -q -x --tb=short -k 'publication_failure_and_delayed or portfolio_worker_exits or interval_buys_and_sells' --show-capture=no
unset DATABASE_URL
# 271 passed, 1 skipped. SDK subset rerun 100 passed, 1 skipped. Report PG passed 1.
.venv/bin/python -m pytest tests/sdk/test_worker_sdk.py tests/sdk/test_hosted_bootstrap.py tests/sdk/test_worker_sdk_transport_parity.py tests/api/test_algo_worker_api.py -q -x --tb=short --disable-warnings
.venv/bin/python -m pytest tests/sdk/test_worker_sdk.py tests/sdk/test_hosted_bootstrap.py tests/sdk/test_worker_sdk_transport_parity.py -q -x --tb=short --disable-warnings
SESSION_DECISION_PG_TEST=1 .venv/bin/python -m pytest tests/integration/test_strategy_reports_postgres.py -q -x --tb=short --disable-warnings
# 14, 9, 1 plus 6 subtests, 2 and 56 passed respectively
.venv/bin/python -m pytest tests/strategies/test_nifty500_dual_engine.py -q -x --tb=short
.venv/bin/python -m pytest tests/sdk/test_cadence.py -q -x -k 'investment_catch_up or catch_up_only or clock_skips' --tb=short
.venv/bin/python -m pytest tests/strategies/test_live_submission_store.py -q -x -k each_gate_refuses_by_name --tb=short
.venv/bin/python -m pytest tests/strategies/test_live_submission_store.py -q -x -k dead_funding_leg --tb=short
.venv/bin/python -m pytest tests/platform/test_owner_views.py tests/api/test_strategies_api.py -q -x --tb=short
# Research and journal 14, 2, 31 and 5 passed respectively
ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest tests/integration/test_assistant_{workflows,memory,specialists}_postgres.py -q -x
ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest tests/integration/test_assistant_journal_postgres.py -q -x
timeout 60 .venv/bin/python -m pytest tests/assistant/test_{journal_review,nifty_report,newsy,research,workflow_schedule,recipes,specialists,observations}.py -q -x
ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest tests/integration/test_assistant_journal_postgres.py::test_daily_review_counts_once_per_proposal_and_scopes_execution tests/assistant/test_journal_review.py -q -x
.venv/bin/ruff check backend/assistant/journal_review.py tests/integration/test_assistant_journal_postgres.py
# 35 passed, ESLint and TypeScript passed
cd frontend-next
npx vitest run features/strategies/components/{strategy-reports,options-overview,hosted-strategy-detail-page}.test.tsx
npx eslint features/strategies/components/{strategy-reports,options-overview,hosted-strategy-detail-page}{,.test}.tsx features/strategies/components/strategy-overview-tab.tsx lib/owner/{types,strategies-v2}.ts
npx tsc --noEmit
```

A first Vitest run timed out when a reset mock was returned from a hook. ESLint rejected reading the clock during render. Both were fixed. Local asyncio and PostgreSQL sandbox stalls were rerun with loopback available. The full frontend build reported 17 npm advisories including two critical. The production-only install reported zero in the first build. The middleware deprecation warning remains. No lockfile or dependency upgrades were made.

## Changed files

Includes the five earlier release groups committed today.

- `README.md` — Link author guide.
- `backend/api/routers/platform.py` — Expose reports.
- `backend/api/routers/strategies.py` — Return pending positions.
- `backend/api/routers/worker_protection.py` — Authorize and save notes.
- `backend/api/schemas/strategies.py` — Add protection snapshot.
- `backend/api/services/market_data.py` — Preserve quote timestamps.
- `backend/app/schedulers.py` — Schedule refresh.
- `backend/assistant/journal_review.py` — Count proposal exceptions.
- `backend/broker_api/instruments/catalog.py` — Recover index identities.
- `backend/broker_api/market/daily_candle_finalization.py` — Limit close corrections.
- `backend/broker_api/market/exchange_calendar.py` — Apply IST rollover.
- `backend/broker_api/market/index_history.py` — Repair across baskets.
- `backend/paper_runtime/repository.py` — Invalidate on fill.
- `backend/paper_runtime/service.py` — Settle remaining units.
- `backend/platform/owner_views.py` — Mark pending holdings.
- `backend/platform/strategy_overview.py` — Scope protection checks.
- `backend/platform/strategy_reports.py` — Read notes and execution steps.
- `backend/strategies/attribution.py` — Serialize publication.
- `backend/strategies/compiler/base.py` — Batch lookups.
- `backend/strategies/compiler/target_weights.py` — Batch portfolio compilation.
- `backend/strategies/execution.py` — Publish after fills.
- `backend/strategies/execution_dispatcher.py` — Recover pending books.
- `backend/strategies/execution_snapshot.py` — Clarify publication.
- `backend/strategies/repository.py` — Link code setups.
- `documents/code-strategies.md` — Document examples.
- `documents/operations/2026-12-22-assistant-pilot.md` — Record pilot limits.
- `examples/hosted_platform/nifty500_dual_engine.py` — Explain targets and skips.
- `examples/hosted_platform/nifty500_dual_engine.schema.json` — Define portfolio parameters.
- `examples/hosted_platform/replay_nifty500_dual_engine.py` — Replay allocations.
- `frontend-next/components/workspace/workspace-provider.tsx` — Allow optional workspace.
- `frontend-next/features/assistant/components/assistant-home.test.tsx` — Test assistant scope.
- `frontend-next/features/assistant/components/assistant-home.tsx` — Load AI outside Journal.
- `frontend-next/features/ideas/components/idea-page.tsx` — Connect setup creation.
- `frontend-next/features/ideas/components/ideas-list-page.tsx` — Link code creation.
- `frontend-next/features/strategies/components/hosted-composer-parts.tsx` — Collect setup inputs.
- `frontend-next/features/strategies/components/hosted-strategy-composer.test.tsx` — Test version creation.
- `frontend-next/features/strategies/components/hosted-strategy-composer.tsx` — Save Practice setup.
- `frontend-next/features/strategies/components/hosted-strategy-detail-page.test.tsx` — Test pending holdings.
- `frontend-next/features/strategies/components/hosted-strategy-detail-page.tsx` — Mount reports.
- `frontend-next/features/strategies/components/options-overview.test.tsx` — Test intervention states.
- `frontend-next/features/strategies/components/options-overview.tsx` — Display last protection check.
- `frontend-next/features/strategies/components/strategy-overview-tab.tsx` — Distinguish pending from flat.
- `frontend-next/features/strategies/components/strategy-reports.test.tsx` — Test report display.
- `frontend-next/features/strategies/components/strategy-reports.tsx` — Display notes and executions.
- `frontend-next/features/strategies/lib/starter.ts` — Provide starter source.
- `frontend-next/lib/owner/strategies-v2.ts` — Type protection evidence.
- `frontend-next/lib/owner/types.ts` — Type pending flag.
- `sdk/python/README.md` — Link authoring docs.
- `sdk/python/kite_algo_worker/client.py` — Bound report timeouts.
- `sdk/python/kite_algo_worker/hosted.py` — Add optional report method.
- `sdk/python/kite_algo_worker/reports.py` — Validate display data.
- `tests/api/test_strategies_api.py` — Check strategy API.
- `tests/api/test_strategy_owner_and_binding.py` — Check pending positions.
- `tests/api/test_worker_market_depth.py` — Check timestamps.
- `tests/app/test_index_refresh.py` — Check index schedule.
- `tests/broker_api/test_daily_candle_finalization.py` — Check recovery scope.
- `tests/broker_api/test_exchange_calendar.py` — Test rollover.
- `tests/integration/test_assistant_candles_postgres.py` — Test basket overlaps.
- `tests/integration/test_assistant_journal_postgres.py` — Test scoped proposal counts.
- `tests/integration/test_hosted_strategy_foundation_postgres.py` — Check grouping.
- `tests/integration/test_index_ingestion_postgres.py` — Test membership changes.
- `tests/integration/test_paper_execution_postgres.py` — Test restart and partial fills.
- `tests/integration/test_strategy_reports_postgres.py` — Check scoped delivery.
- `tests/platform/test_owner_views.py` — Test pending and protection views.
- `tests/sdk/test_worker_sdk.py` — Check report limits.
- `tests/strategies/test_hosted_starter_source.py` — Check starter code.
- `tests/strategies/test_nifty500_dual_engine.py` — Check targets and caps.
- `tests/strategies/test_proposals.py` — Check portfolio compilation.

- `documents/operations/2026-12-22-release-checks.md` — File inventory and scoped checks.
- `documents/operations/2026-12-22-safety-evidence.md` — Action inventory and safety results.
- `documents/kite-algo-platform-reference.md` — Updated behavior and limitations.
- `documents/plans/2026-12-17-autonomous-master-plan.md` — Release record, open checks and SDK proposal.
- `AGENT_MEMORY.md` — Private workspace log, excluded from the release.

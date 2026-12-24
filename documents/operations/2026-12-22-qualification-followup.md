# Practice follow-up · 22 December 2026

[Documentation](../README.md) · [Master plan](../plans/2026-12-17-autonomous-master-plan.md) · [Qualification gates](autonomy-qualification.md)

**Status · local changes tested. The 20-setup timing criterion remains open.** No deployment or live qualification is implied. All database tests used disposable PostgreSQL 16 at loopback port 15433. The instance was stopped after testing.

## What changed

- **Large plans.** Both plan detail endpoints now run synchronous work in the FastAPI worker pool. When the catalog changes, the proposal store checks all plan legs, including omitted legs, in batches per exchange. A PostgreSQL regression check limits the single-exchange invalidation query count.
- **Closing prices.** An 08:45 IST maintenance pass requests only the prior verified session and caps the request at its end. It avoids the last minutes before market open, skips unverified days and leaves the longer history warm-up to the post-close pass. A timeout can leave partial coverage. Check the resulting rows on the next market morning.
- **Strategy pages.** The import panel includes a copyable, local-only SDK walkthrough. The portfolio decision panel shows recorded breadth against the 40% threshold and distinguishes momentum allocation from pullback slots. The checks rendered isolated components at 320, 390 and 1366 pixels in light and dark themes. All six combinations passed. This was separate from the production app.

## Evidence and limits

A synthetic 500-name revalidation after a catalog change used 1,002 queries before batching and 3 after. Single-run elapsed time fell from 1,967.6 to 32.4 ms. Maximum spacing of a concurrent 10 ms event-loop probe fell from 1,977.8 to 15.8 ms. The probe simulated the synchronous route using a worker thread. It did not exercise the full HTTP path or establish the cause of the 20.079 s monitoring gap.

An archived comparison of 18 December closes matched 9 of 490 overlapping previous-close observations before refresh. The refreshed comparison matched 500 of 500. Holding the other 199 sessions fixed, breadth on the common subset stayed 238 of 490 and the top 15 stayed the same, though 356 ranks changed. A second sample found 470 differences among 483 matched observations for the next session before evening repair. These are samples. Verify provider revisions, timestamps and coverage before using a historical result.

| Synthetic load with 20 setups | Committed | Missed 10 ms probes | Protection p99 baseline → loaded | Tick to commit p99 | Result |
| --- | --- | --- | --- | --- | --- |
| 30 seconds without SDK children | 755/755 | 0 | 0.346 → 0.785 ms | 40.456 ms | Failed |
| 60 seconds with 20 SDK children | 1,505/1,505 | 0 | 0.356 → 0.660 ms | 42.435 ms | Failed |

Both exceeded the existing 10% relative protection timing budget. Neither run used recorded peak offsets. Timer probes and ledger commits are distinct from an exit reaching a broker. The follow-up below covers concurrent portfolio reads, simulated exits, restart and rollback. Count only qualifying market sessions and obtain separate approval for each real-money proof.

## Reproduction

Run these groups separately at repository root, with the [disposable database](../development.md#disposable-postgresql) available. The six passing suites include 1,672 passed tests. The two aggregator invocations repeat cases and are excluded from that count. Both stopped at `tests/broker_api/test_candle_aggregator.py::CandleAggregatorAlertTokenTests::test_candle_clock_subscription_yields_a_token`. At line 203, SQLAlchemy metadata lacked the table `hosted_execution_requests` needed by `order_request_steps.request_id`. No aggregator change was made.

```sh
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. PGTZ=UTC
export DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
export PAPER_EXEC_PG_URL=$DATABASE_URL HOSTED_FOUNDATION_PG_URL=$DATABASE_URL
export C11_RACE_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres
export RECONCILIATION_PG_ADMIN=$C11_RACE_PG_ADMIN
export TEST_PG_PASSWORD=testonly
export PROPOSALS_PG_URL=$DATABASE_URL
# 1,388 passed, 2 skipped, 76 subtests passed
.venv/bin/python -m pytest tests/strategies/ -q --tb=short --disable-warnings

# 5 passed
.venv/bin/python -m pytest tests/integration/test_proposals_plans_postgres.py -k 'TestTargetWeightsPlan or TestInvalidation' -q --tb=short --disable-warnings

# 56 passed
SESSION_DECISION_PG_TEST=1 KITE_TEST_NTFY_LOOPBACK=1 timeout 280 .venv/bin/python -m pytest tests/ops/test_release_postgres.py tests/ops/test_watchdog.py tests/integration/test_hosted_supervisor_lifecycle_postgres.py tests/integration/test_session_decision_rollback_postgres.py tests/integration/test_session_decision_recovery_postgres.py -k 'restart or watchdog or release_ or downgrade or recovery' -q --tb=short --disable-warnings

# 15 passed
.venv/bin/python -m pytest tests/broker_api/test_daily_candle_finalization.py tests/market/test_calendar.py -q --tb=short --disable-warnings

# 151 passed
.venv/bin/python -m pytest tests/api/test_strategies_api.py tests/api/test_hosted_proposal_authority.py tests/api/test_hosted_execution_requests.py tests/sdk/test_cli.py -q --tb=short --disable-warnings

# 17 passed, 1 failed in aggregator fixture
.venv/bin/python -m pytest tests/broker_api/test_daily_candle_finalization.py tests/broker_api/test_candle_aggregator.py tests/market/test_calendar.py -q -x --tb=short --disable-warnings

# 7 passed, 1 failed in the same fixture
.venv/bin/python -m pytest tests/broker_api/test_candle_aggregator.py -q -x --tb=short --disable-warnings

# 1 failed, relative timing limit
SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=30 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 150 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -s --tb=short --disable-warnings

# 1 failed, relative timing limit
SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SDK_PROCESSES=1 SETUP_LOAD_SECONDS=60 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 200 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -s --tb=short --disable-warnings


cd frontend-next
# 57 passed
npx vitest run features/strategies/components/{hosted-strategy-composer,hosted-strategy-detail-page,sdk-import}.test.tsx

# passed
npx eslint features/strategies/components/{sdk-draft-guide,portfolio-decision,sdk-import-panel,strategy-overview-tab,sdk-import.test,hosted-strategy-detail-page.test}.tsx

# passed
npx tsc --noEmit
```

The [SDK starter](../../sdk/python/README.md#write-a-strategy-on-your-pc) was generated, validated and exported in a separate directory with the published 0.15.1 CLI. The [decision example](../../sdk/python/README.md#try-a-decision) returned 94 units and then a hold. No research job or live order was needed.

## Follow-up on 22 December

The candle-aggregator test now creates only the three tables its scenario needs. The calendar lookup counts against the morning refresh deadline. Tick routing keeps the newest successfully completed token map. A cancelled waiter no longer cancels a pending protection evaluation. During graceful shutdown the app removes listeners and waits up to five seconds for scheduled work before closing the writer. A timeout logs the need to reconcile. This cannot guarantee an exit during a process or host failure.

### Exit checks during portfolio reads

The PostgreSQL fixture used the real FastAPI routes in-process, a synthetic authenticated owner, a 500-member frozen plan and the same event loop and pool as the scheduler. The test measured from tick receipt to a durable claim and to a simulated venue call. It checked ownership links and exactly one claim and one handoff per simulated short exit. All 24 claim intervals overlapped at least one plan request. Thirteen also overlapped a decision write. The decision ledger committed all 150 offers.

| Breaches per wave | Exits | Maximum to claim | Maximum to simulated handoff |
| --- | ---: | ---: | ---: |
| 1 | 12 | 79.386 ms | 229.878 ms |
| 3 | 12 | 92.052 ms | 518.984 ms |

The 32 plan requests took 46.976 ms at the median and 115.324 ms at maximum. The largest spacing of a 10 ms event-loop probe during these reads was 64.905 ms. That includes test-client work. This short run did not reproduce the original 20.079 s observation gap or establish its cause. It excludes the network, broker and fill time.

### Capacity decision

**Keep the 20-setup gate closed.** The unmodified test replayed 4,785 recorded relative arrival timestamps at double speed over 600 seconds. The capture is index-only and lacks exchange sequence proof. It cannot prove feed completeness.

- 7,560 of 29,930 decisions committed. The harness permanently blocks a setup if the next input arrives while its preceding decision is pending. Five streaming setups stopped at the first burst. The remaining 22,370 blocked inputs are a consequence of that rule. They do not represent orders.
- Timer p99 increased from 0.380 to 0.669 ms against a 0.418 ms limit. The evaluation itself stayed at 0.201 ms p99. Wake-up delay rose from 0.195 to 0.553 ms p99. No timer exceeded 10 ms. The 40.029 ms tick-to-commit p99 covers completed stream decisions only.
- One SDK child processing the first 70 seconds sequentially committed all 558 stream decisions. At observations 311 and 533, work took 11.18 and 9.90 ms. The next inputs arrived after 10 and 7 ms respectively. Those observations explain why the strict harness can stop even a single healthy sequential consumer.
- In a separate 70-second check, 20 SDK child processes used the app's ordered subscription queue with two ledger threads. All 3,495 decisions committed, with no drops and a maximum queued depth of one. Stream p99 to commit was 46.790 ms. Timer p99 was 0.882 ms with no 10 ms misses. This diagnostic used local pipes, synthetic feed sequence numbers and a disposable database. It omitted HTTP, the supervisor and real broker activity.

The [capacity test](../../tests/integration/test_setup_load_postgres.py) and [ordered subscription](../../backend/broker_api/orders/market_runtime_client.py) handle an arrival during an unfinished decision differently. Keep the original thresholds and failed result visible. Before raising concurrency, verify the full duration with the deployed transport, bounded backlog, freshness enforcement and independent sequence evidence. Retain the independent protection timing gate.

### Release rehearsal

Local API and frontend build `c630143d8f74` used the previous API image as a base, the five reviewed Python files and a fresh build of the frontend. No migration, new runner image or permission change was needed. The disposable Compose project used a separate network namespace with only loopback, synthetic login and profile responses, no broker transport, and PostgreSQL at 127.0.0.1:15433. A test-only module mounted on the API supplied the synthetic broker boundary. The gateway, runner, market runtime, API, web, Redis and PostgreSQL all started.

The checks passed on the previous release, the candidate, after killing and restarting the API, after stopping and starting the whole project on preserved volumes, and after rollback to the previous API and web images. Each time the database showed one writer, an unchanged empty grant set, one synthetic partially filled order with two filled and one pending, and one matching working write claim. The child gateway check passed. This demonstrates persistence across process and container restarts. It cannot establish broker reconciliation, loss-free recovery during an active send, host reboot behaviour or a recovery time after a real outage.

The API readiness endpoint was healthy with broker transport unavailable. Verify broker and feed separately. The cross-UID scratch and source permission check passed inside a disposable runner. The optional worker isolation probe failed. Keep unattended live restart disabled. Nothing was deployed to production.

### Follow-up test commands

Use the environment from the reproduction section above. The nine primary passing invocations total 2,064 passes and two skips. The separate recorded capacity run failed. The two skips covered child UID separation and optional Linux namespace isolation. The local UID check above exercised the former separately. Three sandboxed async test invocations stalled and were stopped before rerunning with local sockets.

```sh
# 50 passed, 2 warnings in 24.22s
timeout 110 .venv/bin/python -m pytest tests/api/test_protection_scheduler.py tests/api/test_control_plane_protection.py tests/api/test_platform_routes.py -q --tb=short --disable-warnings

# 28 passed, 1 warning in 1.76s
timeout 85 .venv/bin/python -m pytest tests/broker_api/test_daily_candle_finalization.py tests/broker_api/test_candle_aggregator.py tests/market/test_calendar.py -q --tb=short --disable-warnings

# 458 passed, 6 warnings, 3 subtests passed in 16.08s
timeout 200 .venv/bin/python -m pytest tests/options/ -q --tb=short --disable-warnings

# 32 passed in 0.28s
.venv/bin/python -m pytest tests/ops/test_autonomy_qualification.py -q --tb=short --disable-warnings

# 5 passed, 14 deselected, 6 warnings in 17.19s
.venv/bin/python -m pytest tests/integration/test_proposals_plans_postgres.py -k 'TestTargetWeightsPlan or TestInvalidation' -q --tb=short --disable-warnings

# 46 passed, 47 warnings in 313.93s (0:05:13)
.venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -q --tb=short --disable-warnings

# 1388 passed, 2 skipped, 2 warnings, 76 subtests passed in 88.94s (0:01:28)
.venv/bin/python -m pytest tests/strategies/ -q --tb=short --disable-warnings

# 56 passed, 14 deselected, 11 warnings in 54.27s
SESSION_DECISION_PG_TEST=1 KITE_TEST_NTFY_LOOPBACK=1 timeout 280 .venv/bin/python -m pytest tests/ops/test_release_postgres.py tests/ops/test_watchdog.py tests/integration/test_hosted_supervisor_lifecycle_postgres.py tests/integration/test_session_decision_rollback_postgres.py tests/integration/test_session_decision_recovery_postgres.py -k 'restart or watchdog or release_ or downgrade or recovery' -q --tb=short --disable-warnings

# 1 passed, 3 warnings in 12.88s
PROTECTION_LATENCY_WITH_PLAN_READS=1 PROTECTION_LATENCY_WITH_DECISIONS=1 PROTECTION_LATENCY_ROUNDS=4 .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py -q -s --tb=short -x --disable-warnings

# Set PEAK_OFFSETS_FILE to the private JSON array of relative arrival times.
# 1 failed, 1 warning in 632.96s (0:10:32)
SETUP_LOAD_PG_TEST=1 SETUP_LOAD_PEAK_OFFSETS="$PEAK_OFFSETS_FILE" SETUP_LOAD_REQUIRE_BUDGET=1 timeout 740 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -s --tb=short --disable-warnings
```

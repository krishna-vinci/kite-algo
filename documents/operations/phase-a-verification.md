# Phase A verification • 17 December 2026

[Master plan §5](../plans/2026-12-17-autonomous-master-plan.md#5-implementation-progress) owns the status. This is the evidence for the uncommitted changes based on `81c2928122731edf4a5575da8e3da99547bcfb4f`. No deployed revision was inspected. No actual money, production service, live orders, notification channel or credentials were used.

## What the tests establish

| Case | Observation | Evidence boundary |
|---|---|---|
| Local cache masks Redis | Before the fix, token 101's 11-second-old observation suppressed a one-second-old Redis price. After the fix the synthetic basket shows premium 60 and MTM −1500. When both stall, the affected leg is unavailable and the fresh index remains usable. | One bounded Redis batch per metric evaluation. No broker quote recovery, cross-leg skew qualification or B5 sign-off. |
| Proposal restart and lost receipt | The offline venue counts attempted writes, acceptances and fills independently. Simulated process loss bypasses ordinary exception handlers. Only a proven no-send permits a new attempt without further evidence. | SQLite proposal replay and simulated stage persistence complement the separate PostgreSQL checks. |
| Owner and stop overlap | During an owner POST the simulated venue accepts one short buy-back for 75. Protection triggers before the reply is lost. A recreated app reads the persisted stage, reports a stall once and leaves the unresolved send fenced. | Real disposable PostgreSQL, paper execution, synthetic trigger and mocked notification. No fill or flatness claim. |
| Second leg delayed | A 37-second replay rejects two synthetic bids and permits one pending short at 149.45 with the original hedge and credit allowance. | Deterministic recheck, no real fill or elapsed-time performance claim. |
| Two structures share a contract | A paper close reduces the shared short from 100 to 25. Six distinct fills link evaluation, plan, entry request, worker run, option run, event, step, order, trade and journal facts. | The fixture supplies journal links. Durable journal projection, reassignment and a single trace including setup, job attempt, exit request and broker claim remain open. |
| Investing | CNC handoff, scheduler races, dependent buy barriers, overnight sale, T1 restrictions, partial fill and lost reply pass separately. | Fake Kite and disposable databases. Flatten stubs the journal. A scheduled occurrence through final journal projection remains open. |
| Health | Authenticated app routes reject unauthenticated reads. The new timer checks verified sessions, held feeds, after-hours exposure, heartbeat loss, incident escalation, recovery, retry and damaged state. | Offline snapshots and delivery doubles. A host outage is reported after recovery. Protection loop health does not prove coverage of each position. |
| Access | Browser and hosted worker tests exercise session, scope and authority restrictions. Go and Python share a signed request vector. | See [access and recovery inventory](autonomy-access.md). The root-only cross-UID test was skipped. Proxy, deployed child filesystem and egress isolation, deployed Redis retention and notification delivery remain unverified. Signed replay across simulated process restart is covered by a fake atomic store. |

The first DeepSeek review via OpenCode Go identified gaps in incident coverage. The second, broader review of telemetry was stopped without a conclusion. Automatic approval review rejected sending the telemetry file directly to the external provider. Local review and a PostgreSQL regression then showed a fully accounted CNC order masking a later unresolved claim. The query now uses the admission settlement rule on PostgreSQL. The lightweight SQLite fixture has no settlement ledger.

## Commands and outcomes

Run from the repository root. Individual diagnostic reruns overlap these groups. The PostgreSQL examples use only the repository's disposable test credential. Tests create scratch databases via their fixtures.

```sh
# Before the cache fix, 1 failed and 24 deselected. The regression is included in the passing area run.
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/options/test_options_protection_evaluator.py -q -x -k retries_stale_leg
# 1,647 passed, 78 subtests passed, 1 skipped (cross-UID fixture requires root)
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/options/ tests/strategies/ -q -x
# 118 passed
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 95 .venv/bin/python -m pytest tests/api/test_alerts_market_ws.py tests/api/test_hosted_child_authority.py tests/api/test_hosted_proposal_authority.py tests/api/test_platform_routes.py tests/ops/test_watchdog.py tests/platform/test_feed_lag.py tests/platform/test_telemetry.py -q -x
# 15 passed, 28 deselected after restart and held-feed checks were added
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 30 .venv/bin/python -m pytest tests/api/test_platform_routes.py tests/platform/test_feed_lag.py -k 'watchdog_held or watchdog_restart or watchdog_only_samples or watchdog_requires or feed_lag' -q -x
# 16 passed
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/broker_api/orders/test_writer.py -q -x
# 8 passed
PYTHON_DOTENV_DISABLED=1 timeout -k 2s 20s .venv/bin/python -m pytest tests/broker_api/test_kite_session.py -q -x
# 26 passed
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/broker_api/test_market_runtime_client.py tests/broker_api/test_instrument_catalog_refresh.py tests/broker_api/test_instruments_repository_expiry_selection.py tests/broker_api/test_daily_instruments_job.py -q -x
# 8 passed, 34 deselected
PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -q -x -k 'test_protection_caps_closes_to_kite_net_positions or test_a_crash_after_acceptance_never_becomes_a_second_or_larger_order or test_concurrent_protection_triggers_place_one_stage or test_cancelled_partial_short_exit_retries_only_the_terminal_remainder or test_a_post_acceptance_timeout_via_orders_service_is_never_retried'
# 3 passed, including the combined lost-reply race
PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 120 .venv/bin/python -m pytest tests/integration/test_option_run_owner_exit_postgres.py -q -x
# 4 passed with the SQLite adapter
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: .venv/bin/python -m pytest tests/platform/test_telemetry.py -q -x
# 1 failed before the settled CNC fix, then 2 passed. With opt-in 0 both skip.
PLATFORM_TELEMETRY_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/integration/test_platform_telemetry_postgres.py -q -x
# 31 passed plus 14 subtests
(cd market-runtime && GOPROXY=off GOCACHE=/tmp/kite-a3-go-cache go test -count=1 -v ./internal/config/... ./internal/service/...)
# Both packages passed with the race detector
(cd market-runtime && GOPROXY=off GOCACHE=/tmp/kite-a3-go-cache go test -count=1 -race ./internal/config/... ./internal/service/...)
# 6 passed plus 21 subtests
(cd mcp/go && PATH=/home/krishna/go/pkg/mod/golang.org/toolchain@v0.0.1-go1.25.0.linux-amd64/bin:$PATH GOPROXY=off GOCACHE=/tmp/kite-a3-mcp-cache go test -count=1 -v ./cmd/kite-algo-mcp/... ./internal/policy/...)
# Monitoring rerun with restart and freshness cases, 55 passed
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 95 .venv/bin/python -m pytest tests/api/test_platform_routes.py tests/ops/test_watchdog.py tests/platform/test_feed_lag.py tests/platform/test_telemetry.py -q -x
# Combined rerun of overlapping selections, 244 passed plus 11 subtests
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/broker_api/test_market_runtime_client.py tests/broker_api/test_instrument_catalog_refresh.py tests/broker_api/test_instruments_repository_expiry_selection.py tests/broker_api/test_daily_instruments_job.py tests/broker_api/orders/test_writer.py tests/broker_api/test_kite_session.py tests/platform/test_telemetry.py tests/ops/test_watchdog.py tests/options/test_options_protection_evaluator.py tests/strategies/test_live_limit_orders.py tests/strategies/test_execution.py -q -x
bash -n scripts/ops/watchdog.sh
git diff --check
```

Equivalent clean-shell reproductions for the 20 CNC cases, with an uncreated import-time database name for the driver. Each pytest invocation is separate.

```sh
export PYTHON_DOTENV_DISABLED=1 PGCONNECT_TIMEOUT=3
export RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres
export DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a1_uncreated
# 12 passed
.venv/bin/python -m pytest tests/integration/test_hosted_live_phase1_postgres.py -q -x -k 'test_cnc_sell_checks_kite_at_handoff or test_cnc_market_buy_uses_fresh_money_at_handoff or test_same_side_cnc_claim_waits_across_exchanges_until_publication'
# 2 passed
.venv/bin/python -m pytest tests/integration/test_hosted_live_phase2a_routes_postgres.py::test_cnc_full_snapshot_sequences_reductions_before_dependent_increases tests/integration/test_hosted_live_phase2a_routes_postgres.py::test_a_partial_or_unknown_reduction_never_releases_the_dependent_buy -q -x
# 4 passed
A1_EXECUTOR_PG_TEST=1 .venv/bin/python -m pytest tests/execution/reduction/test_executor_postgres.py -q -k 'test_owner_flatten_cnc_delivery and (overnight or t1 or partial or lost_reply)'
# 2 passed
CNC_PG_URL=$RECONCILIATION_PG_ADMIN .venv/bin/python -m pytest tests/integration/test_cnc_scheduling_postgres.py -q -x -k 'test_two_schedulers_racing_one_occurrence_fire_it_exactly_once or test_the_production_submitter_creates_exactly_one_job_under_a_race'
```

Initial sandbox runs hit thread wakeup stalls, writer queue timeouts and blocked PostgreSQL connectivity. Isolated approved reruns passed. Some initial API and CNC collections failed because `aiosqlite` was absent. The retries used the installed PostgreSQL driver and an uncreated name on the disposable endpoint before fixture overrides. The default Go toolchain could not parse the MCP module's version. The cached Go 1.25.0 toolchain passed without dependency downloads. Python warnings include deprecated APIs and a short synthetic JWT key.

## Changed files

Paths are relative to the repository root. The changes are local and include new untracked files.

| File | Change |
|---|---|
| `backend/options/protection/live_metrics.py` | Validates local and replacement option and index prices. |
| `backend/app/background.py` | Batches Redis fallback reads and records protection sweep results. |
| `backend/broker_api/orders/writer.py` | Exposes aggregate process queue and ownership state. |
| `backend/platform/telemetry.py` | Reads scoped decision, supervisor, queue, ingestion, order, trigger and close observations. |
| `backend/platform/status.py` | Combines verified sessions, exposure and held feeds with protection health. |
| `backend/api/routers/platform.py` | Adds authenticated watchdog and telemetry reads. |
| `scripts/ops/watchdog.sh` | Keeps the existing timer path and adds an explicit opt-in. |
| `scripts/ops/watchdog.py` | Implements session monitoring, alert deduplication, retries, escalation and recovery. |
| `.gitignore` | Includes the Python watchdog source. |
| `backend/broker_api/session/kite_auth.py` | Removes token fragments from successful login logs. |
| `backend/broker_api/session/kite_session.py` | Removes session identifiers and raw synchronization exceptions from logs. |
| `backend/broker_api/core/market_runtime_auth.py` | Signs trusted service requests when enabled. |
| `backend/broker_api/orders/market_runtime_client.py` | Signs status and owner subscription calls. |
| `backend/broker_api/broker_api.py` | Signs catalog refresh calls. |
| `backend/broker_api/instruments/instruments_repository.py` | Signs token lookups and selects a JSON POST for signed symbol lookups. |
| `market-runtime/internal/config/config.go` | Loads optional request authentication settings. |
| `market-runtime/internal/config/http_auth.go` | Validates the service account, key and owner namespace settings. |
| `market-runtime/internal/service/http.go` | Blocks direct browser access, validates request formats and routes signed calls. |
| `market-runtime/internal/service/http_auth.go` | Verifies request signatures, freshness, scope, body size and local plus shared replay checks. |
| `market-runtime/internal/service/redis.go` | Adds a bounded, separate Redis connection for signed nonce claims. |
| `market-runtime/internal/service/service.go` | Tightens priority owner matching and removes raw error details. |
| `market-runtime/internal/service/shard.go` | Reduces sensitive error disclosure. |
| `market-runtime/internal/service/types.go` | Requires positive canonical token keys. |
| `mcp/go/cmd/kite-algo-mcp/main.go` | Enforces a distinct bearer and rejects browser requests. |
| `tests/strategies/faults.py` | Adds a deterministic offline clock, feed and venue. |
| `tests/strategies/test_proposals.py` | Checks proposal replay around process loss. |
| `tests/strategies/test_execution.py` | Traces six fills across two structures sharing a contract. |
| `tests/strategies/test_live_limit_orders.py` | Exercises delayed second-leg credit checks. |
| `tests/options/test_staged_exit_backoff.py` | Distinguishes no-send from unknown staged orders. |
| `tests/options/test_options_protection_evaluator.py` | Exercises stale local and Redis price combinations. |
| `tests/integration/test_option_run_owner_exit_postgres.py` | Contests owner exit and automatic protection around a lost reply. |
| `tests/integration/test_platform_telemetry_postgres.py` | Validates telemetry and exposure against migrated scratch PostgreSQL. |
| `tests/platform/test_telemetry.py` | Checks account scope, evidence types and unavailable sources. |
| `tests/api/test_platform_routes.py` | Checks owner authentication and watchdog evidence. |
| `tests/ops/test_watchdog.py` | Drills health failures and notification recovery offline. |
| `tests/broker_api/orders/test_writer.py` | Checks process queue states and quiescing. |
| `tests/broker_api/test_kite_session.py` | Checks credential redaction. |
| `tests/broker_api/test_market_runtime_client.py` | Exercises signing, compatibility, redirect refusal and instrument lookups. |
| `market-runtime/internal/config/http_auth_test.go` | Verifies default and invalid signing settings. |
| `market-runtime/internal/service/http_auth_test.go` | Tests shared signature vector, replay, tampering, namespaces and lookups. |
| `market-runtime/internal/service/http_test.go` | Tests browser denial and subscription payload handling. |
| `market-runtime/internal/service/priority_test.go` | Checks namespace boundaries. |
| `mcp/go/cmd/kite-algo-mcp/main_test.go` | Checks transport credential and route handling. |
| `documents/operations/autonomy-access.md` | Records access boundaries, upgrade requirements and recovery checks. |
| `documents/operations/phase-a-verification.md` | Records this evidence and limitations. |
| `documents/kite-algo-platform-reference.md` | Updates monitoring, protection data sources and access behavior. |
| `documents/plans/2026-12-17-autonomous-master-plan.md` | Records Phase A progress in §5. |
| `AGENT_MEMORY.md` | Records routing, current test evidence and handoff. |

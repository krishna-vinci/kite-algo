# Autonomous development verification • 18 December 2026

The [master plan](../plans/2026-12-17-autonomous-master-plan.md) remains authoritative. Entries below describe isolated development checks. Repeated test selections overlap. A local commit does not qualify a trading category.

## H · Evidence review

- `scripts/autonomy_qualification.py` reads an offline manifest, verifies evidence scope, hashes, five-session coverage and separate approvals, and lists release blockers.
- `tests/ops/test_autonomy_qualification.py` covers refusal, missing evidence and bounded approval.
- `.gitignore` includes the report source.
- [Operator guide](autonomy-qualification.md) describes the input format and rollback checks.

`PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/ops/test_autonomy_qualification.py -q -x` passed 9 tests. Generating an empty manifest with `.venv/bin/python scripts/autonomy_qualification.py --template` and reading it back through the same command with its filename returned exit 1, 13 unqualified actions and no live authority, as expected. Original records, calendar coverage and approver identity still require independent review.

## C · Session state and recovery

- `backend/strategies/session_decisions.py` reserves one decision at a time and commits its input, state, cursor and exact output. `backend/api/routers/worker_proposals.py` checks the session and routes retries to the original proposal.
- `backend/alembic/versions/20261218_session_decisions.py` and `backend/schema.sql` define the ledger. Apply the migration before deploying the API.
- `sdk/python/kite_algo_worker/decisions.py`, both clients and the endpoint manifest provide checkpoint, decision and separate execution requests. The SDK README describes the side-effect-free callback contract.
- `tests/sdk/test_session_decisions.py` exercises callback failures and retries. `tests/integration/test_session_decisions_postgres.py` races claims and loses acknowledgements against migrated scratch PostgreSQL. Two execution requests produced one approval-pending request. No broker fill was simulated in this test.

| Command | Result |
|---|---|
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/sdk/test_session_decisions.py tests/sdk/test_worker_sdk_contract_coverage.py tests/strategies/test_proposals.py -q -x` | 66 passed, 14 subtests |
| `PYTHON_DOTENV_DISABLED=1 SESSION_DECISION_PG_TEST=1 .venv/bin/python -m pytest tests/integration/test_session_decisions_postgres.py -q -x` | 1 passed |
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/strategies/test_scheduling.py tests/strategies/test_schedule_next_occurrence.py tests/strategies/test_market_session.py tests/api/test_hosted_schedule_api.py tests/strategies/test_repository.py tests/strategies/test_lifecycle_prepare.py -q -x` | 170 passed |
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/strategies/test_scheduling.py -k MarketSessionTests -q -x` | 12 passed |
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/strategies/test_supervisor.py tests/strategies/test_supervisor_health.py tests/strategies/test_supervisor_process.py -q -x` | 75 passed, 1 skipped |
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/broker_api/test_kite_session.py tests/platform/test_trading_readiness.py -q -x` | 42 passed |
| `PYTHON_DOTENV_DISABLED=1 HOSTED_FOUNDATION_PG_URL='postgresql://postgres:testonly@127.0.0.1:15433/kite_test' .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -k 'orphan or recover or stop_request or launched_release or concurrent_prepare' -q -x` | 7 passed |
| `PYTHON_DOTENV_DISABLED=1 CNC_PG_URL='postgresql://postgres:testonly@127.0.0.1:15433/kite_test' .venv/bin/python -m pytest tests/integration/test_cnc_scheduling_postgres.py -k 'schedulers_racing or production_submitter or misfire_beyond' -q -x` | 3 passed |

- `backend/strategies/{market_session,scheduling,repository}.py` bind each job to its own verified session and reject late, paused or changed jobs at claim and handoff. Review queued jobs without a schedule revision before rollout.
- `backend/strategies/supervisor.py` retries orphan cleanup, including while other strategies run. `backend/broker_api/session/token_recovery.py` and `backend/app/bootstrap.py` verify a replacement credential and wake order reconciliation. The tests above cover schedule, supervisor, session and API behavior.
- The skip needs a root-only UID switch. There is no verified restart deadline, automatic transfer of a pending decision to a replacement worker, or proof that every dependent service is ready after credential rotation.

## B · Funding, risk and exits

- `backend/strategies/{financing,reservations,admission,execution,execution_authorization,plan_pipeline,shared_options,live_adapter}.py` check conflicting option directions and uncovered risk, bind versioned grants, and serialize budget checks. Shared funding is explicit and excludes the builder. Existing grants receive no shared rights. The owner API and schema in `backend/api/{routers,schemas}/strategies.py` preserve omitted policy fields.
- `backend/options/protection/{backup_stop,staged_exit}.py`, `backend/api/services/{protection_runtime,option_run_repair}.py` and `backend/execution/reduction/account_close.py` fence overlapping exits with unresolved prior alerts. `backend/broker_api/orders/{models,service}.py` validate market protection, including order conversions. New ATO creation is disabled. Prior alerts with unclear outcomes can require manual reconciliation.
- `backend/{strategies,api/services}/manual_intervention.py`, `strategies/account_truth.py`, `options/execution/durable_store.py` and the owner action router persist a 60-second intervention window. The feature requires `KITE_MANUAL_INTERVENTION_ENABLED=1` and arming the entered generation. A 59-second restart retained the deadline. Stale claims, uncertain attribution or outstanding alerts withhold the send. Takeover keeps protection active.
- `backend/market/sources/kite_source.py` and `backend/options/protection/{quote_fallback,live_metrics,runtime}.py` support opt-in HTTP quotes. These can check an existing level. They cannot recover a missed price path or move a trailing peak.
- `backend/platform/{settings,status,models,account_loss_alerts}.py`, `backend/api/{routers,schemas}/platform.py` and `backend/strategies/daily_loss.py` separate account alerts from automatic refusal. `backend/strategies/{models,setup_loss,setup_loss_monitor}.py` persist individual setup breaches. `backend/app/background.py` connects the monitors. Apply `20261218_account_loss_modes` and `20261218_setup_loss` in sequence after the C ledger. `backend/schema.sql` mirrors the new definitions.
- The named tests cover the changed interfaces and refusal paths. An isolated repeat passed after a concurrent run failed the deliberately unlocked control in `TestCapacityRace`. A 180-second timeout during the resize test may have left a scratch database on the disposable server. Repeating with 480 seconds passed. These results include mocked broker and notification boundaries.

| Command | Result |
|---|---|
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 90 .venv/bin/python -m pytest tests/api/test_platform_routes.py tests/strategies/test_daily_loss_freshness.py tests/strategies/test_admission.py tests/strategies/test_live_lane_gate.py tests/platform/test_trading_readiness.py -q -x --tb=short` | 205 passed |
| `ACCOUNT_LOSS_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 90 .venv/bin/python -m pytest tests/integration/test_account_loss_modes_postgres.py -q -x --tb=short` | 3 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 60 .venv/bin/python -m pytest tests/api/test_option_run_exit_api.py tests/strategies/test_account_truth.py -q -x` | 36 passed |
| `PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 90 .venv/bin/python -m pytest tests/integration/test_option_run_owner_exit_postgres.py -q -x` | 4 passed |
| `PYTHON_DOTENV_DISABLED=1 timeout 120 .venv/bin/python -m pytest tests/strategies/test_admission.py tests/strategies/test_reservations.py tests/strategies/test_execution.py tests/strategies/test_risk_policy.py tests/strategies/test_execution_authorization.py -q -x` | 285 passed |
| `PYTHON_DOTENV_DISABLED=1 timeout 90 .venv/bin/python -m pytest tests/api/test_strategy_owner_and_binding.py::AdmissionOwnerApiTests -q -x` | 6 passed |
| `PYTHON_DOTENV_DISABLED=1 timeout 300 .venv/bin/python -m pytest tests/strategies/ -q --tb=short` | 1,271 passed, 1 skipped |
| `PYTHON_DOTENV_DISABLED=1 ADMISSION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/integration/test_admission_approvals_postgres.py::TestCapacityRace -q -x` | 3 passed |
| `PYTHON_DOTENV_DISABLED=1 ADMISSION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/integration/test_admission_approvals_postgres.py::TestCapacityRace -q -x --tb=short` | 3 passed |
| `PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 120 .venv/bin/python -m pytest tests/integration/test_live_options_c1_2_postgres.py::test_margin_limit_enforces_required_margin_inr_on_live_option_entry -q -x --tb=short` | 1 passed |
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/strategies/test_execution_authorization.py -q -x --tb=short` | 19 passed |
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/strategies/test_admission.py -q -x -k shared_grant --tb=short` | 1 passed |
| `PYTHON_DOTENV_DISABLED=1 timeout 120 .venv/bin/python -m pytest tests/strategies/test_admission.py tests/strategies/test_reservations.py tests/strategies/test_execution.py tests/strategies/test_risk_policy.py tests/strategies/test_execution_authorization.py -q -x --tb=short` | 288 passed |
| `PYTHON_DOTENV_DISABLED=1 timeout 120 .venv/bin/python -m pytest tests/strategies/test_admission.py tests/strategies/test_reservations.py tests/strategies/test_execution.py tests/strategies/test_risk_policy.py tests/strategies/test_execution_authorization.py tests/strategies/test_live_limit_orders.py -q -x --tb=short` | 330 passed |
| `PYTHON_DOTENV_DISABLED=1 ADMISSION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/integration/test_admission_approvals_postgres.py::TestCapacityRace::test_two_code_grants_compete_for_one_trading_budget -q -x --tb=short` | 1 passed |
| `PYTHON_DOTENV_DISABLED=1 ADMISSION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/integration/test_admission_approvals_postgres.py::TestCapacityRace -q -x --tb=short` | 4 passed |
| `PYTHON_DOTENV_DISABLED=1 timeout 120 .venv/bin/python -m pytest tests/api/test_hosted_execution_requests.py -k 'shared_option_grant or owner_authorization_surface or live_option_entry_margin_preview' -q -x --tb=short` | 4 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 120 .venv/bin/python -m pytest tests/options/test_backup_stop.py tests/broker_api/test_orders_routes.py tests/options/test_staged_exit_backoff.py tests/api/test_option_run_exit_api.py tests/sdk/test_worker_protection_runtime.py tests/strategies/test_admission.py -q -x --tb=short` | 199 passed |
| `PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 180 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -k backup_stop -q -x` | 5 passed |
| `PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 480 .venv/bin/python -m pytest tests/integration/test_live_options_c1_2_postgres.py -k "resize_roll_and_protective_exit_end_to_end or interrupted_iron_condor_recovery" -q -x --tb=short` | 4 passed |
| `PYTHON_DOTENV_DISABLED=1 A1_EXECUTOR_PG_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 300 .venv/bin/python -m pytest tests/execution/reduction/test_kill_switch_postgres.py -q -x --tb=short` | 22 passed |
| `PYTHON_DOTENV_DISABLED=1 A1_EXECUTOR_PG_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 300 .venv/bin/python -m pytest tests/execution/reduction/test_kill_switch_postgres.py tests/execution/reduction/test_executor_postgres.py -k "unresolved_legacy_alert or closes_manual_and_attributed_quantity or account_close_earlier_day" -q -x --tb=short` | 4 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 120 .venv/bin/python -m pytest tests/options/test_backup_stop.py -q -x` | 13 passed |
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/options/test_options_protection_evaluator.py tests/options/test_trailing_stop.py tests/options/test_options_strategy_compiler.py::test_preview_rules_use_live_premium_units_and_signs tests/market/test_sources.py -q -x` | 64 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 90 .venv/bin/python -m pytest tests/strategies/test_setup_loss.py tests/strategies/test_execution_authorization.py tests/strategies/test_admission.py tests/api/test_platform_routes.py::test_watchdog_restart_clears_previous_sweep_before_first_evaluation tests/api/test_hosted_execution_requests.py::test_owner_authorization_surface_is_cookie_scoped_and_idempotent -q -x --tb=short` | 133 passed |
| `HOSTED_EXECUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/postgres PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 90 .venv/bin/python -m pytest tests/integration/test_hosted_execution_authorization_postgres.py::SetupDayStopTests -q -x --tb=short` | 1 passed |

The setup stop is opt-in and limited to a verified NSE session, an individual live grant and reconciled books. It coalesces updates and can miss a transient crossing. A breach holds new exposure. Only verified equity MIS or a single eligible futures MIS position can use the existing reducer. Uncertain marks, carry, authority or attribution require review. No automatic option, portfolio or account liquidation was introduced.

### Integration checkpoint

`PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/options/ tests/strategies/ -q -x --tb=short -rs` passed 1,684 tests and 78 subtests in 294 seconds. `tests/strategies/test_supervisor_process.py:148` requires root to switch UID and GID and was skipped. This run overlapped development. Later checks supersede it for the final tree.

## F · Index options and delivery investing

- `backend/strategies/{live_sequence,live_service,live_lane_ledger,execution}.py` and `backend/options/protection/exit_builder.py` require evidence for each matching short before releasing hedge quantity. `backend/options/execution/durable_store.py`, `backend/options/protection/{metrics,models,policy_edit}.py` and `backend/api/services/protection_runtime.py` bind residual P&L to priced fills and a confirmed proportional adjustment.
- [Scale-out recipe](../../examples/hosted_platform/options_scale_out.py) declares a stop on remaining lots and a gross run floor. Neither mark guarantees a fill or deducts actual charges. Missing or asymmetric fills withhold the residual mark. The existing independent guard remains necessary.
- `backend/strategies/{delivery,live_adapter}.py` check current holdings, authorization, attribution, known orders and GTTs before a hosted sale. Treat delivery as assisted. Evidence can change between reads. Missing authority, manual inventory or inconsistent exchange data can block a sale and dependent purchases.
- `backend/strategies/proposals.py` locks an optional original contribution month by account, setup and environment. The validated plan consumes the month even without an execution. `compiler/target_weights.py` and `admission.py` accept declared selection evidence and constrain turnover at frozen prices. External data provenance, corporate actions and final transaction costs still require review.
- The following tests include production code paths with fake broker replies, including fractional hedge releases rounded to whole lots and competition for one contribution month.

| Command | Result |
|---|---|
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 120 .venv/bin/python -m pytest tests/options/test_exit_builder_structure.py tests/options/test_options_protection_evaluator.py tests/options/test_trailing_stop.py tests/strategies/test_live_submission_store.py tests/options/test_options_execution_durable_store.py tests/sdk/test_worker_protection_runtime.py -q -x --tb=short` | 145 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 120 .venv/bin/python -m pytest tests/strategies/test_execution.py -k "option or adjust or hedge" -q -x --tb=short` | 61 passed |
| `PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 300 .venv/bin/python -m pytest tests/integration/test_live_options_c1_2_postgres.py -k three_unit_scale_out -q -x --tb=short` | 1 passed |
| `PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 300 .venv/bin/python -m pytest tests/integration/test_live_options_c1_2_postgres.py -k "three_unit_scale_out or live_option_resize_partial_hedge or live_roll_partial_acquisition or live_adjust_with_a_stale_generation" -q -x --tb=short` | 4 passed |
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/strategies/test_delivery.py tests/strategies/test_admission.py tests/strategies/test_proposals.py -q -x` | 171 passed |
| `PYTHON_DOTENV_DISABLED=1 PROPOSALS_PG_URL='postgresql://postgres:testonly@127.0.0.1:15433/kite_test' .venv/bin/python -m pytest tests/integration/test_proposals_plans_postgres.py -k TestConcurrency -q -x` | 3 passed |
| `PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN='postgresql://postgres:testonly@127.0.0.1:15433/postgres' .venv/bin/python -m pytest tests/integration/test_hosted_live_phase1_postgres.py -k 'cnc_sell_checks or cnc_market_buy or cnc_buy_rechecks or same_side_cnc or delivery_rejects' -q -x` | 15 passed |
| `PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN='postgresql://postgres:testonly@127.0.0.1:15433/postgres' .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2a_routes_postgres.py -k 'invested_cnc_target_weights_can_rebalance' -q -x` | 2 passed |
| `PYTHON_DOTENV_DISABLED=1 C11_RACE_PG_ADMIN='postgresql://postgres:testonly@127.0.0.1:15433/postgres' .venv/bin/python -m pytest tests/integration/test_live_staged_financing_race_postgres.py -q -x` | 3 passed |
| `PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 300 .venv/bin/python -m pytest tests/integration/test_live_options_c1_2_postgres.py::test_live_options_resize_roll_and_protective_exit_end_to_end -q -x --tb=short` | 2 passed |

## G · Intraday equity and futures

- `backend/broker_api/orders/service.py` and `backend/strategies/mis_squareoff.py` recheck broker MIS quantity against attributed positions at handoff. `backend/strategies/live_adapter.py` gates MIS entry on verified hours. `backend/api/services/protection_runtime.py` preserves configured exits if calendar evidence disappears.
- `backend/strategies/{execution,financing,rolls}.py` bind a roll to the approved old contract and target zero on release. The simulated close originally sold 150 against a long of 75. It now sells 75, and a changed position causes refusal.
- `backend/strategies/{futures_margin,plan_pipeline,admission}.py` check contract dates, lot units and standalone margin for the acquisition and old contract together. Expiry-day increases need a verified cutoff. MCX increases remain blocked without a trusted tender window and separate permission.
- One MIS route run failed on the initial entry status. Repeating without a code change passed six cases. Earlier fixture setup failed to resolve the default database host and the SQLite override lacked a driver. Completed PostgreSQL runs used disposable databases and fake brokers. A final broker change between the last read and send remains possible. No settlement, delivery or automatic expiry liquidation was demonstrated.

| Command | Result |
|---|---|
| `PYTHON_DOTENV_DISABLED=1 timeout 120 .venv/bin/python -m pytest tests/strategies/test_execution.py::ExecutorRollSeamTests tests/strategies/test_futures_margin_expiry.py tests/strategies/test_futures_compiler.py tests/strategies/test_rolls.py tests/strategies/test_mis_policy.py tests/strategies/test_mis_squareoff_harness.py tests/strategies/test_mis_stale_exit.py tests/strategies/test_live_lane_gate.py tests/sdk/test_worker_protection.py -q -x --tb=short` | 145 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 180 .venv/bin/python -m pytest 'tests/integration/test_hosted_live_phase2a_routes_postgres.py::test_mis_exit_through_worker_route_and_writer[manual_buyback]' -q -x --tb=short --show-capture=no` | 1 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 180 .venv/bin/python -m pytest 'tests/integration/test_hosted_live_phase2a_routes_postgres.py::test_mis_exit_through_worker_route_and_writer' -q -x --tb=short --show-capture=no --disable-warnings` | 6 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 180 .venv/bin/python -m pytest 'tests/integration/test_hosted_live_phase2b_routes_postgres.py::test_futures_roll_releases_the_close_only_after_the_full_replacement' -q -x --tb=short --show-capture=no --disable-warnings` | 1 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 320 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2a_routes_postgres.py::test_mis_exit_through_worker_route_and_writer tests/integration/test_hosted_live_phase2b_routes_postgres.py::test_futures_roll_releases_the_close_only_after_the_full_replacement -q -x --tb=short --show-capture=no` | 7 passed on independent repeat |

## D · Market inputs and cadence

- `market-runtime/internal/service/{shard,types,service,redis,replay}.go` tag each shard and optionally retain 4,096 stream events. `shard_test.go` and `replay_test.go` exercise reconnect and queue loss.
- `backend/broker_api/orders/market_runtime_client.py` and `tests/broker_api/test_market_runtime_client.py` separate live subscriptions from replay and invalidate consumers with missing data.
- `backend/api/services/market_data.py` and `backend/api/routers/worker_market.py` check continuity before filtering symbols. `backend/strategies/cadence.py` previews a date against the session calendar.
- `sdk/python/kite_algo_worker/{hosted,cadence,client,async_client,endpoint_manifest}.py` expose a callback with declared lookbacks. `tests/sdk/test_cadence.py` and `tests/api/test_algo_worker_api.py` cover input readiness, identity and ordered SSE.

| Command | Result |
|---|---|
| `cd market-runtime && GOPROXY=off GOCACHE=/tmp/kite-a3-go-cache go test -count=1 -v ./internal/service/...` | 32 passed |
| `cd market-runtime && GOPROXY=off GOCACHE=/tmp/kite-a3-go-cache go test -count=1 -race ./internal/service/...` | 32 passed |
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/broker_api/test_market_runtime_client.py tests/api/test_alerts_market_ws.py::test_hub_tick_source_dispatches_two_ticks_without_redis_pubsub -q -x` | 16 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 75 .venv/bin/python -m pytest tests/sdk/test_cadence.py tests/sdk/test_hosted_bootstrap.py tests/sdk/test_worker_sdk.py tests/sdk/test_worker_sdk_async.py tests/api/test_algo_worker_api.py -k 'cadence or hosted_bootstrap or stream_ticks or market_tick_stream or tick_source_streams or ordered_stream' -q -x` | 32 passed outside sandbox after a teardown timeout |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 35 .venv/bin/python -m pytest tests/sdk/test_worker_sdk_contract_coverage.py tests/sdk/test_worker_sdk_async_parity.py tests/sdk/test_worker_sdk_transport_parity.py -q -x` | 12 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: .venv/bin/python -m pytest tests/sdk/test_cadence.py -q -x` | 8 passed |

Replay retention is opt-in. A crash can lose the unflushed tail. Refuse missing ranges. An initial cursor only establishes a baseline. A strategy must verify its history and warm up after any gap. These checks do not measure production throughput.

### Capacity and protection

`backend/strategies/{repository,supervisor}.py` reserve a finite-job slot when the API and supervisor both enable `HOSTED_SESSION_CAPACITY=1` with the same explicitly configured `HOSTED_SUPERVISOR_CONCURRENCY`. The switch defaults off. The lifecycle service and schema expose a session flag. Over-capacity activation or resume reports a conflict.

| Command | Result |
|---|---|
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 120 .venv/bin/python -m pytest tests/strategies/test_repository.py tests/strategies/test_supervisor.py -q -x --tb=short` | 79 passed |
| `PYTHONPATH=sdk/python SETUP_LOAD_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 90 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -x -s --tb=short` | 1 passed |

`tests/integration/test_setup_load_postgres.py` used a disposable ledger, two decision threads and 20 synthetic setups on x86_64 with 10 reported logical CPUs. Five streams ran at 2 Hz for three seconds then 4 Hz for three seconds. Five one-second intervals, five 1 Hz price events and five daily decisions shared the workers. Each callback committed a no-op. The table shows p50 / p95 / p99 / max in milliseconds. Set `SETUP_LOAD_UNPOOLED=1` for the initial cold-connection comparison.

| Measurement | Two pooled connections | Unpooled |
|---|---|---|
| All decisions | 54.896 / 168.862 / 223.167 / 228.053 | 304.205 / 638.975 / 821.222 / 821.222 |
| Tick to commit | 37.365 / 65.706 / 91.590 / 91.590 | 170.358 / 477.241 / 535.115 / 535.115 |
| Queue | 37.296 / 151.723 / 206.308 / 211.711 | 231.682 / 562.344 / 717.503 / 717.503 |
| Protection baseline | 0.193 / 0.303 / 0.409 / 0.999 | 0.279 / 0.406 / 1.075 / 1.359 |
| Protection under load | 0.208 / 0.585 / 1.061 / 1.339 | 0.251 / 0.610 / 1.059 / 3.602 |
| Offered / committed / blocked | 155 / 155 / 0 | 155 / 99 / 56 |
| CPU seconds / peak process RSS KiB | 0.957 / 102572 | 2.589 / 102452 |
| Ledger writes / drain time in ms | 310 / 0.245 | 198 / 0.321 |

**Capacity is unqualified.** Neither run missed the synthetic 10 ms protection deadline. Pooled protection p99 rose above the 10% tolerance. Unpooled tick p95 exceeded 250 ms. The benchmark includes scheduling jitter and a protection evaluation. It excludes broker execution, HTTP transport, separate hosted children, a full-session soak and recorded-peak replay.

### Clocks and event sources

`backend/api/services/hosted_lifecycle.py` and `sdk/python/kite_algo_worker/run_config.py` pass the earlier stop time into the [hosted clock example](../../examples/hosted_platform/autonomy/session_clock.py). The opt-in loop skips stale slots, checks the exchange date and reports child progress. Weekly and monthly defaults use Monday and the first day, with an explicit override for a different intended date. Custom bar readers must return the completed bar at the specified time.

| Command | Result |
|---|---|
| `PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 90 .venv/bin/python -m pytest tests/sdk/test_cadence.py tests/sdk/test_hosted_bootstrap.py tests/strategies/test_lifecycle_prepare.py tests/api/test_hosted_lifecycle_api.py -q -x --tb=short` | 71 passed |
| `PYTHON_DOTENV_DISABLED=1 ATTRIBUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest tests/integration/test_durable_strategy_attribution_postgres.py -k 'owned_recent_fills or paper_fold_attribution or late_fill_with_order_link' -q -x` | 4 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: .venv/bin/python -m pytest tests/sdk/test_events.py tests/sdk/test_cadence.py tests/sdk/test_session_decisions.py tests/sdk/test_worker_sdk_contract_coverage.py -q -x` | 23 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: .venv/bin/python -m pytest tests/api/test_hosted_execution_requests.py tests/strategies/test_attribution_service.py -k 'owned_work_snapshot or test_attribution_service' -q -x` | 27 passed |

[Event examples](../../examples/hosted_platform/autonomy/events.md) use `sdk/python/kite_algo_worker/events.py`. The worker executions route and schema expose optional recent fill feedback using `backend/strategies/{owned_events,attribution}.py`. The SDK persists a producer revision and edges. Fill polling covers at most 128 recent fills over 60 seconds. Stale data and overflow require reconciliation. Position deltas compare observed revisions. Fill and position feedback cannot request another proposal recursively.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: .venv/bin/python -m pytest tests/api/test_algo_worker_api.py tests/sdk/test_cadence.py tests/sdk/test_worker_sdk.py -k "worker_market_history or test_cadence or historical_candles" -q -x` passed 28 tests after the lookback update. The SDK checks expected completed slots and indicator alignment against a verified calendar. Only existing stored candles can fill gaps. Unsupported forming daily or MCX daily bars remain unavailable. A deliberately missing bar withheld the callback.

The integrated rerun of `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/options/ tests/strategies/ -q -x --tb=short -rs` passed 1,701 tests and 78 subtests in 300 seconds with the same one root-only skip. This includes F and G. Later shared-exit changes require separate verification.

## C · Controlled paper restart

- `backend/strategies/session_restart.py` validates cleanup and book evidence. `backend/api/services/hosted_lifecycle.py` rotates the token and session nonce on one retry. `repository.py` rechecks the bound grant at handoff. `session_decisions.py` recovers the last committed no-op checkpoint. `supervisor.py` isolates scratch directories and rediscovers the retried job while other children run.
- Only an opted-in paper market session with verified child death, no prior work, no exposure and unchanged authority may restart. Approval-based setups require no grant history. An autonomous paper grant must predate the job, remain valid and exclude shared funding or an individual loss stop. Uncertain work stays fenced. No change permits automatic live restart.

| Command | Result |
|---|---|
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 120 .venv/bin/python -m pytest tests/api/test_hosted_lifecycle_api.py tests/strategies/test_supervisor.py tests/strategies/test_supervisor_health.py -q -x --tb=short` | 87 passed |
| `PYTHON_DOTENV_DISABLED=1 HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -q -x --tb=short` | 27 passed |
| `PYTHON_DOTENV_DISABLED=1 SESSION_DECISION_PG_TEST=1 timeout 180 .venv/bin/python -m pytest tests/integration/test_session_decisions_postgres.py -q -x --tb=short` | 1 passed |

## H · Trigger and failure regression matrix

`tests/integration/test_autonomy_trigger_matrix_postgres.py` uses the disposable setup fixture from `test_setup_load_postgres.py` with separate identifiers. Each of 13 trigger types has a clean case and 12 injected faults. Cases use real session decisions, proposal persistence and a separate staged exit with a scripted venue. The worker, calendar, broker projections, restarts and outages are simulated. A clean run verifies those interfaces only. It does not establish end-to-end coverage for every product, OS restart, notifications, charges, Redis failure or concurrent kill-switch action.

- `PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: AUTONOMY_MATRIX_PG_TEST=1 timeout 180 .venv/bin/python -m pytest tests/integration/test_autonomy_trigger_matrix_postgres.py -q -x --tb=short --show-capture=no -o junit_family=legacy --junitxml=_local/autonomy/H-matrix.xml` passed 169 cases. The local report showed 143 frozen plans, 26 feedback no-ops, 195 scripted attempts, 182 acceptances and 195 fills with zero residual in the independent exit fixtures.
- `PYTHONPATH=sdk/python SETUP_LOAD_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 90 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -x -s --tb=short` passed its functional assertions. The repeat committed 155 decisions with tick p99 at 103.631 ms. Protection p99 rose from 0.624 to 1.266 ms, failing the relative latency goal again. Scheduled wake-up and evaluator time are combined in this measurement. Isolate both from event-loop lag and database waits during the full soak before changing deployment resources.

## B and C · Joint recovery and shared option positions

`tests/integration/test_autonomy_milestone_postgres.py` schedules an ETF contribution and a spread while a second setup holds the same contracts. The test interrupts proposal acknowledgement and writer receipt persistence. A later fill resolves the original ETF claim. Partial hedge fills of 40 and 35 release one 75-unit short. The first version held the exiting setup’s hedge until the other short closed. With independent release explicitly enabled and verified, the exiting setup finishes flat, the other spread retains +75/−75, and the ETF retains five units.

- `backend/options/protection/{staged_exit,shared_exit}.py` and `backend/options/execution/durable_store.py` verify peer holdings from fresh broker orders and positions, active bindings and attributed fills before claiming a sale. A five-second snapshot budget applies. The default is off. Only matching, unchanged two-leg spreads with complete same-day evidence are eligible.
- `backend/api/services/protection_runtime.py` reports a retained hedge for review. Ambiguity, open orders, changed quantity, prior alerts or expired evidence veto release. An external order could still race the final read. The simulated broker does not establish actual venue reconciliation.
- `tests/integration/test_live_options_c1_2_postgres.py` provides optional broker order history. `tests/options/test_staged_exit_backoff.py` exercises expiry before and after the claim and a failed recheck.

| Command | Result |
|---|---|
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 120 .venv/bin/python -m pytest tests/options/test_staged_exit_backoff.py tests/options/test_options_execution_durable_store.py -q -x --tb=short` | 29 passed |
| `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 180 .venv/bin/python -m pytest tests/integration/test_autonomy_milestone_postgres.py -q -x --tb=short --show-capture=no --disable-warnings` | 1 passed |
| `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 180 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -k "one_closed_short or cancelled_partial_short_exit or protection_caps_closes or holds_hedge_if_kite or concurrent_protection_triggers or live_exit_attempts_backup" -q -x --tb=short --show-capture=no --disable-warnings` | 13 passed |
| `PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: AUTONOMY_MATRIX_PG_TEST=1 timeout 180 .venv/bin/python -m pytest tests/integration/test_autonomy_trigger_matrix_postgres.py -q -x --tb=short --show-capture=no -o junit_family=legacy --junitxml=_local/autonomy/H-final.xml` | 169 passed on repeat |
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/options/ tests/strategies/ -q -x --tb=short -rs` | 1,702 passed, 78 subtests, one root-only skip during integration |

## E · Practice, owner actions and diagnostics

- `sdk/python/kite_algo_worker/practice.py` provides a trusted local runner, checksum-chained recordings, bounded file size and coverage checks. [Five offline recipes](../../examples/hosted_platform/autonomy/README.md) use `recipes.py` and `demo.py`. The fixtures exercise partial liquidity, rejections and delayed fills. They cannot qualify live-data practice.
- `backend/api/routers/{__init__,strategy_execution_diagnostics}.py` and `backend/api/services/execution_diagnostics.py` read recent evaluations for an authenticated job owner. The latest 20 evaluations can show claimed, accepted and filled timestamps, weighted prices and slippage. Direct send time is unknown. An app-recorded acknowledgement includes local handling time. Missing claim or plan linkage limits coverage.
- `frontend-next/components/settings/live-trading-panel.tsx` exposes the three account modes. The hosted authorization panel binds elective shared funding and individual stops. The strategy and options panels open intervention details. The job page exposes execution diagnostics. The two dedicated cards, associated component tests, query keys, API client and TypeScript types are included in the commands below.
- `PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/sdk/test_worker_practice.py -q -x` passed 12 tests. Five example runs ended with zero pending simulated orders. The spread recording produced identical output on replay.
- `.venv/bin/python -m pytest tests/integration/test_execution_diagnostics_postgres.py -q -x --tb=short --junitxml=/tmp/kite-e6-diagnostics.xml` passed two tests with dotenv disabled and only the disposable loopback database. Cross-owner, account and run checks used simulated orders.
- The combined UI check passed 50 tests in seven files. ESLint reported one existing unused `reset` in `hosted-options-panel.tsx`. TypeScript passed. The test configuration disables environment-file loading.

```sh
set -eu
cd frontend-next
config=$(mktemp /tmp/kite-phase-e.XXXXXX.mjs)
printf '%s\n' "import base from '/home/krishna/kite-algo/frontend-next/vitest.config.ts'; export default { ...base, envDir: false };" > "$config"
node_modules/.bin/vitest run --config "$config" features/strategies/components/execution-diagnostics-card.test.tsx features/strategies/components/manual-intervention-panel.test.tsx components/settings/live-trading-panel.test.tsx features/strategies/components/hosted-authorization-panel.test.tsx features/strategies/components/hosted-strategy-detail-page.test.tsx features/strategies/components/hosted-options-panel.test.tsx features/strategies/components/hosted-job-detail-page.test.tsx
node_modules/.bin/eslint features/strategies/components/execution-diagnostics-card.test.tsx features/strategies/components/execution-diagnostics-card.tsx features/strategies/components/manual-intervention-panel.test.tsx features/strategies/components/manual-intervention-panel.tsx components/settings/live-trading-panel.test.tsx components/settings/live-trading-panel.tsx features/strategies/components/hosted-authorization-panel.test.tsx features/strategies/components/hosted-authorization-panel.tsx features/strategies/components/hosted-job-detail-page.tsx features/strategies/components/hosted-options-panel.tsx features/strategies/components/hosted-strategy-detail-page.test.tsx features/strategies/components/hosted-strategy-detail-page.tsx features/strategies/hooks/keys.ts lib/hosted-strategies/api.ts lib/hosted-strategies/types.ts lib/platform/types.ts
node_modules/.bin/tsc --noEmit --incremental false
```

Run these commands from the repository root for the example reports.

```sh
set -eu
export PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1
folder=$(mktemp -d /tmp/kite-practice-XXXXXX)
for recipe in opening_range interval_vwap spread monthly_etf event_rebalance; do
  .venv/bin/python examples/hosted_platform/autonomy/demo.py "$recipe" --record "$folder/$recipe.jsonl" > "$folder/$recipe.json"
  .venv/bin/python -c 'import sys,json; d=json.load(open(sys.argv[1]));print(sys.argv[2],d["coverage"],len(d["evaluations"]),len(d["journal"]),len(d["pending"]))' "$folder/$recipe.json" "$recipe"
done
```

### Hosted paper capture

`sdk/python/kite_algo_worker/{hosted,practice_capture}.py` support explicit `practice_recording` for a single finite paper evaluation with an observed empty starting book. The recorder uses a private 8 MiB file in the retained job scratch directory and refuses overwrite. Missing data and overflow invalidate coverage. Keep the exact source with the tape. The host operator owns archiving and retention. Streaming capture and full historical portfolios remain outside this path.

`PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/sdk/test_worker_practice_capture.py tests/sdk/test_worker_practice.py tests/sdk/test_hosted_bootstrap.py -q -x --tb=short` passed 30 tests, including same-source replay, skipped live capture, mismatched scope and overflow.

### Owner review

- `backend/api/routers/strategy_owner_actions.py` and `backend/strategies/manual_intervention.py` require the reviewed generation and digest to match under lock when arming. A timely takeover remains available when evidence is missing. An immediate app exit still requires verified evidence.
- `backend/api/{routers,schemas}/strategies.py` and `backend/strategies/{admission,execution_authorization}.py` expose eligible code versions and legacy caps. A separate confirmation clears individual limits. The PUT refuses to restore a shared grant by clearing a limit. Revocation and a new authorization are separate actions.
- `PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/sdk/test_worker_practice_capture.py tests/sdk/test_worker_practice.py tests/sdk/test_hosted_bootstrap.py tests/sdk/test_session_decisions.py tests/sdk/test_cadence.py tests/sdk/test_events.py tests/sdk/test_worker_sdk_contract_coverage.py tests/sdk/test_worker_sdk_async_parity.py tests/sdk/test_worker_sdk_transport_parity.py tests/api/test_algo_worker_api.py tests/api/test_algo_worker_route_mounts.py -q -x --tb=short --show-capture=no -rs` reported 225 passed. Warnings include pre-existing unawaited async methods under `AlgoWorkerRepositoryMappingTests`. They are not evidence that those methods ran. New API cases use the async test class.

| Command | Result |
|---|---|
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 60 .venv/bin/python -m pytest tests/api/test_option_run_exit_api.py -q -x -k manual` | 5 passed |
| `PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 90 .venv/bin/python -m pytest tests/integration/test_option_run_owner_exit_postgres.py::test_manual_intervention_recovers_first_deadline_and_claim -q -x` | 1 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 60 .venv/bin/python -m pytest tests/strategies/test_execution_authorization.py -q -x` | 21 passed |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 60 .venv/bin/python -m pytest tests/strategies/test_execution_authorization.py tests/strategies/test_admission.py -q -x` | 130 passed |

## G · Linked roll review

`backend/strategies/rolls.py` now checks the purpose of the linked futures plan before comparing its contracts. `tests/api/test_strategy_owner_and_binding.py` originally supplied a standalone futures target and received HTTP 409 after the peer check. A real acquisition with its old-contract peer passed. The revised test also reproduced an HTTP 200 when the two IDs were reversed on a close plan. That request now fails along with a replaced peer or a mismatched quantity.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/api/test_strategy_owner_and_binding.py::ExecutionOwnerApiTests tests/api/test_strategy_owner_and_binding.py::RollReadApiTests tests/api/test_strategy_owner_and_binding.py::RollWriteApiTests tests/strategies/test_execution.py::ExecutorRollSeamTests tests/strategies/test_rolls.py tests/strategies/test_futures_compiler.py -q -x --tb=short --show-capture=no --disable-warnings` passed 71 tests. The original combined API run stopped at the standalone plan after 188 passes. See the final integration result below.

## B · Final owner interface checks

`tests/api/test_option_run_exit_api.py` uses independent SQLite connections to temporary files for the single threaded restart case. The other tests keep their in-memory fixtures. The production store, recovery behavior, timeouts and assertions are unchanged.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/strategies/test_execution_authorization.py tests/strategies/test_admission.py tests/api/test_hosted_execution_requests.py tests/api/test_option_run_exit_api.py tests/api/test_platform_routes.py -q --tb=short --show-capture=no -rs` reported 272 passed and one failure at `test_one_owner_post_closes_condor_after_restart`. The API returned `selling hedges` instead of `done`.

### Reproducing the polling race

The owner reduction uses the run-ledger planner without a broker position loader, so it bypasses the new shared hedge proof. The exit write, action completion and owner release already share a transaction. A single SQLite StaticPool connection allowed the poll to see the worker's uncommitted `exited` status, and a reader closing its session could roll that write back. A controlled 80 ms delay immediately after this UPDATE reproduced the exact failure at the GET assertion, `selling hedges` instead of `done`. With transaction isolation, the polling reader observes the completed commit. No extra sleeps or test retries were added to the suite.

### Verification

- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/api/test_option_run_exit_api.py -q --tb=short -k one_owner_post_closes_condor_after_restart` passed 1 before injection.
- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/api/test_option_run_exit_api.py -q --tb=short` passed 19 before injection and 19 in the first isolation check.
- Injected race command, only in the test process. Before the fixture change 1 failed at the reported assertion. With isolation 1 passed.

```sh
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -c '
import pytest, time
from sqlalchemy import event, Engine
@event.listens_for(Engine, "after_cursor_execute")
def pause_commit(conn, cursor, statement, params, context, executemany):
    if "UPDATE public.option_run_states" in statement and "exited" in params:
        time.sleep(0.08)
raise SystemExit(pytest.main(["tests/api/test_option_run_exit_api.py::test_one_owner_post_closes_condor_after_restart", "-q", "--tb=short"]))
'
```

- `git diff --check -- tests/api/test_option_run_exit_api.py` passed.
- Final scoped recovery fixture, using the same commands above, passed the injected race (1 in 8.34 s) and all 19 tests in 14.10 s. Only temporary SQLite databases used.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/strategies/test_execution_authorization.py tests/strategies/test_admission.py tests/api/test_strategy_owner_and_binding.py tests/api/test_hosted_execution_requests.py tests/api/test_option_run_exit_api.py tests/api/test_platform_routes.py -q -x --tb=short --show-capture=no -rs` passed 337 tests and 9 subtests twice after the corrections. The final run scoped the file-backed fixture to the one threaded recovery case and took 74.93 seconds. Both warnings concern SQLAlchemy's older `declarative_base` import.

## D3 · Protection timing breakdown

`tests/integration/test_setup_load_postgres.py` now reports time from scheduled wake-up to the start of the check and time spent in the evaluator separately. It still measures the full interval from scheduled wake-up through completion. Exceptions in the protection thread now fail the benchmark.

`PYTHONPATH=sdk/python SETUP_LOAD_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 90 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -x -s --tb=short` passed one functional test with one Alembic warning on disposable PostgreSQL. All 155 decisions committed, zero blocked, zero missed 10 ms deadlines. Tick commit p95 was 92.555 ms and p99 was 111.948 ms.

| Time in ms | Baseline p99 | Loaded p99 | Loaded maximum |
|---|---:|---:|---:|
| Scheduled wake-up to completion | 0.379 | 0.962 | 4.469 |
| Wake-up delay | 0.189 | 0.867 | 4.389 |
| Evaluator | 0.222 | 0.180 | 0.293 |

**Release check failed.** Total p99 increased by 154% against the 10% limit. Wake-up delay dominated this sample. Percentiles for the two components can occur on different iterations. The short test cannot identify a production bottleneck. Retain the total-time criterion and measure scheduling delay, event-loop delay and database waits on the deployment candidate during peak replay and a full session.

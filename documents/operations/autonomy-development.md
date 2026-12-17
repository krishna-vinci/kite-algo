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

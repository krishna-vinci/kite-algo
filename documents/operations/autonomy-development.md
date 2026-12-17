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

# Autonomy engineering and independent review · 18 December 2026

[The master plan](../plans/2026-12-17-autonomous-master-plan.md) owns the release decision. Baseline `feccdc4` on development. All tests here are isolated. Only the disposable PostgreSQL service at 127.0.0.1 port 15433 is allowed. No broker actions or deployment. Test selections overlap.

Independent reviewers inspected the committed diff from `81c2928` to `feccdc4` in parallel with engineering. The union covers 203 unique paths, including 59 test files. The file list and findings are retained locally in the review reports. The checks below distinguish reproduced issues, preventive controls and operational evidence still needed.

## B · Prevent stale loss forms from reopening closed lanes

The review reproduced a second tab saving an old open map after account closure. The regression also covers a client omitting the new field. An older lane-only client still has replacement semantics.

- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/api/test_platform_routes.py -q -x --tb=short --show-capture=no` passed 36 tests.
- `cd frontend-next && npx --no-install vitest run components/settings/live-trading-panel.test.tsx && npx --no-install eslint components/settings/live-trading-panel{,.test}.tsx lib/platform/types.ts && npx --no-install tsc --noEmit` passed five tests, lint and type checking. The first type check found an incomplete union narrowing. The mode guard fixed it.

## C · Verify restored broker and stream identity before session recovery

The opt-in restart path requires an account-scoped sample with a maximum lifetime of 15 seconds, further bounded by tick age. The five-second caller budget does not cancel an in-flight synchronous read. A second read cannot overlap it. A transient changed-credential probe gets at most two retries. Invalid identity and credential failures stay blocked. The Go runtime ignores callbacks from retired connections under its shard lock. Revalidation complements the separate persisted reconciliation checks. It cannot prevent a manual change after the last read.

- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/broker_api/ tests/platform/test_trading_readiness.py -q -x --tb=short --show-capture=no -rs` passed 223 tests and 7 subtests. 31 opt-in database cases skipped.
- `A1_ADMISSION_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/broker_api/orders/test_admission_postgres.py -q -x --tb=short --show-capture=no -rs` passed 19 before `test_option_stage_retries_only_with_durable_proof[True-None-True-False]` failed at line 638. The old `SimpleNamespace` has no `status` attribute required by `active_owner_exit` in the baseline. Left the unrelated fixture unchanged.
- `PLATFORM_TELEMETRY_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/broker_api/test_kite_session.py tests/integration/test_platform_telemetry_postgres.py -q -x --tb=short --show-capture=no` passed 16 on final probe code including row replacement in PostgreSQL.
- `cd market-runtime && go test ./internal/config/... ./internal/service/...` and `cd market-runtime && go test -race ./internal/config/... ./internal/service/...` passed both packages.

## B · Recheck option increases at handoff and invalidate outdated intervention consent

- backend/strategies/live_adapter.py attaches preflight to NRML option increases, including dependent releases.
- tests/strategies/test_live_limit_orders.py exercises writer callback refusal after late intervention and a clean release.
- backend/strategies/manual_intervention.py reports stale consent as unarmed. Explicit rearm requires current reviewed generation and digest, clean entered state and no conflicting action or incident.
- tests/api/test_option_run_exit_api.py checks stale review, duplicate arm, new generation rearm and preservation of a waiting incident.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/strategies/test_live_limit_orders.py tests/api/test_option_run_exit_api.py -k 'increase_rechecks_incident or arm_requires' -q --tb=short --show-capture=no` reproduced 4 failures before the fix. `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/strategies/test_live_limit_orders.py tests/api/test_option_run_exit_api.py -q -x --tb=short --show-capture=no` passed 64 tests and 11 subtests with 2 existing warnings. Two earlier runs passed 60 tests then failed a new fixture comparison because save_run normalizes nulls. Now compares persisted incidents on both sides of the rejected request.

## C · Refuse to drop a nonempty session ledger during rollback

- backend/alembic/versions/20261218_session_decisions.py takes an exclusive lock and refuses downgrade with any decision present.
- tests/integration/test_session_decision_rollback_postgres.py checks the empty rollback and refusal with a committed decision against a migrated disposable local PostgreSQL database.

`SESSION_DECISION_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/integration/test_session_decision_rollback_postgres.py -q -x --tb=short --show-capture=no` failed before guard, then passed 1 test with 1 existing warning. Empty downgrade exercised inside a rolled back transaction. Nonempty test seeds a no-op, the guard is independent of decision status.

No deployment, external services or order actions. Root coordinates broader suites and docs. Writer test exercises dispatch with a fake intent handler. It does not exercise an external venue.

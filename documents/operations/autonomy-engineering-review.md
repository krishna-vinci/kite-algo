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

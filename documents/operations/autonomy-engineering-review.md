# Autonomy engineering and independent review · 18 December 2026

[The master plan](../plans/2026-12-17-autonomous-master-plan.md) owns the release decision. Baseline `feccdc4` on development. All tests here are isolated. Only the disposable PostgreSQL service at 127.0.0.1 port 15433 is allowed. No broker actions or deployment. Test selections overlap.

Independent reviewers inspected the committed diff from `81c2928` to `feccdc4` in parallel with engineering. The union covers 203 unique paths, including 59 test files. The file list and findings are retained locally in the review reports. The checks below distinguish reproduced issues, preventive controls and operational evidence still needed.

## B · Prevent stale loss forms from reopening closed lanes

The review reproduced a second tab saving an old open map after account closure. The regression also covers a client omitting the new field. An older lane-only client still has replacement semantics.

- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/api/test_platform_routes.py -q -x --tb=short --show-capture=no` passed 36 tests.
- `cd frontend-next && npx --no-install vitest run components/settings/live-trading-panel.test.tsx && npx --no-install eslint components/settings/live-trading-panel{,.test}.tsx lib/platform/types.ts && npx --no-install tsc --noEmit` passed five tests, lint and type checking. The first type check found an incomplete union narrowing. The mode guard fixed it.

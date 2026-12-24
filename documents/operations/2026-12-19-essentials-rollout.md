# Essentials rollout · 19 December 2026

**Deployed 18:26:11–18:27:26 IST.** The API, strategy runner with Python SDK and frontend use `5003aa1b0298dd9e3f920cd70f561409199d3f1d`. The gateway was recreated from its existing `08422bf` image to attach to the new API network namespace. Market runtime remains on `08422bf`. PostgreSQL, Redis, backup and MCP services stayed running. No database migration was pending. Revision `20261218_setup_loss` was unchanged.

## Authorized reconciliation

The initial [release check](../../scripts/release.sh) found six active live option protection owners. All other release counts were zero. The owner authorized a backup and cleanup limited to those six records after verifying broker exposure and pending work. The browser's broker reads returned 401. The account-matched Kite portfolio read and the app's authenticated broker client confirmed zero net positions, orders and trades today. These reads do not establish past attribution or say anything about delivery holdings.

- Four runs created 11 December were already exited. Two had no run trades. The other two had incomplete per-run histories despite terminal status. Their contracts expired on 15 December, the account fills balanced on the affected contracts, and all corresponding orders were terminal. The old run histories remain unchanged. Do not count these as proof of per-strategy accounting.
- The two 16 December runs had zero remaining quantity per leg after the previously audited fill reassignment. Its destination was terminal. The staged exit receipt checks accepted the reassignment for the flat run. No pending stage, backup or active owner exit remained. This explains why the stricter exit preview alone still reported a residual.
- After a read-only rehearsal the app rechecked Kite, pending work, order projections, fill balances and ownership epochs. In one transaction, the existing lifecycle methods closed the two nonterminal runs and the [owner store](../../backend/options/protection/ownership.py) released protection for all six. Orders, trades and legs matched the originals before commit. No broker writes or journal reassignments. The release count returned to zero and both live run status counts for entered and exiting were zero.

## Release checks

- A private PostgreSQL dump, verified restore index, five tagged rollback images and matching Compose and gateway inputs are in the host rollback inventory `rollback-20261219-181940-5003aa1`. No restore was performed.
- Built only changed images from committed files. Used a scoped Compose invocation with the same service definitions, existing runtime settings passed in memory and pinned image tags. The normal release script also starts a broker login. This rollout preserved the existing session. The runner stopped first, then the API, gateway, frontend and runner came up in order. No force override of the release checks. Verified running image IDs, mounts, service environment, one writer and unchanged grant fingerprint.
- The API and packaged SDK passed network-disabled import tests with synthetic configuration. The first import correctly refused missing auth configuration. The running runner passed `python -B /app/supervisor_entrypoint.py --check-gateway` and user 10002 imported `ChildContext.ready_book` and `compare_replay`.
- Two post-deployment passes returned HTTP 200 for seven API routes and four pages. API routes were watchdog, readiness, telemetry, status, strategies, live settings and pending approvals. Pages were dashboard, options, strategies and portfolio. The host watchdog completed successfully at 18:28:34 IST. Protection reported OK with zero errors and no pending work.

### Focused tests

The first run reached six passes and a fixture error because the disposable PostgreSQL socket directory was missing. Relaunching on the dedicated test port with its private socket directory resolved it. **43 passed, six warnings**. The test server was stopped.

```sh
PGTZ=UTC HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short tests/ops/test_release.py tests/ops/test_release_postgres.py tests/strategies/test_reconciliation.py tests/integration/test_session_decision_recovery_postgres.py -x -rs --show-capture=no
```

## Before any live pilot

1. The watchdog still reports exposure. Seven nonzero NFO strategy projections dated 15–16 December and one NSE CNC projection dated 10 December belong to other setups. No account-position rows were nonzero. Reconcile these projections against their own fills, holdings and broker evidence before relying on them. None were edited.
2. NIFTY failed the [initial forward-price check](../../backend/broker_api/options/options_sessions.py#L341). The after-hours chain for the 22 December expiry returned no spot or strikes. Verify fresh spot, forward, strikes and quotes during the next session. MCX calendar remains unverified.
3. Retain the existing capacity limits. The protection timing gate, working-order rollback proof, five clean practice sessions per category and individually approved monetary proofs remain open. Live automatic restart stays disabled. No new grants, strategy starts, practice credit or trading authorization.

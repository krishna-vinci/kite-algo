# Autonomous platform rollout · 19 December 2026

**Deployed revision** `08422bf0ba0a154e16143138da54cfc87885fe74` from development, 00:30:16–00:31:16 IST. Krishna approved three migrations after the [OpenAlgo comparison](../research/2026-12-19-openalgo-high-value-gaps.md) and safety checks, with existing trading permissions preserved. No trading exercise, new grant, strategy activation or performance tuning was part of this release.

## Before the switch

- Checked for a verified NSE holiday, active leases, incomplete write claims, pending execution requests, open reductions and account closes, live flattening, bracket work, outstanding option actions and incomplete kill-switch activity. No active work blocked the switch. Existing schedules remain configured.
- Two old live option runs still showed `entered` and `exiting`. The six legs balanced in the stored run trades and imported fills. Older strategy projections still showed quantities. These records cannot establish current broker positions. No broker query or manual repair was performed. Reconcile before any new live pilot.
- Built five images from the committed source, verified revision labels and checked the API import with an isolated PostgreSQL configuration. Saved four previous image tags under `rollback-20261219-002818-2MBbpN` and a private database dump with a readable restore index. The gateway was new. No production restore or downgrade was attempted.
- Disposable PostgreSQL migration checks passed **5/5** with 10 warnings. Exact command follows.

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres SESSION_DECISION_PG_TEST=1 ACCOUNT_LOSS_PG_TEST=1 .venv/bin/python -m pytest -q --tb=short --disable-warnings tests/integration/test_session_decision_rollback_postgres.py tests/integration/test_account_loss_modes_postgres.py
```

## Deployment and evidence

Used `compose.yml`, `compose.worker.yml`, `compose.supervisor.yml` and `compose.backup.yml` together. Stopped the idle runner, started the market runtime and API, verified migration and authority, then brought up the gateway and frontend before restarting the runner. Used prebuilt images with `--no-deps --no-build --pull never`. PostgreSQL, Redis, backup and MCP containers were left in place.

| Check | Observation |
|---|---|
| Schema | `20261217_builder_launches` → `20261218_session_decisions` → `20261218_account_loss_modes` → `20261218_setup_loss`. Verified head and legacy cap mapping. Existing caps including zero became automatic, absent caps became disabled. |
| Permissions | Before and after snapshots matched on live lanes, account caps, live grants, strategy authorization and default modes, status and live schedules. Write-claim and live-request counts and most recent update times were unchanged. |
| Service health | All five containers healthy with matching revision labels. `docker exec kite-strategy-runner python -B -m backend.strategies.supervisor_health` returned healthy. |
| Owner API | Seven HTTP 200 responses under `/api/` for `platform/watchdog`, `platform/readiness`, `platform/telemetry`, `platform/status`, `strategies`, `platform/live-settings` and `strategies/approvals/pending`. The former watchdog 404 is resolved. |
| Frontend | Dashboard, options, strategies and portfolio returned HTTP 200. This checks route availability only. |
| Worker boundary | From the runner image, a process using child UID 10002 imported the SDK helper and received the expected 403 on `GET /` through the private socket served by UID 10003. The supervisor itself runs as root. An isolated preflight with the default Docker restrictions failed to create a Bubblewrap namespace. Live session restart remains off. No sandbox constraint was relaxed. |

## Watchdog

Switched the existing minute timer to the matching monitor via the user service drop-in `~/.config/systemd/user/kite-algo-watchdog.service.d/20-autonomy.conf` setting `KITE_AUTONOMY_WATCHDOG=1`. The 00:34 and 00:35 checks exited successfully. The old route incident cleared. The monitoring endpoint reported protection OK, outstanding recorded exposure and no pending work. NSE, BSE, NFO and BFO were closed. MCX was unverified on both samples. The notification service accepted the calendar alert on the second sample. Phone receipt for this alert is unconfirmed. The monitor has no order authority.

If a separately authorized rollback restores the previous API without this route, revert the monitor setting to `0` and reload the user systemd manager. Check for unresolved work and nonempty decision and loss tables before considering any schema change. Never restore an old snapshot over newer trading records.

## Remaining gates

Healthy services do not establish broker flatness or autonomous recovery. Verify broker reconciliation, isolated recovery, watchdog delivery to the owner and rollback before relying on them. Verify MCX before depending on its calendar. Preserve the [master plan](../plans/2026-12-17-autonomous-master-plan.md) capacity and protection criteria. The 20-setup test remains unresolved. This release earns zero practice sessions and authorizes no real-money proofs.

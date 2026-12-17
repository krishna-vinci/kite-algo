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

## B · Persist single backup intent and reconcile qualified short-only baskets

- `backend/options/protection/backup_stop.py` records one deterministic index alert intent under the run lock before create, recovers lost acknowledgements by name, rechecks the complete basket, tracks triggers and controls retirement. The production adapter lacks a qualified child-ID mapping. The environment switch alone cannot create a broker alert. Legacy post-delete evidence cannot expire into an empty next-day book.
- `backend/options/protection/backup_basket.py` (new) verifies a fixed-direction short-only basket, owner, book and physical receipts. Rejects working orders, withheld fills, mismatched positions, attribution and ownership. Records confirmed order links, fills and retirement atomically.
- `backend/api/services/protection_runtime.py` sends durable backup-trigger obligations through the existing owner claim and staged exit even if current quotes no longer trigger the rule.
- `backend/execution/reduction/account_close.py` isolates all symbols of unresolved baskets.
- `tests/options/test_backup_stop.py` exercises fake qualification, rollback, lost create, tampering, ambiguous child IDs, working LIMITs, incomplete ingestion, cross-day legacy evidence and mixed outcomes.
- `tests/execution/reduction/test_account_close.py` supplies explicit alert inventory for prior branch fixtures and covers isolated and account-wide refusal. The first combined run stopped after 71 passes in `test_account_close_drive_remaining_branches[expired_unknown]` because the pre-existing mock store supplied no inventory for the Phase B guard.
- `tests/integration/test_hosted_live_phase2b_protection_postgres.py` recovers a lost create and a rejected broker child against migrated PostgreSQL with a fake qualified venue. A subsequent poll did not send another order.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/options/test_backup_stop.py tests/execution/reduction/test_account_close.py tests/sdk/test_worker_protection_runtime.py -q -x --tb=short --show-capture=no` passed 122 tests, one SQLAlchemy warning. Earlier standalone backup check passed 21 after adding a fake user ID before simulated response loss.


`PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 180 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -k 'rejected_ato_child or live_exit_attempts_backup_stop' -q -x --tb=short --show-capture=no --disable-warnings` passed 6 tests, 38 deselected, 8 warnings. Earlier `-k rejected_ato_child` passed once.

## E · Record and replay bounded paper clock and ordered stream sessions

- `sdk/python/kite_algo_worker/cadence.py` reports typed session decisions to the opt-in paper observer and records inbound ordered ticks and feed or clock gaps. The optional `mode="full"` stream requests depth. Unrecorded cadence callers keep their existing behavior.
- `sdk/python/kite_algo_worker/practice_capture.py` records one ordered tick or built-in clock session with an initially flat paper book and no prior session cursor. It pins the version, captures typed callback inputs, hashes complete proposal terms and state, and records observed execution-request status. Arbitrary response data, state values and scope identifiers stay off tape.
- `sdk/python/kite_algo_worker/practice_session_replay.py` runs the same hosted source and cadence callback against the tape, rederives state and proposal fingerprints, and uses the local fill model only for matching requested plans.
- `sdk/python/kite_algo_worker/practice.py` recognizes cassette session frames, checks full proposal fingerprints on new tapes, retains old target fingerprint checks on old tapes, and refuses simulated outcomes for unmodeled protection or explicit order instructions. Scope includes contribution-period validation and repeated period refusals in the local fill adapter.
- `backend/strategies/practice_retention.py` reserves the per-attempt budget under a workspace lock. It prunes only the tape registered after confirmed cleanup, using an inode check and refusing symlinks. The defaults are 256 MiB and seven days.
- `backend/strategies/supervisor.py` enforces the reservation before spawn and registers completion only for confirmed process cleanup.
- `tests/sdk/test_worker_practice_capture.py` proves tick and clock parity from the hosted cadence, distinct observed and simulated fills, overflow, disconnection, privacy and complete proposal fingerprints.
- `tests/strategies/test_practice_retention.py` proves atomic quota, expiry only after cleanup, preservation of replaced link targets and the paper-only capture scope.
- `examples/hosted_platform/autonomy/paper_session_capture.py` provides an executable hosted example using a pinned instrument and full-depth ordered feed.
- `examples/hosted_platform/autonomy/README.md` documents setup, storage and replay coverage boundaries.

### Verification

```sh
PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: .venv/bin/python -m pytest tests/sdk/test_worker_practice_capture.py tests/sdk/test_worker_practice.py tests/sdk/test_cadence.py tests/sdk/test_hosted_bootstrap.py tests/sdk/test_session_decisions.py tests/strategies/test_practice_retention.py tests/strategies/test_supervisor.py -q -x --tb=short
```

103 passed in 4.84 seconds. These tests use fake market, worker API and paper request surfaces. The ordered example delivered and requested one target once, rederived three callback states, simulated a later fill of two units and retained the paper response as queued. A changed state fingerprint failed coverage. A deliberate feed gap left the tape incomplete. The clock test rederived three committed slots without using the real wall clock.

`git diff --check` passed over tracked E paths. Confirmed no real broker, deployment, credentials, containers, production DB or `.env*` access.

A genuine paper market session and the user's separate live-adapter evidence are pending. Direct event loops, custom clock readers, large multi-session archives, forming lookback bars, restart stitching and authoritative paper execution fills remain outside this adapter. A pending simulated order or unsupported explicit execution term cannot produce complete modeled-execution coverage. Workspace quota applies to the managed recording files only. An ambiguous process cleanup keeps its budget charged and original evidence available for review.

## B · Resolve the current quote client at the rate limit slot

- `backend/market/sources/kite_source.py` keeps one quote limiter and protection priority. A batch groups requests by client factory. The factory resolves the broker client when the batch reaches its slot, so a protection read does not inherit the previous batch's broker session.
- `tests/market/test_sources.py` reproduces a newer protection request queued behind an older ordinary request and asserts each returns its own quote.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/market/test_sources.py -q -x --tb=short` passed 14 tests with one SQLAlchemy warning. The initial SQLite override stopped after 10 passes because the checkout lacks aiosqlite. The successful run used fake clients and no database connection or external quotes.

## A · Isolate hosted children behind a private worker socket

- backend/strategies/supervisor_process.py selects an explicit hosted isolation mode and rejects unknown values before launch.
- backend/strategies/supervisor_isolation.py builds the namespace launch and starts a private loopback bridge to a fixed worker-only Unix socket. It accepts only a hosted SDK entrypoint and refuses missing or unusable prerequisites. No retry in plain mode.
- documents/operations/worker-gateway.nginx.conf provides a sample dedicated nginx listener on a private Unix socket. Restricts normalized routes to the two worker API prefixes. The backend still authenticates and checks each operation. The upstream must point only to the trusted application.
- tests/strategies/test_supervisor_process.py covers bad configuration and a real Linux namespace running a synthetic Python worker. It verifies read-only source, writable own scratch, hidden synthetic sibling and secret files including a symlink, absence of a synthetic supervisor variable, blocked host loopback, success on a mock authenticated worker route and denial of a private route by the mock gateway.

### Commands and evidence

- `HOSTED_ISOLATION_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/strategies/test_supervisor_process.py -k isolat -q -x --tb=short --show-capture=no` — 2 passed, 8 deselected during development.
- `HOSTED_ISOLATION_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/strategies/test_supervisor_process.py tests/strategies/test_supervisor.py -q -x --tb=short --show-capture=no` — final 56 passed, 1 skipped (existing root-only uid drop). First run with resource limits excluded also passed. With all production limits the shared test UID hit EAGAIN creating a namespace, yielding 1 failure, 8 passed, 1 skipped. A local bwrap probe reproduced it with both 128 and 1024 per-UID tasks while the login UID had over 1600 tasks. The final test excludes only RLIMIT_NPROC. Production retains all limits.
- `git diff --check -- backend/strategies/supervisor_process.py tests/strategies/test_supervisor_process.py` — clean.

### Release prerequisites

Default stays off. The current default runner image and compose do not provision this opt-in profile. Require a clean dedicated Linux runtime (no secrets in Python/system libraries), dedicated low-use child UID/GID, Python 3.11+ under /usr/bin or /usr/local/bin with the SDK installed or a trusted standalone SDK path, timezone data, /usr/bin/bwrap supporting --disable-userns and /usr/bin/socat. User/PID/network namespaces and unprivileged bind mounts must be permitted. Use a private gateway directory controlled by the gateway operator. The dedicated socket must not serve the unrestricted backend. The worker can directly use the socket inside its namespace. Test the nginx example against a synthetic app first, then configure HOSTED_SUPERVISOR_CHILD_ISOLATION=bwrap and HOSTED_SUPERVISOR_WORKER_SOCKET=/run/kite-worker/api.sock on the isolated runner. Failure terminates the launch without executing a plain worker.

No nginx binary installed locally. Nginx syntax, actual route denial, WebSockets, API authentication against the real service, numerical packages, separate UID under production limits and deployment performance remain unqualified. The fixture tests the isolator against a fake gateway and fake SDK. Additional processes count against the shared worker UID. Unknown worker-UID processes (including active wrappers or relays) can defer the conservative orphan scan until they exit. No claim of complete hostile-code hardening or runtime rollout. No changes to host settings, external requests, container operations, production or broker access.

## C · Require published ticks on every subscribed replacement stream

`PLATFORM_TELEMETRY_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/broker_api/test_kite_session.py tests/integration/test_platform_telemetry_postgres.py -q -x --tb=short --show-capture=no` passed 17 tests. `cd market-runtime && go test -race ./internal/config/... ./internal/service/...` passed both packages. This exercises simulated stream state, a superseded publication and a wake-up with no delivery holdings. A fresh stream cannot prove that every subscribed instrument recently traded.

## E · Guide setup review and measure intervention deadlines from server time

- `frontend-next/features/strategies/components/hosted-setup-guide.tsx` combines the saved code version and declared permissions, static readiness, schedule and next planned time, latest paper run and grant evidence. It links to the existing editing and run surfaces and displays a source comparison if a newer version is available.
- `frontend-next/features/strategies/components/hosted-strategy-detail-page.tsx` mounts the checklist as the Setup tab in the existing strategy view.
- `frontend-next/features/strategies/components/run-now-dialog.tsx` reuses the launch dialog while pinning the checklist practice action to paper and finite. Confirmation remains explicit. The original header action retains its mode.
- `frontend-next/features/strategies/components/hosted-strategy-detail-page.test.tsx` checks pinned source review, the configured trigger, the permission link and the confirmed paper payload.
- `backend/api/routers/strategy_owner_actions.py` adds a UTC observation timestamp to the authorized intervention response.
- `backend/strategies/manual_intervention.py` indicates when an otherwise incident-free run needs re-arming after its structure changes. The existing generation and digest checks still bind the action.
- `frontend-next/lib/hosted-strategies/types.ts` carries the additive timestamp and re-arm state.
- `frontend-next/features/strategies/components/manual-intervention-panel.tsx` uses server time and local monotonic elapsed time for the countdown. It requests review of the changed generation before re-arming.
- `frontend-next/features/strategies/components/manual-intervention-panel.test.tsx` exercises browser clock skew and re-arming the reviewed replacement generation.
- `tests/api/test_option_run_exit_api.py` checks the UTC timestamp and changed-generation response through the actual API.

### Verification

Run in `frontend-next`.

- `npx vitest run features/strategies/components/hosted-strategy-detail-page.test.tsx features/strategies/components/manual-intervention-panel.test.tsx features/strategies/components/hosted-options-panel.test.tsx features/strategies/components/hosted-job-detail-page.test.tsx features/strategies/components/execution-diagnostics-card.test.tsx` passed all 38 tests across five files.
- `npx eslint features/strategies/components/hosted-setup-guide.tsx features/strategies/components/hosted-strategy-detail-page.tsx features/strategies/components/hosted-strategy-detail-page.test.tsx features/strategies/components/manual-intervention-panel.tsx features/strategies/components/manual-intervention-panel.test.tsx features/strategies/components/run-now-dialog.tsx lib/hosted-strategies/types.ts && npx tsc --noEmit` passed after correcting the runner check's status literal.

Run from the repository root.

- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/api/test_option_run_exit_api.py -q -x --tb=short` passed all 19 tests with two existing SQLAlchemy warnings. The fixtures use temporary SQLite and fake broker boundaries.
- `git diff --check` passed for the E paths.

The checklist does not evaluate arbitrary Python triggers from the browser. The observed next time is the scheduler's planned occurrence. Data readiness and safe execution still require paper evidence. A live-scoped setup requires a separate paper setup with the same source for practice. Session practice goes through the existing paper schedule. No new live launch or permission is issued by the checklist. The intervention deadline remains subject to server authority and transport delay. Older servers without the new observation field retain browser-clock fallback.

Platform reference update for the root commit. Add that the hosted Setup tab collects the immutable version, static source check, configured trigger and next planned occurrence alongside the applicable grant and paper run. The checklist practice action pins a finite paper launch through the existing run API. Manual intervention uses the API observation timestamp and rechecks the generation and digest when arming again after an adjustment.

## F · Protect settled delivery inventory and corporate action confirmations

- backend/strategies/delivery.py caps hosted sales at broker realised_quantity and settled, authorised, unencumbered quantity after reserving peer shares. Short holdings and duplicate ISIN rows refuse.
- backend/strategies/corporate_actions.py stores the latest verified snapshot alongside the prior basis and refuses confirmations overtaken by new observations.
- tests/strategies/test_delivery.py covers Demat availability, peer reservation and duplicate holdings.
- tests/integration/test_hosted_live_phase1_postgres.py updates the fake holding evidence.
- tests/execution/reduction/test_executor_postgres.py checks a second credit blocks the stale confirmation without changing attribution.

`PYTHON_DOTENV_DISABLED=1 A1_EXECUTOR_PG_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 240 .venv/bin/python -m pytest tests/strategies/test_delivery.py tests/integration/test_hosted_live_phase1_postgres.py tests/execution/reduction/test_executor_postgres.py -k "corporate_action or cnc_sell_checks_kite_at_handoff or test_delivery" -q -x --tb=short --show-capture=no --disable-warnings` passed 19, 169 deselected, 6 warnings. First run found fixture contamination from the new case. Added explicit new-case dismissal and projection reset to the test.

## G · Verify MIS token ownership and alert on missing futures expiry dates

- backend/strategies/expiry_policy.py computes remaining days on IST dates and escalates unknown peer deadlines. Notification overrides are per invocation.
- backend/strategies/rolls.py binds one acquisition to its exact corresponding later contract and exposes a per-call notification override.
- backend/strategies/futures_margin.py requires matching venue, exact positive lot counts and no increase on either contract's expiry date.
- backend/strategies/mis_squareoff.py verifies unique MIS ownership and matching broker token before using broker quantity.
- backend/api/services/expiry_watch.py supplies the owner notifier, suppresses only successful expiry alerts on the current IST date.
- backend/app/background.py only _expiry_watch_loop import and machine construction, wiring that notifier.
- tests/strategies/test_futures_margin_expiry.py adds cutoff, venue and missing-peer coverage.
- tests/strategies/test_mis_squareoff_harness.py exercises token drift.
- tests/sdk/test_expiry_watch.py verifies notification suppression and mocks all owner transport.
- tests/integration/test_futures_rolls_postgres.py adds explicit peer expiry to far-future fixture.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 150 .venv/bin/python -m pytest tests/strategies/test_futures_margin_expiry.py tests/strategies/test_rolls.py tests/strategies/test_mis_squareoff_harness.py tests/sdk/test_expiry_watch.py tests/api/test_strategy_owner_and_binding.py::RollWriteApiTests tests/api/test_strategy_owner_and_binding.py::ExecutionOwnerApiTests::test_a_roll_is_opened_by_its_approved_acquisition_plan -q -x --tb=short --show-capture=no --disable-warnings` passed 64, 2 warnings.
`PYTHON_DOTENV_DISABLED=1 FUTURES_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 240 .venv/bin/python -m pytest tests/integration/test_futures_rolls_postgres.py::TestMarginAndExpiry -q -x --tb=short --show-capture=no --disable-warnings` passed 3, 4 warnings.
`PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 240 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2a_routes_postgres.py::test_mis_exit_through_worker_route_and_writer -q -x --tb=short --show-capture=no --disable-warnings` passed 6, 20 warnings.

## B · Require exact disarm and same-day retirement evidence

## B follow-up

- backend/options/protection/backup_stop.py records known not_sent on a failed second preflight inside the run lock, separate from a possibly transmitted create. Enabled triggers commit the exit obligation, re-read exact identity, user, payload and unique name, then disarm before waiting on children. History is checked even if trigger counters lag. A lost DELETE reply cannot release exits without evidence. For both legacy alerts and qualified untriggered baskets, the deletion and broker checks must remain in one IST daily book.
- tests/options/test_backup_stop.py covers failed second preflight, history-only trigger with lost DELETE reply, and a qualified basket DELETE spanning midnight, alongside the existing legacy history outage rollover case.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/options/test_backup_stop.py tests/execution/reduction/test_account_close.py tests/sdk/test_worker_protection_runtime.py -q -x --tb=short --show-capture=no` passed 125, 1 warning. Previous run 124 before adding the midnight regression.
`PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 180 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -k 'rejected_ato_child or live_exit_attempts_backup_stop' -q -x --tb=short --show-capture=no --disable-warnings` passed 6, 38 deselected, 8 warnings. This invocation started before the last timestamp placement change, which is exercised by the 125-test run above.

Raw Kite remains unqualified. An enabled trigger requires exact owned basket readback before disarming. Missing post-delete history on a triggered alert, unreadable evidence, or inability to disarm holds the obligation for review. No real services, owner notifications, broker or funds.

## G · Keep proven roll exits available through expiry warnings

## G follow-up

- backend/strategies/expiry_policy.py sends expiry warnings without revoking the old-contract reduction after proof, even if replacement proof wins during evaluation.
- backend/strategies/rolls.py serializes state transitions with a row lock and limits only expiry-driven stalling to pre-release states.
- backend/strategies/plan_pipeline.py timestamps funding at the start of broker reads, for both cash/futures and options.
- backend/strategies/admission.py refuses future and stale evidence for live increases, preserving existing refusal codes.
- backend/strategies/reservations.py checks the lower age bound inside option reservation claims.
- backend/strategies/live_adapter.py checks the lower age bound at the staged funding gate.
- tests/strategies/test_futures_margin_expiry.py exercises an expiry check concurrent with fill proof, a repeated warning and completion.
- tests/strategies/test_admission.py verifies slow separate contract reads and rejection of future timestamps.
- tests/strategies/test_live_submission_store.py rejects future staged funding evidence.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 180 .venv/bin/python -m pytest tests/strategies/test_futures_margin_expiry.py tests/strategies/test_rolls.py tests/strategies/test_admission.py tests/strategies/test_live_submission_store.py tests/strategies/test_reservations.py tests/sdk/test_expiry_watch.py -q -x --tb=short --show-capture=no --disable-warnings` passed 204 and 15 subtests, 1 warning.
`PYTHON_DOTENV_DISABLED=1 FUTURES_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 240 .venv/bin/python -m pytest tests/integration/test_futures_rolls_postgres.py::TestMarginAndExpiry tests/integration/test_futures_rolls_postgres.py::TestRollInvariant -q -x --tb=short --show-capture=no --disable-warnings` passed 7, 8 warnings.

Platform reference text. Expiry alerts preserve a fully proven old-contract release, including a fill racing the deadline. Freshness of live funding evidence is measured from the beginning of the broker reads, and future-dated funding is refused. No changes to grants or live rollout. No live notifications, orders or funds.

Caller checks. backend/strategies/plan_pipeline.py:517–526 samples the earlier clock for daily-loss evidence only. Admission runs after the margin read and takes its own UTC timestamp at backend/strategies/admission.py:1088. The reservation at plan_pipeline.py:644 receives no pinned time and samples again after the account lock in reservations.py:321. backend/strategies/live_service.py:303–334 and 926–961 pass read evidence or a staged funding callback into the adapter. The production clock is a function, sampled again after the reads in live_adapter.py:1404 and 1585. No earlier timestamp is reused as a funding verdict time.

The second stall caller is the owner API in backend/api/routers/strategies.py:1724. It keeps the existing ability to stall any open roll. Only the expiry caller passes before_release_only=True. After distinguishing those callers, `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 180 .venv/bin/python -m pytest tests/strategies/test_futures_margin_expiry.py tests/strategies/test_rolls.py tests/strategies/test_admission.py tests/strategies/test_live_submission_store.py tests/strategies/test_reservations.py tests/sdk/test_expiry_watch.py tests/api/test_strategy_owner_and_binding.py::RollWriteApiTests -q -x --tb=short --show-capture=no --disable-warnings` passed 207 and 15 subtests, 2 warnings. The previous 7 PostgreSQL tests exercised the same acquisition guard before that owner-only default was restored.

## A · Exercise the worker gateway over HTTP and WebSocket

### Changed files

- `documents/operations/worker-gateway.nginx.conf` explains the three upstream placements. Compose maps host 18777 to finance-app 8777. The sandbox loopback relay on 8777 connects to the UNIX socket independently.
- `tests/ops/test_worker_gateway.py` runs the checked-in gateway policy using real nginx and a synthetic loopback HTTP/WebSocket server with an OS-assigned ephemeral port. The fixture substitutes the UNIX socket location in a temporary directory and both upstream ports. It checks both worker route prefixes, denied non-worker routes, normalized upstream host, stripped cookies and spoofable forwarding headers, preserved worker authorization, WebSocket status 101 and an actual text frame.

### Verification

Downloaded Debian nginx 1.22.1 into the ignored local evidence area using `mkdir -p _local/autonomy/gateway-binaries && cd _local/autonomy/gateway-binaries && apt-get download nginx`. Extracted it there using `dpkg-deb -x nginx_1.22.1-9+deb12u12_amd64.deb .`. No system package was installed and no process was started outside the test fixture.

```sh
HOSTED_WORKER_GATEWAY_NGINX="$PWD/_local/autonomy/gateway-binaries/usr/sbin/nginx" PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/ops/test_worker_gateway.py -q -x --tb=short -rs
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/ops/test_worker_gateway.py -q -rs
git diff --check -- documents/operations/worker-gateway.nginx.conf tests/ops/test_worker_gateway.py
```

The opt-in run passed one test. The default run skipped one test without starting a server. The diff check passed.

### Evidence boundary

This check exercises the gateway against an application stub on loopback. It leaves bwrap capability, runner socket access and real platform route authorization to their separate checks. No production port, container, application credentials, database or orders were touched.

## F · Revoke obsolete holdings evidence before confirming share adjustments

## F follow-up

- backend/strategies/corporate_actions.py clears the latest observation on a missing, ambiguous or invalid holding, invalid trade evidence, or a pending conversion. It preserves the historical basis and advances the observation timestamp under the share lock, preventing older polls from restoring the invalidated evidence. The writer-side observation now also passes a successful empty result through invalidation. Confirmation requires a matching observation no more than 120 seconds old, never in the future.
- tests/execution/reduction/test_executor_postgres.py uses current confirmation times and exercises stale and future observations, disappearance, a discrepancy, reordered delivery and a second credit without changing attributed units.

`PYTHON_DOTENV_DISABLED=1 A1_EXECUTOR_PG_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 240 .venv/bin/python -m pytest tests/execution/reduction/test_executor_postgres.py -k "corporate_action" -q -x --tb=short --show-capture=no --disable-warnings` passed 7, 136 deselected, 5 warnings on both runs including the final future-timestamp regression.

Platform reference text. Confirming a suspected split or bonus requires a matching Kite holding no more than 120 seconds old. Absent or invalid holdings revoke the latest observation immediately. A failed holdings request cannot advance freshness. The 120-second choice covers two default account-ingest periods (backend/app/background.py:99–103). Slower custom schedules can leave confirmation unavailable between polls. No extra broker request at confirmation, external owner alert, deployment, funds or live action.

# Autonomy engineering and independent review · 18 December 2026

[The master plan](../plans/2026-12-17-autonomous-master-plan.md) owns the release decision. Baseline `feccdc4` on development. Execution tests use isolated fixtures. Only the disposable PostgreSQL service at 127.0.0.1 port 15433 is allowed for tests. Stage 6i includes read-only health checks and a real phone test. Stage 6j includes a passive timing capture. No broker actions or deployment. Test selections overlap.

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

No deployment, external services or order actions. Writer test exercises dispatch with a fake intent handler. It does not exercise an external venue.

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

Isolation stays opt-in. The supervisor overlay now builds both the runner with bubblewrap and socat and an unprivileged nginx gateway. The gateway shares the API network namespace for its loopback upstream. Its only listener is the Unix socket on a dedicated volume mounted read-only to the runner. The runner waits for a denied-route health check. Keep the gateway and API together when recreating the API network namespace. Rebuild both images if changing the child GID and verify the existing volume permissions still match.

For a practice deployment set `HOSTED_SUPERVISOR_CHILD_ISOLATION=bwrap` on the runner before the first child. When the runner receives `HOSTED_LIVE_SESSION_RESTART=1`, it selects bwrap automatically and refuses explicit off. Configure the API gates separately. The runner probes its actual sandbox as the child UID before claiming work. It requires Python, a socat connection through the private socket and a 403 on the default route. A failed probe stops startup. No host gateway or host binary installation is required.

Deployment proof remains open. The kernel, container seccomp and host security policy must permit unprivileged user, PID and network namespaces and the sandbox bind mounts. Keep live recovery disabled if these fail. Do not grant privileged mode or disable host protections. Verify the worker HTTP and WebSocket allowlist, sibling isolation and a crash/restart on the actual stack with synthetic resources before qualification.

At this checkpoint no nginx binary was installed locally. The later gateway fixture covers syntax, route denial and WebSocket transport. Real application authentication through that gateway, numerical packages, separate UID under production limits and deployment performance remain unqualified. The fixture tests the isolator against a fake gateway and fake SDK. Additional processes count against the shared worker UID. Unknown worker-UID processes (including active wrappers or relays) can defer the conservative orphan scan until they exit. No claim of complete hostile-code hardening or runtime rollout. No changes to host settings, external requests, container operations, production or broker access.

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

The hosted Setup tab collects the immutable version, static source check, configured trigger and next planned occurrence alongside the applicable grant and paper run. The checklist practice action pins a finite paper launch through the existing run API. Manual intervention uses the API observation timestamp and rechecks the generation and digest when arming again after an adjustment.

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

- backend/options/protection/backup_stop.py records known not_sent on a failed second preflight inside the run lock, separate from a possibly transmitted create. Enabled triggers commit the exit obligation, re-read exact identity, user, payload and unique name, then disarm before waiting on children. History is checked even if trigger counters lag. A lost DELETE reply cannot release exits without evidence. For both legacy alerts and qualified untriggered baskets, the deletion and broker checks must remain in one IST daily book.
- tests/options/test_backup_stop.py covers failed second preflight, history-only trigger with lost DELETE reply, and a qualified basket DELETE spanning midnight, alongside the existing legacy history outage rollover case.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/options/test_backup_stop.py tests/execution/reduction/test_account_close.py tests/sdk/test_worker_protection_runtime.py -q -x --tb=short --show-capture=no` passed 125, 1 warning. Previous run 124 before adding the midnight regression.
`PYTHON_DOTENV_DISABLED=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 180 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -k 'rejected_ato_child or live_exit_attempts_backup_stop' -q -x --tb=short --show-capture=no --disable-warnings` passed 6, 38 deselected, 8 warnings. This invocation started before the last timestamp placement change, which is exercised by the 125-test run above.

Raw Kite remains unqualified. An enabled trigger requires exact owned basket readback before disarming. Missing post-delete history on a triggered alert, unreadable evidence, or inability to disarm holds the obligation for review. No real services, owner notifications, broker or funds.

## G · Keep proven roll exits available through expiry warnings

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

Expiry alerts preserve a fully proven old-contract release, including a fill racing the deadline. Freshness of live funding evidence is measured from the beginning of the broker reads, and future-dated funding is refused. No changes to grants or live rollout. No live notifications, orders or funds.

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

- backend/strategies/corporate_actions.py clears the latest observation on a missing, ambiguous or invalid holding, invalid trade evidence, or a pending conversion. It preserves the historical basis and advances the observation timestamp under the share lock, preventing older polls from restoring the invalidated evidence. The writer-side observation now also passes a successful empty result through invalidation. Confirmation requires a matching observation no more than 120 seconds old, never in the future.
- tests/execution/reduction/test_executor_postgres.py uses current confirmation times and exercises stale and future observations, disappearance, a discrepancy, reordered delivery and a second credit without changing attributed units.

`PYTHON_DOTENV_DISABLED=1 A1_EXECUTOR_PG_TEST=1 RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 240 .venv/bin/python -m pytest tests/execution/reduction/test_executor_postgres.py -k "corporate_action" -q -x --tb=short --show-capture=no --disable-warnings` passed 7, 136 deselected, 5 warnings on both runs including the final future-timestamp regression.

Confirming a suspected split or bonus requires a matching Kite holding no more than 120 seconds old. Absent or invalid holdings revoke the latest observation immediately. A failed holdings request cannot advance freshness. The 120-second choice covers two default account-ingest periods (backend/app/background.py:99–103). Slower custom schedules can leave confirmation unavailable between polls. No extra broker request at confirmation, external owner alert, deployment, funds or live action.

## C · Fence retired workers and gate same-run session recovery

Includes the period claims used by D and attempt isolation shared with E.

- `backend/strategies/session_restart.py` adds a durable wait after confirmed death, a 45-second limit, up to three live retries per setup in 15 minutes with minimum 1/3/7-second delays, and a fresh account and book check at requeue, token rotation and handoff. Only exact eligible setup IDs can restart.
- `backend/strategies/repository.py` locks and rechecks the job, credentials, lease and book at final handoff.
- `backend/strategies/session_decisions.py` in `_latest` and `begin` only allows a verified prior no-op or settled delivered checkpoint across a retry. Canonical weekly/monthly trigger keys cannot be claimed again through another schedule for that setup and environment.
- `backend/strategies/supervisor.py` in `_recovery_pass` only calls the authenticated restore endpoint independently of child heartbeat threads.
- `backend/strategies/supervisor_api.py` adds the restore POST.
- `backend/api/routers/hosted_lifecycle.py` exposes the narrow restore POST and wakes account ingest after a confirmed eligible live release.
- `backend/api/services/hosted_lifecycle.py` applies the original duration cap, defers relaunch until evidence is available and wakes ingest after restoration. Alerts on refusal.
- `backend/strategies/account_truth.py` allocates ingest generations atomically and permits only an in-progress current generation to publish fresh evidence. A superseded cycle cannot submit its old holdings observation.
- `tests/integration/test_hosted_supervisor_lifecycle_postgres.py` covers unauthorized sweeps, cross-session duplicate period claims, lost evidence, deferred verified restart with a prior refused proposal, open claim, stale nonce, pause, recall of an unlisted setup, restored readiness loss at handoff, stale ingest and timeout.
- `tests/strategies/test_account_truth.py` reproduces the stale generation overwriting a newer refresh, then verifies the conditional update.
- `tests/integration/test_strategy_account_truth_postgres.py` races four first refreshes on a disposable migrated database.

### Verification

- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: .venv/bin/python -m pytest tests/strategies/test_account_truth.py -k late_ingest -q -x --tb=short` reproduced one failure before the fix (`stale` instead of `refreshing`). The initial whole file on the SQLite URL stopped at 7 passes with a missing optional aiosqlite dependency. The tests still construct their own SQLite fixtures when the app's startup URL points at disposable PostgreSQL.
- `PYTHON_DOTENV_DISABLED=1 TRUTH_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/integration/test_strategy_account_truth_postgres.py -k "overlapping_ingests or concurrent_ingest or several_new_trades" -q -x --tb=short` passed 3 tests. 10 deselected. Three Alembic warnings.
- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/strategies/test_account_truth.py tests/api/test_hosted_lifecycle_api.py tests/strategies/test_supervisor.py tests/strategies/test_supervisor_health.py tests/strategies/test_repository.py -q -x --tb=short` passed 139 tests. Two SQLAlchemy warnings.
- `PYTHON_DOTENV_DISABLED=1 HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -q -x --tb=short` passed 37 tests. Three warnings from Alembic and SQLAlchemy.

### Reference and boundaries

`HOSTED_LIVE_SESSION_RESTART=1` requires `HOSTED_LIVE_ENABLED` and an exact setup ID in comma-separated `HOSTED_LIVE_SESSION_RESTART_STRATEGIES`. Require a current unmodified autonomous grant predating the job, a verified same calendar and schedule, a durable committed checkpoint, a fresh verified broker and stream probe, and a complete account refresh begun after the fence. One run and original occurrence persist. No retry can replay prior trigger, lease, credential or execution authority. The same ledger protects canonical weekly and monthly period keys across occurrences. A crash with an open claim waits for ordinary broker reconciliation. A delayed acknowledgement never causes this path to submit an order.

Open exposure, unsettled option structures, pending decisions or requests, missing receipts, legacy-only runs, setup-loss/shared-funding/uncovered-option grants, owner stop, unproven death or stale broker evidence stay fenced for review. Existing independent protection is preserved. Only the first paper retry is allowed. This is a bounded child-failure path. Host loss without a trusted death report still requires reconciliation. The cases use simulated broker and calendar boundaries on disposable PostgreSQL. No real account read, production connection or live action. Deployment timing, rollback with in-flight exposure and the market-session proof are unqualified.

### C follow-up after independent review

- `backend/api/services/hosted_attempt.py` returns the authorized job snapshot and passes that snapshot to the progress CAS.
- `backend/api/routers/worker_executions.py` binds both execution and position conversion to that same snapshot. No lookup of a potential replacement after nonce validation.
- `backend/strategies/repository.py` gates progress on the same live child token, owner, lease epoch, attempt and unexpired lease.
- `backend/strategies/execution_requests.py` rechecks session authority under job lock before inserting a request. A replacement can only submit a plan proven delivered by its own decision, version, lease and attempt. Exact-key retries return the existing receipt. New rows on a retry carry the actual ledger evaluation ID.
- `backend/strategies/session_restart.py` cross-checks account-wide broker fills for all live orders attributed to this setup by run links or intents. An unmatched or inconsistent local fill blocks restart, including a late fill for a locally cancelled order. The verified release records child isolation in the audit, and each sweep and subsequent handoff checks that evidence.
- `backend/api/schemas/hosted_lifecycle.py`, `backend/api/routers/hosted_lifecycle.py`, `backend/api/services/hosted_lifecycle.py`, `backend/strategies/supervisor_api.py` transport supervisor-observed isolation at release and required isolation capability at retry prepare. Older or unsupported supervisors cannot authorize a live restart.
- `backend/strategies/supervisor.py` changes to prepare, spawn require_isolation, and release only, in addition to restore. `backend/strategies/supervisor_process.py` adds the bwrap handle evidence, required flag and launch check only. Trust remains with the authenticated supervisor.
- `tests/api/test_hosted_execution_requests.py` simulates an attempt changing on lookup after auth. `tests/strategies/test_repository.py` exercises token-bound progress. `tests/strategies/test_supervisor_process.py` checks fail-closed live launch. `tests/integration/test_hosted_supervisor_lifecycle_postgres.py` covers isolated death evidence, unisolated replacement, late broker fill, stale progress, validated new plan creation, identical retry and stale plan rekey at the service boundary.

Verification after all C edits

- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/api/test_hosted_execution_requests.py tests/api/test_hosted_child_authority.py tests/strategies/test_supervisor_process.py tests/api/test_hosted_lifecycle_api.py tests/strategies/test_supervisor.py tests/strategies/test_supervisor_health.py tests/strategies/test_repository.py -q -x --tb=short` passed 238 with 2 skipped (root-only uid drop and the opt-in real Linux namespace gateway) and 2 SQLAlchemy warnings. Earlier run passed 237 with the same skips before the new API case.
- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/api/test_hosted_execution_requests.py -k cannot_adopt -q -x --tb=short` passed 1 with 89 deselected.
- `PYTHON_DOTENV_DISABLED=1 HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -q -x --tb=short` passed 41 with 3 Alembic and SQLAlchemy warnings. Earlier run passed 40 then failed on the new late-fill fixture because it had no terminal order projection, correctly returning WAITING. Added a cancelled order to reproduce the specific case.
- `PYTHON_DOTENV_DISABLED=1 HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -k late_fill -q -x --tb=short` passed 1 with 40 deselected.
- `PYTHON_DOTENV_DISABLED=1 HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -k resume -q -x --tb=short` passed 1 with 40 deselected.

Live retries require an authenticated supervisor that launched the retired child under `HOSTED_SUPERVISOR_CHILD_ISOLATION=bwrap` and can launch the replacement the same way. Unsupported supervisor versions, missing fresh evidence, or a broker fill missing from local settlement keep the job fenced. The API uses a per-process short-lived proof. Real isolation, broker behavior, and multi-worker placement are unqualified. No deployment or real money activity.

### Session proposal follow-up

- `backend/api/routers/worker_proposals.py` reuses the verified job, requires matching scheduled evaluation kind and chooses the session guard from the persisted identity. Retains the concurrent queue and kwargs edits.
- `tests/api/test_algo_worker_api.py` covers the first session evaluation ID offered as a scheduled evaluation. The stale fixture in `tests/api/test_hosted_proposal_authority.py` collided with the session eligibility guard introduced since 81c2928. Updated it to supply an active schedule, bound times and assert actual claim and handoff. SQLite covers the legacy proposal route and store, substituting only the PostgreSQL lock context in that success case.
- `tests/integration/test_session_decisions_postgres.py` genuinely exercises those in-lock checks on PostgreSQL. Rotating the nonce or expiring the lease after the legacy request's initial authorization now yields 409 and no persisted plan. Actual receipt lookup with keyword arguments still passes.

- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/api/test_algo_worker_api.py tests/api/test_hosted_proposal_authority.py -k "session_first_evaluation or proposal_db or hosted_proposal_authority" -q -x --tb=short` initially failed at test_a_session_child_may_submit_many_valid_session_evaluations, after five passes and 161 deselections, with HOSTED_ATTEMPT_UNKNOWN from an unclaimed session. Final run passed all 22 selected, 161 deselected.
- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/api/test_algo_worker_api.py -k "session_first_evaluation or proposal_db" -q -x --tb=short` passed 2, 161 deselected.
- `SESSION_DECISION_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 timeout 180 .venv/bin/python -m pytest tests/integration/test_session_decisions_postgres.py -q -x --tb=short` passed 1 both before and after the new PG coverage. Five deprecation warnings.

### Guarded proposal admission


- `backend/api/routers/worker_proposals.py` moves synchronous proposal authority, guarded legacy submit and ledger operations off the API loop. The per-app limiter admits two synchronous proposal operations at once. Each guarded submit can use two connections. The production pool allows ten; this bounds these operations to four while they execute. The permit survives cancellation until the thread returns. The existing two-transaction delivery and idempotent recovery remain in place.
- `backend/strategies/session_decisions.py` rechecks session nonce, active job and lease under the same lock that rejects legacy proposals for sessions with durable decisions. Replacement attempts must use the ledger. This is a separate change from the recovery worker's changes in the same file.
- `tests/api/test_algo_worker_api.py` proves a caller cannot free an active operation's permit by disconnecting.
- `tests/integration/test_session_decisions_postgres.py` races a legacy request with a slow ledger delivery. The API loop releases the delivery while the legacy request waits. The same evaluation remains fenced. Existing crash, lost receipt and one-plan checks continue.

| Command | Result |
| --- | --- |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: .venv/bin/python -m pytest tests/api/test_algo_worker_api.py -k proposal_db -q -x` | 1 passed, 161 deselected, 3 warnings |
| `PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: SESSION_DECISION_PG_TEST=1 .venv/bin/python -m pytest tests/integration/test_session_decisions_postgres.py -q -x --tb=short` | 1 passed, 5 warnings. Scratch PostgreSQL at 127.0.0.1:15433 |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/api/test_hosted_child_authority.py tests/api/test_algo_worker_route_mounts.py -q -x --tb=short` | 21 passed, 2 warnings |

The contention fixture first timed out because token last-use takes a write lock before the route reaches the setup lock. The final case lets that legitimate preflight finish before creating setup contention. The pool bound is process-local. It does not qualify representative peak performance or prevent unrelated database traffic from exhausting the pool.


The final guard also covers the existing receipt lookup. A new begin request that waits one second for a permit returns HTTP 503 with `DECISION_QUEUE_FULL` before dispatch. An already dispatched operation keeps its permit until completion. Durable delivery and checkpoint reads have no queue expiry here.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/api/test_algo_worker_api.py tests/api/test_algo_worker_route_mounts.py tests/api/test_hosted_child_authority.py -q -x --tb=short --show-capture=no -rs` reported 184 passes with 29 warnings. Some older unittest methods return unawaited coroutines. Their pass count alone cannot confirm that code ran. The newly added asyncio tests use pytest directly.

## D · Reject expired callbacks and skip already settled periods

### Changed files

- `sdk/python/kite_algo_worker/cadence.py` checks the selected input after indicator warm-up, before calling the strategy and again before submitting the result. It advances both the local monotonic arrival clock and the captured server claim clock. An expired claimed callback commits only the original state and an explicit no-op. Bounded calendar pages narrow on coverage gaps and still require every needed date. Known completed decisions skip without opening a plan or counting as a missed slot.
- `backend/strategies/session_decisions.py` distinguishes a settled weekly or monthly decision from a still claimed or pending row across occurrences. It exposes a distinct completed-predecessor result only for an attempt with its exact continuation evidence. No former attempt's plan is returned to a replacement worker.
- `tests/sdk/test_cadence.py` reproduces expiration in warm-up, claim and callback for tick and event inputs, narrows calendar range reads, and tests completed and still unresolved decisions.
- `tests/integration/test_hosted_supervisor_lifecycle_postgres.py` verifies completed repeated periods, the unchanged unresolved period fence and skipped predecessor binding on a migrated disposable PostgreSQL ledger.
- `tests/integration/test_autonomy_trigger_matrix_postgres.py` aligns the SDK mock claim timestamp to its synthetic market clock while leaving the actual persisted ledger wall clock intact. Before correcting the fixture, the new SDK gate correctly treated a claim as stale because the recorded tick was 58 seconds behind the mocked response's live database timestamp.

### Verification

```sh
PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: .venv/bin/python -m pytest tests/sdk/test_cadence.py tests/sdk/test_events.py tests/sdk/test_worker_practice_capture.py tests/sdk/test_session_decisions.py -q -x --tb=short
```

42 passed in 0.48 seconds. The suite repeats same-source ordered tick and clock tape replay after the freshness guard. The stale-case tests use fake monotonic and captured timestamps to cover both time calculations.

```sh
HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 150 .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -k 'session_restart and (noop or monthly or weekly)' -q -x --tb=short --show-capture=no
```

4 passed, 34 deselected, three existing SQLAlchemy and Alembic warnings in 17.02 seconds.

```sh
AUTONOMY_MATRIX_PG_TEST=1 PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 150 .venv/bin/python -m pytest tests/integration/test_autonomy_trigger_matrix_postgres.py -q -x --tb=short --show-capture=no
```

169 passed, three existing SQLAlchemy and Alembic warnings in 44.71 seconds.

### Callback guarantees

The hosted cadence SDK rechecks tick and event freshness after warm-up and before committing a callback result. It preserves committed state when a claimed evaluation expires. Calendar warm-up requests the nearest verified dates and refuses any uncovered needed session. A settled weekly or monthly occurrence or a completed trigger from a proven immediate predecessor skips without redispatch. Claimed or pending work remains fenced.

### Boundaries

Timestamp freshness is checked as the SDK submits, with existing server authority and session checks still in force. The SDK comparison does not guarantee on-wire transit or broker latency. These checks use fixtures and disposable PostgreSQL. Real-market paper observation and representative protection capacity remain separate evidence.

The ledger and lifecycle fixtures are in `63bff94`. `AUTONOMY_MATRIX_PG_TEST=1 SESSION_DECISION_PG_TEST=1 PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 230 .venv/bin/python -m pytest tests/integration/test_session_decision_rollback_postgres.py tests/integration/test_autonomy_trigger_matrix_postgres.py -q -x --tb=short --show-capture=no` passed 170 tests, including 169 trigger cases and one disposable PostgreSQL rollback check.

## E · Keep recording quota tied to confirmed process cleanup

- `backend/strategies/supervisor_process.py` marks failures proven to precede a strategy launch, including invalid isolation configuration and standard exec refusals. Injected launch functions and failures after a process may exist carry no proof of absence.
- `backend/strategies/supervisor.py` releases the reservation after proven prelaunch failure, known process cleanup or an independently recorded attempt-specific cleanup confirmation. Identity-less cleanup only fences authority and leaves an ambiguous recording reservation charged.
- `backend/strategies/practice_retention.py` keeps its private state outside the attempt-record scan. It refuses ownership of previously unmanaged tapes and verifies inode, size and modification time before expiry.
- `tests/strategies/test_practice_retention.py` tests a real preflight refusal, an ambiguous launch followed by supervisor cleanup, a harmless child exiting normally, old recordings and replaced paths.

```sh
PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: .venv/bin/python -m pytest tests/strategies/test_practice_retention.py tests/strategies/test_supervisor.py tests/strategies/test_supervisor_process.py tests/sdk/test_worker_practice_capture.py -q -x --tb=short -rs
```

72 passed, 2 skipped in 8.07 seconds. The skips require root UID/GID switching or the opt-in Linux namespace test. All writes were to fixture workspaces. No deployment or account access.

`git diff --check` passed on all four E files. The earlier C changes to both supervisor files are preserved.

## B · Value mixed setup books and alert on outstanding stops

- `backend/strategies/setup_loss.py` selects the coordinates that have current-day cash flows or nonzero opening quantity after adjustments. Historical closed positions can remain in the broker table with stale prices. They no longer prevent valuation of an otherwise reconciled current setup. A zero broker net has zero current mark value, while the opening basis of a closed carry still needs an independently matching day P&L. Current open marks, opening basis, execution prices and order costs must be readable. Missing order identity cannot combine different fills into one charge.
- `backend/strategies/setup_loss_monitor.py` reports a scoped MIS reduction as reconciled only after the existing pending work, attributed quantities and reducer accounting checks. Its message leaves other holdings and exposures for independent review. Any unresolved stop gets a stable owner alert outside verified trading hours or when the session calendar cannot be read. That path only reads the durable latch and never calls the reducer.
- `tests/strategies/test_setup_loss.py` verifies a carried delivery position closed at a loss with no remaining mark, the outside-hours alert and untouched existing reduction scope.
- `tests/integration/test_hosted_execution_authorization_postgres.py` exercises attributed CNC carry and two partial MIS fills through real migrated broker projection, journal and strategy tables. Five manual units affect the broker totals and are excluded from the setup valuation. The verified setup loss is INR 525, including one INR 25 charge for the MIS order. A stale old closed position does not block it. A missing mark or unexplained reconciliation residue does block it. The existing concurrent latch and policy-edit test also passes.


See the shared B3 and A4 command table below.

## A · Keep after-hours watchdog coverage for unsettled work

- `backend/platform/status.py` includes unresolved setup stops, uncertain reduction operations and unsettled broker write claims in watchdog exposure evidence even if no position row is open. It reuses the broker admission definition of open claims on PostgreSQL and excludes claims whose CNC fills were accounted for. An authenticated status flag indicates whether recorded work needs reconciliation. It exposes no account or order identifiers. An unreadable store produces unknown exposure. A verified empty set keeps the existing `none_recorded` status.
- `scripts/ops/watchdog.py` reports recorded pending work outside verified market hours even when protection and readiness are healthy. It clears the incident only when a fresh response verifies that work is no longer pending. Old or malformed health responses cannot clear it.
- `tests/api/test_platform_routes.py` tests the authenticated response against own-account and foreign-account setup stop records with no positions, then verifies ordinary exposure remains visible after the stop resolves.
- `tests/integration/test_platform_telemetry_postgres.py` verifies a disposable PostgreSQL unknown broker claim remains visible at 23:57 IST after every verified session closes. Clearing the claim by marking it definitely unsent clears the pending flag. The fixture independently exercises active option ownership and recorded positions.
- `tests/ops/test_watchdog.py` uses a fake notification sink to verify opening and recovery of the after-hours incident while the health and readiness checks stay green.

### Shared A4 and B3 verification

| Command | Result |
| --- | --- |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/strategies/test_setup_loss.py tests/ops/test_watchdog.py tests/api/test_platform_routes.py -q -x --tb=short` | 50 passed, 2 SQLAlchemy warnings |
| `HOSTED_EXECUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/integration/test_hosted_execution_authorization_postgres.py -k setup_stop -q -x --tb=short` | 2 passed, 16 deselected, 3 warnings |
| `PLATFORM_TELEMETRY_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/integration/test_platform_telemetry_postgres.py -q -x --tb=short` | 3 passed, 2 warnings. Initial test fixture used an undefined timedelta import. The passing fixture pins the after-hours instant within the imported date. |
| `git diff --check -- backend/strategies/setup_loss.py backend/strategies/setup_loss_monitor.py backend/platform/status.py scripts/ops/watchdog.py tests/strategies/test_setup_loss.py tests/api/test_platform_routes.py tests/ops/test_watchdog.py tests/integration/test_platform_telemetry_postgres.py tests/integration/test_hosted_execution_authorization_postgres.py` | Passed |

Missing broker evidence still blocks new exposure for an active stop. In particular, an overnight holding needs a priced, reconciled coordinate and verified adjusted close. Holdings alone without that evidence, mixed derivative risk and unknown intraday conversion basis remain outside automatic stop valuation or reduction as governed by the existing gates. No grants, eligible products, order routes, notification destinations, or production settings were changed. The watchdog depends on its host, current authenticated health response and alert transport. The fixture simulated reachability, delivery and recovery. Live notification and full-host outage measurements remain pending.

## B · Expose recorded backup status on owner option runs

- backend/api/schemas/strategy_option_runs.py adds the required read-only backup_protection object to OptionRunResponse (state, reason, nullable UTC observed_at).
- backend/api/routers/strategy_option_runs.py projects recorded evidence for both existing owner option run GETs. Missing inventory on readable live runs reports server_only/kite_unqualified. Malformed, unresolved or allegedly armed inventory remains unverified. A missing, invalid, future or older-than-60s armed verification is labelled readback_overdue. Pending trigger and retirement override prior armed observations. Verified retirement distinguishes prior triggers. The helper cannot return broker_verified, even for a fresh stored armed snapshot. It neither reads a broker nor exposes alert IDs or contents.
- tests/api/test_strategy_option_runs_api.py verifies list and detail responses for paper, unreadable, unqualified live, recorded and overdue armed, retiring, triggered and reconciled evidence.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/api/test_strategy_option_runs_api.py tests/options/test_backup_stop.py -q -x --tb=short --show-capture=no --disable-warnings` passed 47, 2 warnings.

Existing owner GET /api/strategies/{strategy_id}/option-runs and GET /api/strategies/{strategy_id}/option-runs/{option_run_id} expose backup_protection on each run. A server-only label describes the absence of a verified broker backup. It is not a health verdict on the app. The UI displays historical evidence and unresolved triggers or cancellation, without making a new Kite request or claiming live broker coverage from saved metadata. Sixty seconds is a display warning threshold for armed evidence, independent of order authority. No new endpoint, toggle, brokerage action, notification or live proof.

Reran the same command after adding the residual-exit distinction, 47 passed, 2 warnings. A retired alert that triggered stays triggered/residual_exit_pending until the durable and owner snapshot statuses agree on exited or settled and protective_exit_unresolved is false. The terminal trigger_reconciled reason describes retirement of historical backup inventory and makes no broker flatness claim.

## E · Show backup evidence in Setup and option run cards

- `frontend-next/lib/hosted-strategies/types.ts` types the additive owner API backup evidence. A missing field is accepted for deployments with the earlier API.
- `frontend-next/features/strategies/components/option-backup-status.tsx` renders server-only, paper, overdue, unverified, triggered, retiring and unavailable evidence in plain language. A remaining exit stays visibly pending.
- `frontend-next/features/strategies/components/hosted-options-panel.tsx` displays the evidence on each existing option run card.
- `frontend-next/features/strategies/components/hosted-setup-guide.tsx` renders per-run evidence and flags incomplete inventory. Exited and settled runs remain visible there when the recorded status is unverified, triggered or retiring.
- `frontend-next/features/strategies/components/hosted-strategy-detail-page.tsx` passes the existing owner option runs query into Setup. A failed refresh clears cached backup status from the display.
- `frontend-next/features/strategies/components/run-now-dialog.tsx` discloses the paper fill limitation before starting and identifies dry runs as tests with no orders.
- `frontend-next/features/strategies/components/hosted-options-panel.test.tsx` covers overdue, paper and legacy missing evidence.
- `frontend-next/features/strategies/components/hosted-strategy-detail-page.test.tsx` covers incomplete inventory, pending retirement after exit, a failed refresh and the paper fill disclosure.

### Tests

Commands ran in `frontend-next/`.

- `npx vitest run features/strategies/components/hosted-options-panel.test.tsx features/strategies/components/hosted-strategy-detail-page.test.tsx` passed 27 tests across 2 files.
- `npx eslint features/strategies/components/option-backup-status.tsx features/strategies/components/hosted-options-panel.tsx features/strategies/components/hosted-options-panel.test.tsx features/strategies/components/hosted-setup-guide.tsx features/strategies/components/hosted-strategy-detail-page.tsx features/strategies/components/hosted-strategy-detail-page.test.tsx features/strategies/components/run-now-dialog.tsx lib/hosted-strategies/types.ts` exited successfully with 0 errors and 2 existing warnings. `jobs` is unused in `hosted-options-panel.test.tsx:561` and `reset` is unused in `hosted-options-panel.tsx:1267`.
- `npx tsc --noEmit` passed.

### Boundaries

The existing owner query supplies read-only recorded evidence. The UI makes no active Kite coverage or server health claim. It adds no backup controls, polling or broker requests. Live and deployed verification are pending.

## D · Measure full-session load and bind replay to recorded arrivals

The harness drives 20 paper fixture bindings with the SDK and PostgreSQL ledger on x86_64 with 10 logical CPUs, two decision threads and two pooled connections. Each stream arrival fans out to five workers. Five interval and five event callbacks run every second, plus five daily decisions. A separate timer evaluates five simulated legs every 10 ms in the same interpreter. The probe measures wake delay and evaluation time. Its percentile limit applies to the end-to-end measurement. This exercise has no hosted processes, actual market transport or broker round trip.

The timer now starts before the workload and drains overdue samples. Histograms retain counts at microsecond report precision. Replay includes dispatch lag. The ledger must contain the next fixture revision, so a stale callback committed as a no-op cannot masquerade as useful work. A conflicting outstanding input blocks the rest of that setup. Internal events have a separate sequence even when ticks pause. The peak report includes the hash of the exact redacted file consumed.

Repeated budget runs used `SETUP_LOAD_SECONDS=60 SETUP_LOAD_REQUIRE_BUDGET=1 PYTHONPATH=sdk/python SETUP_LOAD_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 180 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -s --tb=short`. The first attempt stopped at a missing `window_s` SQL parameter. After correcting the binding the functional workload ran. Each standard budget run below failed at least one release check. The prototype and interpreter experiments used the commands below the table. No deployment or runtime configuration changed.

| Run | Committed / offered | Blocked | Tick p95 / p99 ms | Protection p99 baseline / loaded ms | Missed 10 ms |
|---|---:|---:|---:|---:|---:|
| Initial 60 s | 1505 / 1505 | 0 | 75.922 / 97.098 | 0.397 / 1.446 | 8 |
| 250 µs interpreter experiment, 6 s smoke | 155 / 155 | 0 | 157.487 / 234.738 | 0.617 / 0.773 | 0 |
| Separate decision processes prototype | 1505 / 1505 | 0 | 100.435 / 158.117 | 0.468 / 1.589 | 9 |
| Match application GC freeze | 1505 / 1505 | 0 | 91.425 / 116.685 | 0.427 / 3.061 | 4 |
| Histogram accounting | 1505 / 1505 | 0 | 102.142 / 162.643 | 3.681 / 3.105 | 8 |
| Include dispatch lag | 1505 / 1505 | 0 | 70.352 / 101.335 | 0.488 / 1.549 | 2 |
| Final harness during parallel work | 1365 / 1505 | 140 | 102.108 / 174.638 | 0.457 / 3.544 | 5 |
| Final harness without other test runs | 1505 / 1505 | 0 | 65.022 / 77.952 | 0.373 / 1.12 | 0 |
| 100 µs interpreter experiment | 1505 / 1505 | 0 | 68.266 / 78.137 | 0.395 / 0.724 | 0 |

The final quiet run used 106,780 KiB peak RSS and 9.823 CPU seconds. The 15-second baseline collected 1,501 probes and the 60-second workload collected 6,001. No 10 ms deadlines were missed in that run. End-to-end protection p99 exceeded the 0.4103 ms budget at 1.120 ms. Evaluator p99 was 0.204 ms in isolation and 0.205 ms during load. Wake-up delay p99 rose from 0.179 to 1.002 ms. In the concurrent run two streams stopped and five probes missed the deadline. Hold qualification. Do not estimate full-session capacity from these samples.

The discarded experiments do not qualify the host. The six-second smoke used reporting mode and exited successfully despite exceeding the relative protection budget. The separate process implementation added complexity without meeting the limits.

- `PYTHONPATH=sdk/python SETUP_LOAD_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 180 .venv/bin/python -c 'import sys,pytest;sys.setswitchinterval(0.00025);raise SystemExit(pytest.main(["tests/integration/test_setup_load_postgres.py","-q","-x","-s","--tb=short"]))'`
- `HOSTED_DECISION_PROCESSES=1 SETUP_LOAD_SECONDS=60 SETUP_LOAD_REQUIRE_BUDGET=1 PYTHONPATH=sdk/python SETUP_LOAD_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 180 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -s --tb=short`
- `SETUP_LOAD_SECONDS=60 SETUP_LOAD_REQUIRE_BUDGET=1 PYTHONPATH=sdk/python SETUP_LOAD_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: timeout 180 .venv/bin/python -c 'import sys,pytest;sys.setswitchinterval(0.0001);raise SystemExit(pytest.main(["tests/integration/test_setup_load_postgres.py","-q","-x","-s","--tb=short"]))'`

The following offline schedule and percentile check passed, including a quiet interval, simultaneous samples and five malformed offsets lists.

```sh
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:///:memory: .venv/bin/python - <<'PY'
from tempfile import TemporaryDirectory
from pathlib import Path
from hashlib import sha256
import json
from tests.integration.test_setup_load_postgres import _schedule, _Timing
with TemporaryDirectory() as directory:
    path = Path(directory) / 'peak.json'
    offsets = [0, 250, 250, 8200, 1199500]
    path.write_bytes(json.dumps(offsets).encode())
    events, digest = _schedule(600, path)
    assert digest == sha256(path.read_bytes()).hexdigest()
    schedule = list(events)
    assert [offset for offset, start, end in schedule if start == 0] == [0, .125, .125, 4.1, 599.75]
    assert [offset for offset, start, end in schedule if start == 5] == list(range(600))
    assert sum(end-start for offset,start,end in schedule) == 6030
    for invalid in ([], [0,True,1199500], [0,2000,500,1199500], [0,1197000], [0,1200000]):
        path.write_text(json.dumps(invalid))
        try:
            _schedule(600, path)
        except ValueError:
            continue
        raise AssertionError(invalid)
    timings = _Timing()
    for ms in [3, 2, 1, 2, 1] * 1000:
        timings.add(ms / 1000)
    assert timings.report() == dict(p50=2, p95=3, p99=3, max=3)
print('pass')
PY
```

## H · Require timed capacity evidence before qualification review

- scripts/autonomy_qualification.py checks the two raw load reports and redacted peak offsets through the bundle's existing relative path and SHA-256 validation. The soak must cover the longest verified calendar window, the peak must replay 20 minutes in 600 seconds, and both must use matching platform, CPU count, connection pooling and worker settings. The gate verifies raw scheduled and elapsed duration, work counts, zero gaps, blocked inputs and missed deadlines, complete ordered finite latency distributions, tick p95 ≤250 ms, tick p99 ≤1000 ms, protection p99 ≤110% of baseline and protection maxima within 10 ms. The maximum +5 seconds drain allowance cannot substitute for workload time. The command grants no authority.
- tests/ops/test_autonomy_qualification.py covers valid exact boundaries, missing and tampered files, rehashed invalid metrics, nonfinite values, fake zero counters, clock and sample mismatches, calendar window length, regression and no-authority behavior.
- documents/operations/autonomy-qualification.md documents generation and review using the existing disposable PostgreSQL load harness. The load record links soak, peak and peak_offsets files inside the bundle. Its candidate calendar must include longest_session plus the reviewer's check.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/ops/test_autonomy_qualification.py -q -x --tb=short --show-capture=no` passed 30 tests before the final independent review. Development runs passed 27 twice and 29 before additional cases.

No real soak, recorded peak, deployment capacity or live readiness is claimed. The tests use fabricated local fixtures only. Reviewers must still authenticate the original recording, intended host, longest applicable exchange calendar and raw results. A local hash and mutually consistent summaries cannot prove who captured them. No broker, deployment, external service, container or production database access.

### Review follow-up

The independent reviewer identified three defects. A quiet feed could repeat event IDs, a second recording of equal length could replace the original, and a stalled probe could omit deadlines at shutdown. D now gives events their own identity and covers the complete timed interval. H verifies both probe counts and the consumed peak file digest. The reviewer must still authenticate recording provenance and whether it represents actual peak traffic.

`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/ops/test_autonomy_qualification.py -q -x --tb=short --show-capture=no` passed 32 tests, including rehashed offsets of the same size and a truncated baseline or loaded sample count.

## A · Trace a recovered ETF fill through the owner journal

- `tests/integration/test_autonomy_milestone_postgres.py` adds one helper and call after book publication. A single joined row ties the scheduled ETF setup and version to job, attempt, lease, authenticated worker run, delivered decision, frozen plan ID and hash, original execution request, filled first step, recovered write claim, mapped broker order, trade, five-unit CNC projection and journal execution fact, episode and worker context. The actual LiveJournalProjector runs twice on migrated disposable PostgreSQL. The actual owner-scoped StrategyJournal day read returns one ETF trade with the same fill and five open units.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 180 .venv/bin/python -m pytest tests/integration/test_autonomy_milestone_postgres.py -q -x --tb=short --show-capture=no --disable-warnings` passed 1 with 5 warnings in 36.66 seconds.
- `git diff --check -- tests/integration/test_autonomy_milestone_postgres.py` passed.

The order and the venue are simulated. The fixture isolates Redis, automatic projection and cost/notification integrations. Explicit replay was tested using the production journal projector and reader against the disposable DB. This establishes the recovered ETF entry trace only. It does not show an ETF exit, a spread exit request with a real write claim, reassignment, end-of-day review persistence, automatic background journal timing, or broker behavior. No runtime source, production resources or live interaction.

## B · Keep unresolved backups visible when option history is truncated

- backend/strategies/execution_snapshot.py prioritizes unresolved terminal backup inventory after active work in bounded owner reports. Coverage is unknown with reason option_backup_inventory_truncated when more pending backups need space than the remaining rows. The new optional owner_report parameter defaults to false. Execution and admission continue to use their previous active-work limit and coverage.
- backend/api/routers/strategy_option_runs.py requests this display priority on both owner GETs and returns unverified/inventory_unknown for unknown row coverage or contradictory account metadata on the run or stop. Existing environment validation remains.
- tests/integration/test_owned_work_option_runs_postgres.py extends the 51-row limit fixture to verify pending priority, incomplete coverage when pending rows cannot fit, and unchanged execution defaults.
- tests/api/test_strategy_option_runs_api.py pins owner_report in the requested scope and checks both GETs against a contradictory account and unknown row coverage.

`PYTHON_DOTENV_DISABLED=1 HOSTED_EXECUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 150 .venv/bin/python -m pytest tests/integration/test_owned_work_option_runs_postgres.py::OptionRunDiscoveryTests::test_a_truncated_read_is_unknown_coverage -q -x --tb=short --show-capture=no --disable-warnings` passed 1, 2 warnings.
`PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/api/test_strategy_option_runs_api.py tests/options/test_backup_stop.py tests/strategies/test_execution_snapshot_option_runs.py -q -x --tb=short --show-capture=no --disable-warnings` passed 51, 2 warnings. Initial run stopped at 3 passed and one exact scope assertion pending its new owner_report keyword. Updated that expected scope and reran successfully.

The option run owner list reports one account and environment. Active work comes first, then finished runs with unresolved backups, then history. When unresolved backups exceed the remaining slots the response warns that the inventory is incomplete. This display priority has no effect on the work snapshot used to authorize execution. Scope defaults to the canonical account (hosted account fallback) and strategy execution mode. No new field, broker request, live proof or deployment.

## E · Display the scope and age of backup inventory

- `frontend-next/features/strategies/components/hosted-setup-guide.tsx` labels coverage with the setup’s default execution mode and the last inventory read age. It withholds current and empty claims on errors, paused or offline reads, and stale data. Refresh coverage uses the existing owner query.
- `frontend-next/features/strategies/components/hosted-strategy-detail-page.tsx` passes existing query state and refresh to the guide.
- `frontend-next/features/strategies/components/option-backup-status.tsx` describes a reconciled trigger historically. Closure is attributed to platform records.
- `frontend-next/features/strategies/components/hosted-options-panel.tsx` describes the explicit backup inventory truncation response in Advanced.
- `frontend-next/features/strategies/components/hosted-options-panel.test.tsx` covers historical trigger wording.
- `frontend-next/features/strategies/components/hosted-strategy-detail-page.test.tsx` covers default scope, evidence age, stale and offline behavior, incomplete inventory, and failed refresh.

### Tests

Commands ran in `frontend-next/`.

- `npx vitest run features/strategies/components/hosted-options-panel.test.tsx features/strategies/components/hosted-strategy-detail-page.test.tsx` passed 28 tests across 2 files.
- `npx eslint features/strategies/components/option-backup-status.tsx features/strategies/components/hosted-options-panel.tsx features/strategies/components/hosted-options-panel.test.tsx features/strategies/components/hosted-setup-guide.tsx features/strategies/components/hosted-strategy-detail-page.tsx features/strategies/components/hosted-strategy-detail-page.test.tsx` passed with zero errors and two existing unused-variable warnings, `jobs` at `hosted-options-panel.test.tsx:565` and `reset` at `hosted-options-panel.tsx:1269`.
- `npx tsc --noEmit` passed.

### Boundaries

The owner route uses the hosted strategy's default execution mode and strategy account scope. The displayed age is the age of the inventory response. The freshness cutoff is 60 seconds, evaluated on the existing 30-second page clock. The guide responds immediately to an offline event or a paused request. It adds no periodic fetches or broker requests. Live and deployed verification remain pending.

## A · Keep signed standalone alert subscriptions in finance-app

### Changed files

- `backend/workflows/worker_entry.py` adds a trusted refresh for the signed standalone profile. It loads active workflow subscriptions and resolves them against the published catalog without compatibility token overrides. It replaces a namespaced owner lease, retires a verified empty snapshot, and skips registration on an unavailable database or unpublished catalog for active rows. It uses the shorter of ten seconds or one-third of the owner lease. The signed standalone worker constructs no privileged market-runtime HTTP client and rejects an accidentally inherited signing secret.
- `backend/app/bootstrap.py` starts and stops the trusted refresh alongside existing components only when finance-app is configured with signed runtime and alerts evaluation is standalone.
- `compose.worker.yml` passes the signing mode and overrides the signing account and key with empty strings in the worker only.
- `tests/workflows/test_recovery.py` exercises canonical active data, token remapping, uninitialized and unavailable catalog handling, pause/removal, short lease cadence and worker startup with empty credentials.
- `documents/operations/autonomy-access.md` updates the rollout steps and evidence boundary.

### Verification

```sh
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/workflows/test_recovery.py -q -x --tb=short
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/broker_api/test_market_runtime_client.py -q -x --tb=short
PYTHON_DOTENV_DISABLED=1 DB_HOST=127.0.0.1 DB_PORT=15433 DB_NAME=kite_a3_uncreated DB_USER=postgres DB_PASSWORD=testonly .venv/bin/python -m pytest tests/app/test_startup_imports.py -q -x --tb=short
git diff --check -- backend/workflows/worker_entry.py backend/app/bootstrap.py compose.worker.yml tests/workflows/test_recovery.py documents/operations/autonomy-access.md
```

31 workflow, 15 market-runtime client and one startup import tests passed. The existing SQLAlchemy import warnings remain. The first focused attempt used a SQLite application URL and hit an absent async SQLite driver. The final command pins a disposable-loopback-only application URL. Workflow fixtures use their own isolated SQLite DB and fake subscription client.

A static YAML parse asserted the worker credentials are explicitly empty and the signing mode carries `${MARKET_RUNTIME_REQUIRE_AUTH:-0}`. No Compose runtime, containers, deployed Redis, external signals, production DB, credentials or broker were contacted.

The worker health check continues using its own Redis/evaluation task snapshot. With the mode enabled and worker credentials empty, the startup test exercises assembly, registration, binding change and release without constructing a Go HTTP client.

### Runbook and platform reference note

With `ALERTS_EMBEDDED=false` and signed runtime enabled, finance-app renews `finance-app-alerts:standalone:...` owners from canonical active alert bindings. The standalone worker consumes Redis and does not own Go subscription writes. Include `finance-app-alerts` in Go's permitted owner namespaces, align lease TTL and propagate the mode flag on both sides. Use only trusted process settings for signing secrets. The new subscription refresh status is visible independently of evaluation health.

Deploy and verify signed end-to-end subscription activation, token remapping, pause and recovery during an approved staging window. A failed refresh does not renew cached bindings. A crashed prior owner may still contribute its last subscriptions until its lease expires.

## H · Integrated review and remaining limits

### Integrated checks

The runs below overlap the focused suites. They use test fixtures and disposable databases. The matrix, broker milestone and load probe exercise different boundaries.

| Command | Result |
|---|---|
| `PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/options/ tests/strategies/ -q --tb=short --show-capture=no -rs` | 1,728 passed, 78 subtests passed, two host-specific skips while independent fixes were still in progress. |
| `PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/options/ tests/strategies/ -q --tb=short --show-capture=no -rs` | 1,736 passed, 79 subtests passed, two skips for a root UID change and opt-in namespace test. The namespace check passed separately in A. The later owner-only read model has separate 47-test and 51-test checks. |
| `PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/strategies/ -q --tb=short --show-capture=no -rs` | 1,317 passed, 76 subtests passed, two host-dependent skips after the final owner inventory change. |
| `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/strategies/test_execution_authorization.py tests/strategies/test_admission.py tests/api/test_strategy_owner_and_binding.py tests/api/test_hosted_execution_requests.py tests/api/test_option_run_exit_api.py tests/api/test_platform_routes.py -q -x --tb=short --show-capture=no -rs` | 340 passed with nine subtests, two SQLAlchemy warnings. |
| `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 180 .venv/bin/python -m pytest tests/integration/test_autonomy_milestone_postgres.py -q -x --tb=short --show-capture=no --disable-warnings` | One integrated milestone passed with simulated fills, lost replies, retained ETF inventory and staged option exits. No real trading. |
| `PYTHON_DOTENV_DISABLED=1 .venv/bin/python scripts/autonomy_qualification.py --template > _local/autonomy/engineering-template.json && PYTHON_DOTENV_DISABLED=1 .venv/bin/python scripts/autonomy_qualification.py _local/autonomy/engineering-template.json > _local/autonomy/engineering-report.json` | Expected exit 1. All 13 empty action rows were unqualified and `authorizes_live` was false. |

### Existing test limitations

The optional PostgreSQL admission fixture failure is recorded in C above. The ordinary worker API run also counted 13 legacy asynchronous methods on a synchronous unittest class without awaiting them. Those methods were unchanged from `81c2928`. A separate diagnostic awaited each method in memory without altering the repo.

```sh
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python - <<'PY'
import asyncio, inspect, unittest
from tests.api.test_algo_worker_api import AlgoWorkerRepositoryMappingTests as Cases
names = [n for n, fn in inspect.getmembers(Cases, inspect.iscoroutinefunction) if n.startswith('test_')]
class Awaited(Cases, unittest.IsolatedAsyncioTestCase):
    pass
result = unittest.TextTestRunner().run(unittest.TestSuite(Awaited(n) for n in names))
raise SystemExit(not result.wasSuccessful())
PY
```

Seven passed. These six fixture failures are excluded from the verified count. The tests remain unchanged under the project rule for unrelated existing failures.

| Method on `AlgoWorkerRepositoryMappingTests` in `tests/api/test_algo_worker_api.py` | Error |
|---|---|
| `test_stale_recovery_list_excludes_protection_owned_runs` | Line 5304, SQLAlchemy expected a bind parameter called `true`. |
| `test_stale_recovery_list_includes_claimed_without_heartbeat_runs` | Line 5167, SQLite rejected a colon token. |
| `test_worker_gtt_not_found_is_normalized` | Line 5512, missing top-level module `broker_api` at mock setup. |
| `test_worker_gtt_provider_unavailable_is_normalized` | Line 5560, same missing mock path. |
| `test_worker_gtt_routes_accept_legacy_actions_and_place_trigger` | Line 5485, same missing mock path. |
| `test_worker_run_read_surface_includes_health_fields` | Line 5423, the fixture expected a heartbeat age of 600 seconds and received 19493327. |

### P0 option ownership · 18 December 2026

The reviewed case is two governed runs sharing a live option contract. No live venue, production data, container or deployment participated. See [master §5.4](../plans/2026-12-17-autonomous-master-plan.md#54-conditional-review-and-option-ownership-remediation--18-december-2026) for operating limits and release gates.

| Changed file | Scope |
|---|---|
| `backend/strategies/financing.py` | Refuse competing live holds, outstanding steps, published lots and overlapping bound runs, including same-side exposure. |
| `backend/options/protection/shared_exit.py` | Read active and historical contracts plus competing published lots. Require independent peer evidence for an opt-in legacy first close. |
| `backend/options/protection/staged_exit.py` | Withhold ambiguous legs, preserve independent closes and distinguish a withheld short from a retained hedge. |
| `backend/api/services/manual_intervention.py` | Inspect siblings before treating equal quantities as unchanged. |
| `backend/api/services/protection_runtime.py` | Alert on withheld option exits. |
| `backend/execution/reduction/executor.py` | Check attributed option reductions on sizing and writer preflight. Preserve aggregate account close. |
| `backend/strategies/live_adapter.py` | Check governed option reductions at handoff. |
| `backend/api/routers/worker_execution.py` | Check attributed option inventory before building a legacy worker exit basket. |
| `tests/strategies/test_admission.py` | Exercise pending work, product separation, active bindings and same-direction refusal. |
| `tests/integration/test_admission_approvals_postgres.py` | Race two setups reserving the same live leg. |
| `tests/api/test_option_run_exit_api.py` | Replay matching broker net for each stale run, within and across setups. |
| `tests/integration/test_autonomy_milestone_postgres.py` | Exercise legacy manual interference and a clean two-spread exit against disposable PostgreSQL. |
| `tests/options/test_staged_exit_backoff.py` | Accept ORM reads in the existing stage fixture. |
| `tests/api/test_algo_worker_api.py` | Check legacy worker refusal against a real SQLite strategy book. |
| `tests/execution/reduction/test_sizing.py` | Exercise changing peers and unavailable evidence at sizing. |
| `tests/strategies/test_live_limit_orders.py` | Check the send boundary when ownership is disputed or unreadable. |
| `documents/kite-algo-platform-reference.md` | Record the guard, proof limits and queued basket gap. |
| `documents/plans/2026-12-17-autonomous-master-plan.md` | Record the conditional review and remediation sequence. |
| `documents/operations/autonomy-engineering-review.md` | Preserve commands and coverage boundaries. |

The runs overlap. The broad count includes the pre-existing unawaited worker methods described above. The focused follow-up excludes their class. Initial fixture failures from the new ORM query and SQLite schema lookup were corrected. The broader run preceded the PostgreSQL query filter and final refusal wording. The targeted reruns cover those changes.

| Exact command | Outcome |
|---|---|
| `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/options/ tests/strategies/ tests/execution/reduction/ tests/api/test_option_run_exit_api.py tests/api/test_algo_worker_api.py -q --tb=short --disable-warnings` | 2,047 passed, 79 subtests passed, 170 skipped |
| `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/options/test_staged_exit_backoff.py tests/api/test_option_run_exit_api.py tests/strategies/test_admission.py tests/strategies/test_live_limit_orders.py tests/execution/reduction/test_sizing.py tests/api/test_algo_worker_api.py -k 'not AlgoWorkerRepositoryMappingTests' -q --tb=short --disable-warnings` | 367 passed, 20 subtests passed, 21 deselected |
| `ADMISSION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/integration/test_admission_approvals_postgres.py::TestCapacityRace -q -x --tb=short -k 'last_leg or compete_for_one_trading_budget'` | 3 passed, 2 deselected |
| `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres .venv/bin/python -m pytest tests/integration/test_autonomy_milestone_postgres.py tests/integration/test_live_options_c1_2_postgres.py::test_live_options_resize_roll_and_protective_exit_end_to_end tests/integration/test_live_options_c1_2_postgres.py::test_live_protective_exit_restart_never_creates_a_second_stage -q --tb=short` | 4 passed |
| `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated A1_EXECUTOR_PG_TEST=1 .venv/bin/python -m pytest tests/execution/reduction/test_executor_postgres.py -k 'owner_option_executor or strategy_long_option' -q --tb=short` | 7 passed, 136 deselected |

### Remediation 1 · Queued exits

Files in this commit implement one shared, bounded claim and broker check in `exit_preflight.py`, a per-leg writer callback in `service.py`, legacy attempt checks in `worker_execution.py`, and staged protection revalidation in `protection_runtime.py`, `staged_exit.py` and `shared_exit.py`. `session_restart.py` rejects unresolved backup liabilities. The tests cover queued changes, stale reads, worker fixtures and restart. The order service test runs a real writer with a fake broker. The protection PostgreSQL fixtures replace the basket boundary, while the staged test calls the callback directly. A verified legacy worker binding is required to exclude its own projection. The isolated API tests were rerun outside the sandbox after two blocked event-loop runs were stopped. The broad run preceded final freshness and legacy refinements.

Commands and results overlap across runs.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 240 .venv/bin/python -m pytest tests/options/ tests/strategies/ tests/api/test_algo_worker_api.py tests/api/test_option_run_exit_api.py -q --tb=short --disable-warnings` — 1,936 passed, 2 skipped, 79 subtests passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated A1_ADMISSION_PG_TEST=1 .venv/bin/python -m pytest tests/broker_api/orders/ -q --tb=short --disable-warnings tests/options/test_staged_exit_backoff.py tests/api/test_option_run_exit_api.py tests/strategies/test_admission.py` — 210 passed, 9 subtests passed
- `PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated PYTHONPATH=sdk/python:. HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/postgres .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -k session_restart -q --tb=short` — 26 passed, 17 deselected
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/options/test_staged_exit_backoff.py -q -x --tb=short` — 26 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py::test_option_structure_protection_exit_executes_short_first -q -x --tb=short --show-capture=no` — 2 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py::test_legacy_option_binding_exempts_only_its_own_projection -q -x --tb=short --show-capture=no` — 1 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres .venv/bin/python -m pytest tests/integration/test_live_options_c1_2_postgres.py::test_live_protective_exit_restart_never_creates_a_second_stage -q -x --tb=short --show-capture=no` — 1 passed

### Remediation 2 · Recovery and scheduling

The supervisor Dockerfile, overlay and entrypoint package an isolated gateway. The Go shard guards delayed callbacks. The market runtime client and market data service reconstruct verified single-instrument gaps. Session decisions, restart, hosted lifecycle and cadence govern receipt recovery, the restoration clock and calendar deadlines. Worker executions and owned events, SDK clients, events, cadence and practice capture/replay implement bounded feedback, state-only recovery and opt-in investment catch-up. Corresponding API, SDK, broker, lifecycle, decision, attribution, packaging and Go tests exercise these paths. The platform reference records scope and limits. Real isolation, latency after dependency recovery and session continuity still need host verification.

Commands and results overlap across runs.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 180 .venv/bin/python -m pytest tests/strategies/ tests/sdk/ tests/broker_api/test_kite_session.py -q --tb=short --disable-warnings` — 1,716 passed, three skipped and 76 subtests passed during integration
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated ATTRIBUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest tests/integration/test_durable_strategy_attribution_postgres.py -k owned_recent_fills -q --tb=short` — 2 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/postgres SESSION_DECISION_PG_TEST=1 timeout 220 .venv/bin/python -m pytest tests/integration/test_session_decisions_postgres.py tests/integration/test_session_decision_recovery_postgres.py tests/integration/test_hosted_supervisor_lifecycle_postgres.py -q --tb=short --disable-warnings` — 52 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 150 .venv/bin/python -m pytest tests/sdk/ tests/ops/test_supervisor_packaging.py tests/strategies/test_supervisor_process.py::test_opt_in_isolation_never_falls_back_to_plain_child tests/api/test_algo_worker_api.py tests/broker_api/test_market_runtime_client.py -q --disable-warnings --tb=short` — 572 passed, one skipped and three signing tests failed on missing httpx.MockTransport when the SDK test stub shared the interpreter
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 150 .venv/bin/python -m pytest tests/sdk/ tests/ops/test_supervisor_packaging.py tests/strategies/test_supervisor_process.py::test_opt_in_isolation_never_falls_back_to_plain_child tests/api/test_algo_worker_api.py -q --disable-warnings --tb=short && PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/broker_api/test_market_runtime_client.py -q --tb=short` — 575 passed and one skipped in isolated interpreters
- `cd market-runtime && go test ./internal/service/... && go test -json ./internal/service/...` — 35 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/broker_api/test_market_runtime_client.py tests/sdk/test_cadence.py tests/sdk/test_worker_practice_capture.py tests/api/test_algo_worker_api.py::AlgoWorkerApiTests::test_ordered_recovery_separates_history_and_filters_before_resuming tests/api/test_algo_worker_api.py::AlgoWorkerApiTests::test_ordered_stream_checks_all_sequences_before_filtering_and_fails_on_gap -q --tb=short` — 65 passed including the final reconstruction backlog and freshness guards.

### Remediation 3 · Risk, funding and futures rolls

The strategies API request schema and route accept a pinned account split for allocated grants. Execution authorization, session restart and risk policy separate current entry authority from earlier grants. Admission, reservations and shared options check the split. The live adapter rechecks funding on queued non-delivery increases, preserving a single reserved peak for the basket. The setup loss service and monitor verify grant provenance for surviving MIS exposure. Paper execution and the live adapter refuse incorrect roll direction, growth and sub-lot remnants. Corresponding tests cover admission, authorization, simulated limit orders, the roll executor, setup loss and PostgreSQL reservation and grant races. No assigned rupee limits or existing grants were changed.

Commands and results overlap across runs.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/strategies/test_execution_authorization.py -q --tb=short --disable-warnings` — 22 passed during development
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/strategies/test_admission.py -k 'allocated_grant or shared_grant' -q --disable-warnings --tb=short` — 2 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 240 .venv/bin/python -m pytest tests/strategies/ tests/api/test_hosted_execution_requests.py -q --tb=short --disable-warnings` — 1,415 passed, two skipped and 76 subtests passed during integration
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/strategies/test_execution_authorization.py tests/strategies/test_admission.py tests/strategies/test_risk_policy.py -q --tb=short` — 164 passed and 9 subtests passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -k session_restart -q --tb=short` — 29 passed
- `PYTHON_DOTENV_DISABLED=1 ADMISSION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest tests/integration/test_admission_approvals_postgres.py::TestCapacityRace -k 'trading_budget or shared_cap' -q -x --tb=short` — 3 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated HOSTED_EXECUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest tests/integration/test_hosted_execution_authorization_postgres.py -k SetupDayStopTests -q -x --tb=short --show-capture=no` — 3 passed including retired grants
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated HOSTED_EXECUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 210 .venv/bin/python -m pytest tests/integration/test_hosted_execution_authorization_postgres.py -q --tb=short --disable-warnings` — 19 passed and 2 subtests passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated FUTURES_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest tests/integration/test_futures_rolls_postgres.py::TestRollInvariant -q --tb=short --disable-warnings` — 4 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 150 .venv/bin/python -m pytest tests/strategies/test_live_limit_orders.py tests/strategies/test_execution.py tests/strategies/test_execution_authorization.py tests/strategies/test_setup_loss.py tests/strategies/test_reservations.py tests/strategies/test_admission.py tests/api/test_hosted_execution_requests.py -q --tb=short --disable-warnings` — 426 passed, 20 subtests passed and 4 roll cases failed at the simulated send assertion while the roll and fixture edits were in progress
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 90 .venv/bin/python -m pytest tests/strategies/test_live_limit_orders.py tests/strategies/test_execution.py::ExecutorRollSeamTests tests/strategies/test_execution_authorization.py -q --tb=short --disable-warnings` — 93 passed and 11 subtests passed including the four roll cases after integration

### Remediation 4 · Latency and capacity

**Release check failed.** The original 60-second test passed the tick budget and committed 1,505 of 1,505 callbacks. No blocked inputs, gaps or missed 10 ms deadlines. Tick p95/p99 measured 64.954/75.937 ms. Timer protection p99 rose from 0.424 to 1.075 ms against 0.4664 ms allowed. Wake-up p99 rose from 0.211 to 0.950 ms and evaluator p99 from 0.228 to 0.253 ms. Keep both the deadline and the 10% regression check. No recorded peak replay, longest-session test or deployed capacity proof.

The scheduler and runtime removed the fixed first delay, coalesced simultaneous discovery and separated Redis UI notifications from the durable claim. The worker repository replaced a query per owner with one batch. The writer now leaves preflight capacity for reductions. Session decisions reuse immutable SQL templates and read the post-lock clock within the authority query. The supervisor and overlay enforce matching integer capacity. Changed tests cover the scheduler, runtime, writer saturation, packaging, supervisor and PostgreSQL timing.

The new diagnostic uses distinct synthetic option spreads, actual scheduled evaluation, persisted PostgreSQL exit claims, writer and preflight, with simulated Redis and venue. Each run must have one claim and one matching short buy-back. No exchange transport or fills. It exercises simultaneous breaches separately from the mixed decision test. Nearest-rank p99 is the maximum at these sample counts.

| Simultaneous breaches | Evaluation slots | Samples | Tick to durable claim p50 / p99 ms | Tick to simulated venue p50 / p99 ms |
| --- | --- | --- | --- | --- |
| 1 | 8 | 12 | 29.243 / 42.579 | 104.085 / 168.644 |
| 3 | 8 | 12 | 46.698 / 62.795 | 295.594 / 426.276 |
| 20 | 8 | 20 | 759.012 / 1953.473 | 1647.536 / 2863.181 |
| 20 | 20 | 20 | 163.711 / 487.005 | 2185.129 / 3398.280 |

Before the final repository batching, notification and event-loop changes the three-breach smoke measured claim p99 152.789 ms and handoff p99 481.400 ms. The samples are small. Keep the original evaluation concurrency since raising it slowed the final send. No deployment settings were changed.

Commands and results overlap across runs.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=6 timeout 100 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short` — 1 smoke passed before ledger optimization, protection p99 0.396/1.156 ms
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SESSION_DECISION_PG_TEST=1 timeout 100 .venv/bin/python -m pytest tests/integration/test_session_decisions_postgres.py -q --tb=short --disable-warnings` — 1 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=60 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 180 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short 2>&1 | tail -12; exit ${pipestatus[1]}` — 1 failed at the protection regression assertion
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 150 .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py -q -s --tb=short --disable-warnings 2>&1 | tail -10; exit ${pipestatus[1]}` — 1 passed, 24 synthetic claims and sends
- `HOSTED_SUPERVISOR_CONCURRENCY=20 PROTECTION_LATENCY_ROUNDS=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 150 .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py -q -s --tb=short --disable-warnings 2>&1 | tail -10; exit ${pipestatus[1]}` — 1 passed, 40 claims and sends
- `PROTECTION_MAX_CONCURRENCY=20 HOSTED_SUPERVISOR_CONCURRENCY=20 PROTECTION_LATENCY_ROUNDS=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 150 .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py -q -s --tb=short --disable-warnings 2>&1 | tail -10; exit ${pipestatus[1]}` — 1 passed, 40 claims and sends
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 140 .venv/bin/python -m pytest tests/api/test_protection_scheduler.py tests/sdk/test_worker_protection_runtime.py tests/broker_api/orders/ tests/ops/test_supervisor_packaging.py tests/strategies/test_supervisor.py tests/strategies/test_repository.py::test_session_activation_reserves_one_finite_child_even_after_pause tests/api/test_algo_worker_api.py -q --disable-warnings --tb=short` — 288 passed, 33 opt-in PostgreSQL tests skipped
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated A1_ADMISSION_PG_TEST=1 timeout 150 .venv/bin/python -m pytest tests/broker_api/orders/test_admission_postgres.py -q --tb=short --disable-warnings` — all 33 passed separately

### Remediation 5 · Frontend

Stage 5 used GitHub Copilot Claude through Pi after the provider switch. Strategy details, action dialogs, query keys and API calls carry book context. A moved exit target disables submission. The schedule and authorization panels expose the relevant risk and intervention controls. Offline tests used mocked state. No browser session against an active deployment was performed.

Commands and results overlap across runs.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 90 .venv/bin/python -m pytest tests/api/test_strategy_option_runs_api.py::test_an_explicit_environment_query_cannot_widen_the_scope tests/api/test_strategy_owner_actions_api.py -k 'environment or flatten' -q --tb=short --disable-warnings` — 29 passed, 11 deselected
- `cd frontend-next && npx --no-install vitest run features/strategies/components/{hosted-options-panel,hosted-schedule-panel,hosted-strategy-detail-page,manual-intervention-panel,hosted-authorization-panel}.test.tsx features/strategies/lib/modes.test.ts features/strategies/components/strategies-list-page.test.tsx` — 97 passed and one duplicate label failure initially. All 98 passed after correction and again after the nullable label fix
- `cd frontend-next && npx --no-install vitest run features/strategies/hooks/use-strategies-v2.test.tsx` — 2 passed
- `cd frontend-next && npx --no-install eslint features/strategies/components/exit-now-dialog.tsx features/strategies/components/hosted-authorization-panel.test.tsx features/strategies/components/hosted-authorization-panel.tsx features/strategies/components/hosted-options-panel.test.tsx features/strategies/components/hosted-options-panel.tsx features/strategies/components/hosted-setup-guide.tsx features/strategies/components/hosted-strategy-detail-page.test.tsx features/strategies/components/hosted-strategy-detail-page.tsx features/strategies/components/manual-intervention-panel.test.tsx features/strategies/components/manual-intervention-panel.tsx features/strategies/components/strategy-detail-header.tsx features/strategies/hooks/keys.ts features/strategies/hooks/use-hosted-strategies-queries.ts features/strategies/hooks/use-strategies-v2.ts features/strategies/lib/modes.test.ts features/strategies/lib/modes.ts lib/hosted-strategies/api.ts lib/hosted-strategies/types.ts features/strategies/hooks/use-strategies-v2.test.tsx` — no errors, two existing unused-variable warnings for jobs and reset
- `cd frontend-next && npx --no-install tsc --noEmit --incremental false` — TS2322 on the nullable book label, passed after normalizing null to undefined

### Stage 6a · Latency

**Release check still failed.** The mixed 60-second gate committed 1,505 of 1,505 decisions with no gaps and zero missed 10 ms deadlines. Tick-to-commit p95/p99 measured 60.902/69.947 ms. Protection p99 rose from 0.393 to 1.068 ms against the 0.4323 ms limit. Wake-up p99 rose from 0.191 to 0.955 ms. Evaluation p99 was 0.211/0.222 ms. These are separate percentiles. The timer includes wake-up delay and is measured on a thread in the same process as the ledger load. It does not measure broker turnaround.

**Changes.** `backend/api/services/protection_runtime.py` gives back the evaluation slot before a claimed live option exit waits for a paced send. It retains the per-run lock through persistence, limits concurrent structure submissions to three or the lower configured limit, and keeps paper off the live queue. It reports discrepancies without assuming missing inventory was closed. `tests/sdk/test_worker_protection_runtime.py` checks lock retention and live versus paper submission capacity. `backend/strategies/session_decisions.py` projects the cursor and state on normal reads, imports retry resolution only for a potentially matching predecessor and combines no-op binding validation with the write. `tests/integration/test_session_decisions_postgres.py` challenges wrong trigger, revision, duplicate receipt and changed output.

**Actual protection path.** The scheduler, PostgreSQL claim, writer preflight and fake venue saw exactly one claim and handoff per synthetic spread. At 20 simultaneous breaches the earlier Stage 4 p99 of 1,953.473 ms to claim and 2,863.181 ms to handoff measured 387.838 and 2,738.176 ms in the final run. An initial development run measured 449.739 and 2,803.472 ms. The writer spaces sends at most nine per second. Nineteen intervals alone require at least 2.11 seconds. Do not raise that rate or infer fill times from this diagnostic.

| Three simultaneous breaches | Samples | Claim p99 ms | Simulated handoff p99 ms |
| --- | ---: | ---: | ---: |
| Initial final run | 12 | 104.659 | 660.968 |
| Expanded run with more seeded positions | 36 | 83.712 | 630.492 |
| Matched previous runtime A | 12 | 79.710 | 439.606 |
| Matched current runtime B | 12 | 69.039 | 461.141 |
| Matched current runtime B | 12 | 67.079 | 431.558 |
| Matched previous runtime A | 12 | 64.016 | 435.515 |

Only the runtime module was swapped in the matched comparison. Each test used fresh scratch storage. At these sample counts the reported p99 is the maximum. No reliable speedup at width three is established. Keep capacity and the gate unchanged. Full-session and recorded peak replay remain open.

Test commands and results overlap. All PostgreSQL runs used only disposable databases on port 15433.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/api/test_protection_scheduler.py tests/sdk/test_worker_protection_runtime.py tests/options/test_backup_stop.py -q --disable-warnings --tb=short` — 71 passed initially
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 120 .venv/bin/python -m pytest tests/api/test_protection_scheduler.py tests/sdk/test_worker_protection_runtime.py tests/options/test_backup_stop.py tests/strategies/test_live_limit_orders.py tests/strategies/test_hosted_harness_assertions.py -q --disable-warnings --tb=short` — 170 passed, 11 subtests passed after the paper submit and quote guard changes
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres SESSION_DECISION_PG_TEST=1 HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 260 .venv/bin/python -m pytest tests/integration/test_session_decisions_postgres.py tests/integration/test_session_decision_recovery_postgres.py tests/integration/test_session_decision_rollback_postgres.py -q --tb=short --disable-warnings > /tmp/kite-h1-test_session_decision_rollback_postgres-py.log 2>&1; result=$?; tail -18 /tmp/kite-h1-test_session_decision_rollback_postgres-py.log; exit $result` — 7 passed, repeated after extending receipt tests
**One 155-callback profiling run passed. The two threads issued 1,105 SQL executions and 310 commits before the ledger change.**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=6 timeout 180 .venv/bin/python -c 'import pytest,sys,cProfile,pstats
from tests.integration import test_setup_load_postgres as load
orig=load._dispatch
from threading import local
holder=local()
profiles=[]
def wrapped(*args):
    if not hasattr(holder,"p"):
        holder.p=cProfile.Profile()
        profiles.append(holder.p)
    return holder.p.runcall(orig,*args)
load._dispatch=wrapped
r=pytest.main(sys.argv[1:])
if profiles:
    pstats.Stats(*profiles).strip_dirs().sort_stats("cumtime").print_stats(40)
sys.exit(r)' tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short 2>&1 | tail -49; exit ${pipestatus[1]}
```

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=24 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 180 .venv/bin/python -c 'import sys, pytest; sys.setswitchinterval(0.0001); sys.exit(pytest.main(sys.argv[1:]))' tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short 2>&1 | tail -12; exit ${pipestatus[1]}` — Diagnostic failed at 0.812 ms protection p99 versus 0.397 ms baseline. No thread switch setting was shipped.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=24 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 180 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short 2>&1 | tail -12; exit ${pipestatus[1]}` — Failed under concurrent database tests. All 605 committed, 1.171 ms versus 0.686 ms baseline.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=60 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 180 .venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short 2>&1 | tee /tmp/kite-h1-load60.log | tail -12; exit ${pipestatus[1]}` — Failed relative timer budget on the quiet run
- `HOSTED_SUPERVISOR_CONCURRENCY=20 PROTECTION_LATENCY_ROUNDS=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 150 .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py -q -s --tb=short --disable-warnings 2>&1 | tail -14; exit ${pipestatus[1]}` — One initial burst test passed
- `for width in 3 20; do if [ "$width" = 3 ]; then rounds=4; else rounds=1; fi; HOSTED_SUPERVISOR_CONCURRENCY=$width PROTECTION_LATENCY_ROUNDS=$rounds PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout --signal=INT 150 .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py -q -s --tb=short --disable-warnings 2>&1 | grep -E 'PROTECTION_LATENCY|failed|passed|^E ' |tail -10; result=${pipestatus[1]}; if [ $result -ne 0 ]; then exit $result; fi; done` — Both widths passed
- `HOSTED_SUPERVISOR_CONCURRENCY=3 PROTECTION_LATENCY_ROUNDS=12 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 150 .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py -q -s --tb=short --disable-warnings 2>&1 | tail -14; exit ${pipestatus[1]}` — One expanded test passed
**Four matched tests passed**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres HOSTED_SUPERVISOR_CONCURRENCY=3 PROTECTION_LATENCY_ROUNDS=4 timeout --signal=INT 180 .venv/bin/python -c 'from tempfile import TemporaryDirectory
from pathlib import Path
from subprocess import check_output, run
import sys
with TemporaryDirectory(prefix="kite-h1-ab-") as folder:
    Path(folder,"protection_runtime.py").write_bytes(check_output(["git","show","fef856a:backend/api/services/protection_runtime.py"]))
    for mode in ("previous","current","current","previous"):
        before = "import backend.api.services as p; p.__path__.insert(0,"+repr(folder)+"); " if mode=="previous" else ""
        print("COMPARE",mode, flush=True)
        run([sys.executable, "-c", before+"import pytest,sys;sys.exit(pytest.main(sys.argv[1:]))", "tests/integration/test_protection_latency_postgres.py","-q","-s","--disable-warnings","--tb=short"],check=True)' 2>&1 | grep -E 'COMPARE|PROTECTION_LATENCY|passed|^E |FAILED'; exit ${pipestatus[1]}
```

### Stage 6b · Independent review

**Independent review and fixes.** Two independent reviewers traced the same gap in the code. A queued short could be sent after its hedge had been sold. The server-side exit review also identified a missing short in broker inventory, working manual reductions and a later replacement lot. A follow-up review checked the fixes. An incorrect Practice request could stop a live evaluator before being rejected. The service now rejects that request before starting a Flatten operation. Launch already checks the account against the requested mode. The original paper-default to live override proposed by a reviewer is refused by `validate_account_scope`.

| File | Change and scope |
| --- | --- |
| `backend/api/services/owner_actions.py` | Validate the book before Flatten. Read active jobs and approvals for that environment and account without a history page cutoff. |
| `backend/options/execution/entry_abort.py` | Check each required filled hedge against fresh inventory, sell activity and open claims. |
| `backend/strategies/live_adapter.py` | Repeat entry and quote checks at handoff, reject future or expired quotes and check the order book for governed option reductions. |
| `backend/options/protection/staged_exit.py` | Keep liabilities when a broker row disappears. Require positive short closure evidence before a hedge sale. Exclude a reopened manual lot. |
| `backend/strategies/manual_intervention.py` | Retain verified manual closures across refreshes and flag replacement inventory. |
| `tests/api/test_strategy_owner_actions_api.py` | Verify mismatched Flatten, dry-run and book-specific job and approval behavior. |
| `tests/api/test_option_run_exit_api.py` | Preserve manual close evidence on a subsequent return to the previous net. |
| `tests/options/test_staged_exit_backoff.py` | Check missing short, explicit zero, verified manual close and replacement lots. |
| `tests/integration/test_hosted_live_phase2b_protection_postgres.py` | Check retained owner on unexplained discrepancies and supply broker identity and orders for the lost-reply test. |
| `tests/strategies/test_live_limit_orders.py` | Check queued sells, sell and repurchase, quote age, release timeout, working close and protection races. |
| `tests/integration/test_live_options_c1_2_postgres.py` | Exercise missing and present hedges in the queued short callback with a real parent record. |
| `frontend-next/features/strategies/lib/modes.ts` | Keep books in the available job history selectable after a worker stops. Only the active job, schedule and default can choose the initial view. |
| `frontend-next/features/strategies/lib/modes.test.ts` | Verify a stopped live job remains visible for a dry-run default. |

**Limits.** A manual broker action can still race the last snapshot. Already discarded historical manual-closure evidence cannot be reconstructed. Shared trading-budget accounting can revive consumed holds on reopening and conservatively refuse other setups. A published flat balance is overwritten by the next publication. Do not infer a durable release from a terminal worker or drop prior commitments. Defer recycling shared funds until there is audited flat-cycle proof. Use a fresh, single-cycle setup with explicit funding for the proposed H1 rehearsal. A shared-funded or open-book worker is ineligible for automatic restart. The separate server protection loop still has to run.

**Existing test issue.** `test_delayed_approval_uses_fresh_current_chain_price_safety` at lines 667/671 failed on all three parameters. Its simulated margin timestamp advances ten minutes ahead of admission time. The guard refuses with `LIVE_OPTION_MARGIN_EVIDENCE_STALE` before the expected acceptance, drift or stale-chain decision. Kept the refusal and reported the existing fixture discrepancy. None of the three cases counts as green.

Test commands and results overlap. All PostgreSQL runs used only disposable databases on port 15433.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 90 .venv/bin/python -m pytest tests/api/test_strategy_owner_actions_api.py -q --tb=short --disable-warnings` — 43 API tests passed after the wrong-book and dry-run regressions failed before correction
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 260 .venv/bin/python -m pytest tests/integration/test_strategy_owner_actions_postgres.py -q --tb=short --disable-warnings > /tmp/kite-h1-test_strategy_owner_actions_postgres-py.log 2>&1; result=$?; tail -18 /tmp/kite-h1-test_strategy_owner_actions_postgres-py.log; exit $result` — 4 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 90 .venv/bin/python -m pytest tests/options/test_staged_exit_backoff.py tests/api/test_option_run_exit_api.py -q --tb=short` — 56 passed including replacement inventory. Four replacement regressions failed against the earlier implementation.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 70 .venv/bin/python -m pytest tests/strategies/test_live_limit_orders.py -q -x --tb=short --disable-warnings` — 67 passed plus 11 subtests before the extra future timestamp case. Final scope covered in Stage 6a and area suites.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 110 .venv/bin/python -m pytest tests/integration/test_live_options_c1_2_postgres.py -k queued_hedge -q --tb=short --disable-warnings --show-capture=no` — 2 passed, 30 deselected. Repeated with the final quote guard.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 110 .venv/bin/python -m pytest tests/integration/test_live_options_c1_2_postgres.py -k test_delayed_approval_uses_fresh_current_chain_price_safety -x -q --tb=short --disable-warnings --show-capture=no` — 1 failed at the preexisting margin clock conflict, 29 deselected
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout --signal=INT 1100 .venv/bin/python -m pytest tests/integration/test_live_options_c1_2_postgres.py -k 'not queued_hedge' -v --tb=short --show-capture=no --disable-warnings > /tmp/kite-h1-test_live_options_c1_2_postgres-py.log 2>&1; result=$?; tail -18 /tmp/kite-h1-test_live_options_c1_2_postgres-py.log; exit $result` — 27 passed, 3 failed at the existing margin clock conflict, 2 deselected and tested separately
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout --signal=INT 1100 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_routes_postgres.py -v --tb=short --show-capture=no --disable-warnings > /tmp/kite-h1-test_hosted_live_phase2b_routes_postgres-py.log 2>&1; result=$?; tail -18 /tmp/kite-h1-test_hosted_live_phase2b_routes_postgres-py.log; exit $result` — 4 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 260 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -q --tb=short --disable-warnings > /tmp/kite-h1-test_hosted_live_phase2b_protection_postgres-py.log 2>&1; result=$?; tail -18 /tmp/kite-h1-test_hosted_live_phase2b_protection_postgres-py.log; exit $result` — Initial 260 s timeout with 22 completed cases. Repeated with the longer allowance.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout --signal=INT 300 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -k 'post_acceptance_timeout or protection_caps' -q --tb=short --show-capture=no --disable-warnings` — 5 passed, 1 failed before supplying the missing option tokens, 40 deselected
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout --signal=INT 110 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -k post_acceptance_timeout -vv --tb=short --disable-warnings > /tmp/kite-h1-lost.log 2>&1; result=$?; grep -E '^(ERROR|WARNING|E |FAILED|==== )' /tmp/kite-h1-lost.log |cut -c1-1200 |tail -14; exit $result` — Missing contract identity blocked the first physical send. After supplying real fixture identities the test passed with 45 deselected.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated HOSTED_ISOLATION_TEST=1 timeout --signal=INT 330 .venv/bin/python -m pytest tests/strategies/ tests/options/ -q --tb=short --show-capture=no --disable-warnings -rs > /tmp/kite-h1-area.log 2>&1; result=$?; tail -22 /tmp/kite-h1-area.log; exit $result` — Final run 1,790 passed plus 79 subtests, 1 skipped. The UID/GID handoff test requires root. Initial run 1,784 passed plus 79 subtests, 1 skipped.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout --signal=INT 150 .venv/bin/python -m pytest tests/api/test_option_run_exit_api.py tests/api/test_strategy_owner_actions_api.py tests/api/test_protection_scheduler.py tests/sdk/test_worker_protection_runtime.py tests/broker_api/orders/ -q --tb=short --disable-warnings --show-capture=no -rs > /tmp/kite-h1-api.log 2>&1; result=$?; tail -18 /tmp/kite-h1-api.log; exit $result` — 130 passed, 33 opt-in admission tests run separately
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated A1_ADMISSION_PG_TEST=1 timeout --signal=INT 180 .venv/bin/python -m pytest tests/broker_api/orders/test_admission_postgres.py -q --tb=short --disable-warnings` — 33 passed
- `cd frontend-next && npx --no-install vitest run features/strategies/lib/modes.test.ts features/strategies/components/hosted-strategy-detail-page.test.tsx` — 37 passed
- `cd frontend-next && npx --no-install eslint features/strategies/lib/modes.ts features/strategies/lib/modes.test.ts` — Passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout --signal=INT 1100 .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -v --tb=short --show-capture=no --disable-warnings > /tmp/kite-h1-test_hosted_live_phase2b_protection_postgres-py.log 2>&1; result=$?; tail -18 /tmp/kite-h1-test_hosted_live_phase2b_protection_postgres-py.log; exit $result` — 45 passed and the lost-reply test blocked before reaching the simulated broker initially. After supplying synthetic order-book and contract identity evidence, all 46 passed on the final run.

### Stage 6c · Offline rehearsal

**Local rehearsal only.** No containers, deployed services, production data or broker activity. The real supervisor and loopback API ran two synthetic paper spreads on separate accounts. Each used two distinct worker runs. Each opened once, refused a duplicate with `OPTION_STRUCTURE_ALREADY_OPEN` and exited once. The approval-based run required two simulated owner approvals. The autonomous run had no approval clicks and two automatic executions bound to the same paper grant, version, policy and matching plan edges. Protection stayed with the first run after its worker exited. The second run inherited that same structure. The previous run then failed resolution with `option_run_binding_conflict`. The final checkpoint had no active owner after closure. These were supervised test jobs with a requested exit. They do not prove crash recovery of an open book or stop firing on a real feed. A separate abandoned-claim rehearsal classified one acceptance, one rejection and two unresolved attempts. Notification delivery failed in this offline setup. Redis was deliberately unavailable and the local alert destination was unset. This rehearsal is separate from the five live-data practice sessions.

- `examples/hosted_platform/run_phase5_acceptance.py` generates future synthetic months and timestamps both sides of each synthetic chain. Adds the explicit `--only options_autonomous_restart_hold_close` scenario, captures refusal details and makes the paper order read unavailable only for the two uncertain outcomes. An empty readable paper book is positive evidence of no dispatch.
- `tests/strategies/test_hosted_harness_assertions.py` checks the calendar rollover and the synthetic timestamps against the freeze validator. Also rejects a mismatched grant, plan, child run or approval path.
- `tests/integration/test_autonomy_milestone_postgres.py` exercises two writer instances contending for the same real advisory lock. Quiescing the old writer prevents new sends, keeps out its replacement until shutdown and transfers a persisted budget of two simulated writes across ownership.

In a separate isolation test the Linux child ran with a fixture gateway. The session rollback test refused to discard nonempty decisions. These prove specific mechanisms. A full version rollback with real deployment packaging, open obligations, broker truth and revalidated grants remains outstanding.

Combined temporary evidence `phase5-20261218T072955Z.json` had SHA-256 `37d21c9dc2d991dd1f02ea02bd099b5d4b58bed0b3ec05b77fe2a5980eec6a46`. The first diagnostic counted a final state snapshot as a third evaluation. The final report counts only the two child jobs per spread. Raw temporary logs are outside the repository.

Test commands and results overlap. All PostgreSQL runs used only disposable databases on port 15433.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout 130 .venv/bin/python -m pytest tests/ops/test_watchdog.py tests/ops/test_supervisor_packaging.py tests/ops/test_autonomy_qualification.py tests/api/test_platform_routes.py tests/broker_api/test_kite_session.py -q --tb=short --disable-warnings` — 95 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated HOSTED_ISOLATION_TEST=1 timeout 120 .venv/bin/python -m pytest tests/strategies/test_supervisor_process.py -k isolat -q --tb=short --disable-warnings` — 2 passed, 8 deselected
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout --signal=INT 1100 .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -k 'restart or orphan_recovery' -v --tb=short --show-capture=no --disable-warnings > /tmp/kite-h1-test_hosted_supervisor_lifecycle_postgres-py.log 2>&1; result=$?; tail -18 /tmp/kite-h1-test_hosted_supervisor_lifecycle_postgres-py.log; exit $result` — 31 passed, 15 deselected
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres AUTONOMY_MATRIX_PG_TEST=1 SESSION_DECISION_PG_TEST=1 timeout --signal=INT 1100 .venv/bin/python -m pytest tests/integration/test_autonomy_trigger_matrix_postgres.py tests/integration/test_autonomy_milestone_postgres.py -v --tb=short --show-capture=no --disable-warnings > /tmp/kite-h1-test_autonomy_milestone_postgres-py.log 2>&1; result=$?; tail -18 /tmp/kite-h1-test_autonomy_milestone_postgres-py.log; exit $result` — 170 passed, including 169 simulated trigger cases and the synthetic recovery milestone. These do not exercise every real broker path.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout --signal=INT 1100 .venv/bin/python -m pytest tests/integration/test_autonomy_milestone_postgres.py -v --tb=short --show-capture=no --disable-warnings > /tmp/kite-h1-test_autonomy_milestone_postgres-py.log 2>&1; result=$?; tail -18 /tmp/kite-h1-test_autonomy_milestone_postgres-py.log; exit $result` — 2 passed including the lock transfer and budget continuity test
- `.venv/bin/python -c 'from scripts.autonomy_qualification import template,build_report; from pathlib import Path; r=build_report(template(),Path(".")); print(r["status"],r["authorizes_live"],len(r["candidates"])); assert not r["authorizes_live"] and all(c["status"]=="unqualified" for c in r["candidates"])'` — All 13 empty actions unqualified, authorizes_live false
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/strategies/test_hosted_harness_assertions.py -q --tb=short` — 30 passed initially. All 31 passed with grant and run binding assertions.
**Diagnostic exposed missing contract-level Greek timestamps.**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated ACCEPTANCE_ADMIN_DSN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 650 .venv/bin/python -c 'import tempfile, pathlib
from examples.hosted_platform import run_phase5_acceptance as harness
base = pathlib.Path(tempfile.mkdtemp(prefix="kite-h1-paper-"))
harness.WORKSPACE = base / "workspace"
harness.EVIDENCE_DIR = base / "evidence"
raise SystemExit(harness.main(["--only","options_restart_hold_close","--timeout","180"]))' > /tmp/kite-h1-acceptance.log 2>&1; result=$?; tail -9 /tmp/kite-h1-acceptance.log; exit $result
```

**First attempts exposed expired test contracts, an empty order book in place of a failed read and missing timestamps. Both repaired scenarios then passed.**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated ACCEPTANCE_ADMIN_DSN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 650 .venv/bin/python -c 'import tempfile, pathlib
from examples.hosted_platform import run_phase5_acceptance as harness
base = pathlib.Path(tempfile.mkdtemp(prefix="kite-h1-paper-"))
harness.WORKSPACE = base / "workspace"
harness.EVIDENCE_DIR = base / "evidence"
raise SystemExit(harness.main(["--only","options_restart_hold_close,recovery","--timeout","180"]))' > /tmp/kite-h1-acceptance.log 2>&1; result=$?; tail -9 /tmp/kite-h1-acceptance.log; exit $result
```

**Autonomous paper scenario passed in isolation**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated ACCEPTANCE_ADMIN_DSN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 650 .venv/bin/python -c 'import tempfile, pathlib
from examples.hosted_platform import run_phase5_acceptance as harness
base = pathlib.Path(tempfile.mkdtemp(prefix="kite-h1-paper-"))
harness.WORKSPACE = base / "workspace"
harness.EVIDENCE_DIR = base / "evidence"
raise SystemExit(harness.main(["--only","options_autonomous_restart_hold_close","--timeout","180"]))' > /tmp/kite-h1-autonomous.log 2>&1; result=$?; tail -9 /tmp/kite-h1-autonomous.log; exit $result
```

**All three scenarios passed together. Redis event publication and owner notification delivery were not exercised successfully.**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated ACCEPTANCE_ADMIN_DSN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 650 .venv/bin/python -c 'import tempfile, pathlib
from examples.hosted_platform import run_phase5_acceptance as harness
base = pathlib.Path(tempfile.mkdtemp(prefix="kite-h1-paper-"))
harness.WORKSPACE = base / "workspace"
harness.EVIDENCE_DIR = base / "evidence"
raise SystemExit(harness.main(["--only","options_restart_hold_close,options_autonomous_restart_hold_close,recovery","--timeout","180"]))' > /tmp/kite-h1-combined.log 2>&1; result=$?; tail -9 /tmp/kite-h1-combined.log; exit $result
```

**Protection transfer passed on the autonomous paper account before enabling the checks permanently in the opt-in scenario.**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated ACCEPTANCE_ADMIN_DSN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 650 .venv/bin/python -c 'import tempfile, pathlib
from examples.hosted_platform import run_phase5_acceptance as harness
base = pathlib.Path(tempfile.mkdtemp(prefix="kite-h1-paper-"))
harness.WORKSPACE = base / "workspace"
harness.EVIDENCE_DIR = base / "evidence"
harness.SCENARIOS["options_autonomous_restart_hold_close"].update(stale_exit_policy="exit_on_worker_stale", protection_handover=True)
raise SystemExit(harness.main(["--only","options_autonomous_restart_hold_close","--timeout","180"]))' > /tmp/kite-h1-autoowner.log 2>&1; result=$?; tail -9 /tmp/kite-h1-autoowner.log; exit $result
```

**All three scenarios passed again with protection ownership checks enabled. The 31 harness assertions also passed again.**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated ACCEPTANCE_ADMIN_DSN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 650 .venv/bin/python -c 'import tempfile, pathlib
from examples.hosted_platform import run_phase5_acceptance as harness
base = pathlib.Path(tempfile.mkdtemp(prefix="kite-h1-paper-"))
harness.WORKSPACE = base / "workspace"
harness.EVIDENCE_DIR = base / "evidence"
raise SystemExit(harness.main(["--only","options_restart_hold_close,options_autonomous_restart_hold_close,recovery","--timeout","180"]))' > /tmp/kite-h1-final-owner.log 2>&1; result=$?; tail -9 /tmp/kite-h1-final-owner.log; exit $result
```

### Stage 6d · Delayed approvals

**The three delayed-approval failures are resolved.** In `tests/integration/test_live_options_c1_2_postgres.py`, the route’s margin sample now comes from the existing wall-clock fixture. The live executor’s simulated clock still advances ten minutes, and the three checks still require acceptance, price drift refusal and stale chain refusal respectively. No production margin or price check changed.

Test commands and results overlap. All PostgreSQL runs used only disposable databases on port 15433.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout --signal=INT 240 .venv/bin/python -m pytest tests/integration/test_live_options_c1_2_postgres.py -k test_delayed_approval_uses_fresh_current_chain_price_safety -q --tb=short --disable-warnings --show-capture=no` — 3 passed, 29 deselected on the disposable server. The initial sandbox attempt could not connect to loopback.

### Stage 6e · Rollback and alerts

**Local rollback and notification evidence.** No live credentials, containers or remote services used.

- `tests/integration/test_session_decision_rollback_postgres.py` runs the actual Alembic downgrade from head against both a committed no-op and an undelivered decision. Refusal rolls back the attempted schema changes. The decision hash, active unresolved protection owner, unknown reduction claim and current migration revision survive. The revoked child cannot create a new request. The empty-ledger downgrade still succeeds within a disposable transaction.
- `tests/ops/test_watchdog.py` receives real HTTP posts on an ephemeral loopback port. The application alert arrives with its expected body and headers. HTTP 503 and missing configuration are reported. The watchdog retries a rejected notification and posts recovery. Synthetic watchdog samples replace host probes. The test does not prove a deployed host timer, remote provider, mobile phone receipt or on-host version switch.

Test commands and results overlap. All PostgreSQL runs used only disposable databases on port 15433.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SESSION_DECISION_PG_TEST=1 .venv/bin/python -m pytest tests/integration/test_session_decision_rollback_postgres.py -q --tb=short` — 2 passed. Initial pending-only check also passed.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/ops/test_watchdog.py tests/platform/test_owner_alerts.py -q --tb=short` — 13 passed, 2 loopback tests skipped
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated KITE_TEST_NTFY_LOOPBACK=1 .venv/bin/python -m pytest tests/ops/test_watchdog.py tests/platform/test_owner_alerts.py -q --tb=short` — 15 passed including both loopback tests

### Stage 6f · Peak capture

**No qualifying market trace found locally.** The checked-in example captures and test data cannot stand in for the intended feed at a busy time. The [capture procedure](autonomy-qualification.md#capture-a-peak) now uses the same ordered SDK endpoint as a worker. It needs separately provisioned market-only access and a 20-minute representative window. No remote stream was opened.

- `scripts/ops/capture_peak_offsets.py` accepts a worker credential through a hidden prompt and requests only the ordered market stream. It writes relative milliseconds to a new file, preserves same-millisecond events and prints a digest and unreviewed summary. Stale or reconstructed data, an observed shard changing epoch, a disconnect, missing edge coverage or an aggregate gap over five seconds prevent export.
- `tests/ops/test_capture_peak_offsets.py` checks synthetic frames, clock and gap failures, digest, duplicate timestamps, output protection, error redaction and the actual SDK parser against an in-memory stream.
- `.gitignore` includes just the new utility under the ignored operations directory.
- `documents/operations/autonomy-qualification.md` adds the reviewed capture steps. The existing qualification thresholds and replay checks are unchanged.

Test commands and results overlap. All PostgreSQL runs used only disposable databases on port 15433.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/ops/test_capture_peak_offsets.py -q -x --tb=short` — 17 passed initially and 18 passed after adding the internal gap check
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated KITE_TEST_NTFY_LOOPBACK=1 .venv/bin/python -m pytest tests/ops/test_capture_peak_offsets.py tests/ops/test_autonomy_qualification.py tests/ops/test_watchdog.py tests/platform/test_owner_alerts.py -q --tb=short` — 64 passed initially and 65 passed on the final combined run

### Stage 6g · Timing under load

**The protection timer remains outside the release budget.** The deployed image recipe uses Python 3.14. A temporary CPython 3.14.0 environment ran the unchanged load harness with the relevant pinned dependencies. The local system lacked PostgreSQL headers, so this used `psycopg2-binary==2.9.13` in place of the source build. This was a local interpreter comparison. It does not reproduce the deployment image. The free-threaded environment could not resolve a compatible pinned driver wheel.

| Local diagnostic | Seconds | Durable decisions / offered | Baseline p99 ms | Loaded p99 ms | Allowed ms | Tick commit p99 ms | Result |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Unmodified backend, Python 3.14 | 60 | 1,505 / 1,505 | 0.461 | 1.046 | 0.5071 | 71.278 | Fail |
| 1 µs interpreter switch interval | 30 | 755 / 755 | 0.369 | 0.728 | 0.4059 | 72.300 | Fail |
| Direct database driver prototype | 30 | 755 / 755 | 0.366 | 0.844 | 0.4026 | 87.459 | Fail |
| Two isolated ledger processes | 36 | 905 / 905 | 0.575 | 0.623 | 0.6325 | 186.124 | Short diagnostic passed |
| Same process pool, longer repeat | 60 | 1,505 / 1,505 | 0.378 | 0.516 | 0.4158 | 111.054 | Fail |
| Dedicated worker pipes | 60 | 1,071 / 1,505 | 0.376 | 0.498 | 0.4136 | 262.011 | Fail, five setups blocked |

No run missed the 10 ms timer deadline. The unmodified run spent 0.941 ms p99 waking the thread. A shorter switch interval raised loaded evaluator p99 to 0.409 ms. Moving ledger work across processes reduced interference but did not reliably pass, and the last experiment blocked 434 inputs. All prototypes were local diagnostics on synthetic data using the same ledger SQL. No runtime switch, direct driver adapter, process pool or capacity change was adopted. The process experiments report only the parent’s CPU and memory and cannot serve as deployment measurements. Experimental wrappers remained in the temporary workspace and are not required to run the committed checks.

**Protection under concurrent decisions.** `tests/integration/test_protection_latency_postgres.py` now supports `PROTECTION_LATENCY_WITH_DECISIONS=1`. The scheduler, claim transaction, writer and preflight run with a simulated venue while two threads drive the real SDK and durable ledger across 20 mixed setups. The extra diagnostic fails on missed decision inputs, missing durable commits or no overlap with a claim. The 4 Hz stream, interval and event triggers and one-off scheduled work use the same process. This excludes HTTP, separate hosted children, market transport and venue fills.

| Simultaneous exits | Decision load | Samples | Claim p99 ms | Simulated send p99 ms | Claim / send samples overlapping decisions |
| --- | --- | ---: | ---: | ---: | --- |
| 3 | Off | 12 | 83.622 | 441.406 | — |
| 3 | On | 12 | 66.086 | 471.673 | 6 / 12 |
| 20 | Off | 20 | 478.402 | 3,004.597 | — |
| 20 | On | 20 | 532.306 | 3,030.521 | 15 / 20 |

Width three committed all 155 decisions. Width twenty committed all 235. Every synthetic breach produced one durable claim and one simulated handoff. At these sample sizes p99 is the maximum, so these comparisons do not establish a stable percentage change. They cannot replace the mixed-load gate or prove an acceptable fill time.

Test commands and results overlap. All PostgreSQL runs used only disposable databases on port 15433.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py --collect-only -q` — 1 collected
**2 passed at width three, unloaded then loaded**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PROTECTION_LATENCY_WITH_DECISIONS=0 HOSTED_SUPERVISOR_CONCURRENCY=3 PROTECTION_LATENCY_ROUNDS=4 timeout 240 .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py -q -s --tb=short > /tmp/kite-h1-runtime.RrPeJt/duo3-0.log 2>&1; result=$?; grep -E 'PROTECTION_LATENCY|PROTECTION_DECISION_LOAD|passed,|^E |FAILED' /tmp/kite-h1-runtime.RrPeJt/duo3-0.log | tail -12; if [ $result -ne 0 ]; then exit $result; fi
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PROTECTION_LATENCY_WITH_DECISIONS=1 HOSTED_SUPERVISOR_CONCURRENCY=3 PROTECTION_LATENCY_ROUNDS=4 timeout 240 .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py -q -s --tb=short > /tmp/kite-h1-runtime.RrPeJt/duo3-1.log 2>&1; result=$?; grep -E 'PROTECTION_LATENCY|PROTECTION_DECISION_LOAD|passed,|^E |FAILED' /tmp/kite-h1-runtime.RrPeJt/duo3-1.log | tail -12; if [ $result -ne 0 ]; then exit $result; fi
```

**2 passed at width twenty, loaded then unloaded**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PROTECTION_LATENCY_WITH_DECISIONS=1 HOSTED_SUPERVISOR_CONCURRENCY=20 PROTECTION_LATENCY_ROUNDS=1 timeout 240 .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py -q -s --tb=short > /tmp/kite-h1-runtime.RrPeJt/duo20-0.log 2>&1; result=$?; grep -E 'PROTECTION_LATENCY|PROTECTION_DECISION_LOAD|passed,|^E |FAILED' /tmp/kite-h1-runtime.RrPeJt/duo20-0.log | tail -12; if [ $result -ne 0 ]; then exit $result; fi
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PROTECTION_LATENCY_WITH_DECISIONS=0 HOSTED_SUPERVISOR_CONCURRENCY=20 PROTECTION_LATENCY_ROUNDS=1 timeout 240 .venv/bin/python -m pytest tests/integration/test_protection_latency_postgres.py -q -s --tb=short > /tmp/kite-h1-runtime.RrPeJt/duo20-1.log 2>&1; result=$?; grep -E 'PROTECTION_LATENCY|PROTECTION_DECISION_LOAD|passed,|^E |FAILED' /tmp/kite-h1-runtime.RrPeJt/duo20-1.log | tail -12; if [ $result -ne 0 ]; then exit $result; fi
```

- `UV_PYTHON_INSTALL_DIR=/tmp/kite-h1-runtime.RrPeJt/interpreters uv --no-config venv --python 3.14 /tmp/kite-h1-runtime.RrPeJt/venv && uv --no-config pip install --python /tmp/kite-h1-runtime.RrPeJt/venv/bin/python -c backend/constraints.txt fastapi psycopg2 alembic pytest python-dotenv pyyaml httpx redis asyncpg requests pyjwt databases jsonschema pytz orjson` — Temporary interpreter created, driver build blocked by missing pg_config
- `uv --no-config pip install --python /tmp/kite-h1-runtime.RrPeJt/venv/bin/python -c backend/constraints.txt fastapi psycopg2-binary==2.9.13 alembic pytest python-dotenv pyyaml httpx redis asyncpg requests pyjwt databases jsonschema pytz orjson` — Pinned benchmark dependencies with binary driver installed in the temporary environment
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=60 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 170 /tmp/kite-h1-runtime.RrPeJt/venv/bin/python -m pytest tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short > /tmp/kite-h1-runtime.RrPeJt/stock314.log 2>&1; result=$?; tail -14 /tmp/kite-h1-runtime.RrPeJt/stock314.log; exit $result` — 1 failed on protection p99
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=30 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 140 /tmp/kite-h1-runtime.RrPeJt/venv/bin/python -c 'import sys,pytest; sys.setswitchinterval(0.000001); sys.exit(pytest.main(sys.argv[1:]))' tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short > /tmp/kite-h1-runtime.RrPeJt/gil314.log 2>&1; result=$?; tail -14 /tmp/kite-h1-runtime.RrPeJt/gil314.log; exit $result` — 1 failed on protection p99
**Diagnostic only, 1 failed on protection p99**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=30 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 140 /tmp/kite-h1-runtime.RrPeJt/venv/bin/python -c 'import pytest,sys,contextlib,functools
from backend.strategies.session_decisions import SessionDecisions
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
dialect=postgresql.dialect()
class Row(dict):
    __getattr__=dict.__getitem__
@functools.lru_cache(128)
def sql(stmt):
    return str(stmt.compile(dialect=dialect))
class Direct:
    def __init__(self,engine):
        self.raw=engine.raw_connection()
    def __enter__(self):
        return self
    def __exit__(self,*args):
        self.raw.close()
    @contextlib.contextmanager
    def begin(self):
        try:
            with self.raw.cursor() as cur:
                self.cur=cur
                yield
            self.raw.commit()
        except BaseException:
            self.raw.rollback()
            raise
    def execute(self,stmt,args):
        self.cur.execute(sql(stmt),args)
        return self
    def scalar(self,stmt,args):
        self.execute(stmt,args)
        row=self.cur.fetchone()
        return row[0] if row else None
    def mappings(self):
        return self
    def first(self):
        row=self.cur.fetchone()
        return Row(zip([i[0] for i in self.cur.description],row)) if row else None
    def one_or_none(self):
        assert self.cur.rowcount<=1
        return self.first()
    def one(self):
        assert self.cur.rowcount==1
        return self.first()
orig=SessionDecisions.__init__
def init(self,factory,*args):
    orig(self,lambda:Direct(factory.kw["bind"]),*args)
SessionDecisions.__init__=init
sys.exit(pytest.main(sys.argv[1:]))' tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short > /tmp/kite-h1-runtime.RrPeJt/direct314.log 2>&1; result=$?; tail -14 /tmp/kite-h1-runtime.RrPeJt/direct314.log; exit $result
```

- `UV_PYTHON_INSTALL_DIR=/tmp/kite-h1-runtime.RrPeJt/interpreters uv --no-config venv --python 3.14t /tmp/kite-h1-runtime.RrPeJt/venv-t && uv --no-config pip install --python /tmp/kite-h1-runtime.RrPeJt/venv-t/bin/python --only-binary :all: --dry-run -c backend/constraints.txt fastapi psycopg2-binary==2.9.13 alembic pytest python-dotenv pyyaml httpx redis asyncpg requests pyjwt databases jsonschema pytz orjson` — Temporary Python 3.14t driver wheel compatibility check failed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=36 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 146 /tmp/kite-h1-runtime.RrPeJt/venv/bin/python /tmp/kite-h1-runtime.RrPeJt/load_ledger.py tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short > /tmp/kite-h1-runtime.RrPeJt/proc314.log 2>&1; result=$?; tail -14 /tmp/kite-h1-runtime.RrPeJt/proc314.log; exit $result` — Temporary worker pool diagnostic, 1 passed
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=60 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 170 /tmp/kite-h1-runtime.RrPeJt/venv/bin/python /tmp/kite-h1-runtime.RrPeJt/load_ledger.py tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short > /tmp/kite-h1-runtime.RrPeJt/proc314b.log 2>&1; result=$?; tail -14 /tmp/kite-h1-runtime.RrPeJt/proc314b.log; exit $result` — Temporary worker pool repeat, 1 failed on protection p99
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_SECONDS=60 SETUP_LOAD_REQUIRE_BUDGET=1 timeout 170 /tmp/kite-h1-runtime.RrPeJt/venv/bin/python /tmp/kite-h1-runtime.RrPeJt/load_pipes.py tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short > /tmp/kite-h1-runtime.RrPeJt/pipe314.log 2>&1; result=$?; tail -14 /tmp/kite-h1-runtime.RrPeJt/pipe314.log; exit $result` — Temporary worker pipes, 1 failed on incomplete decisions and also exceeded protection p99

### Stage 6h · Independent two-leg paper stop

**Server-triggered H1-shaped exit, simulated market.** `tests/integration/test_paper_execution_postgres.py` adds a two-leg bull call spread to the existing real paper runtime test. After the strategy worker is marked closed, the first protection poll leaves the position untouched. A synthetic adverse mark triggers the frozen premium stop. Exactly the short is bought back. A newly constructed protection runtime then releases the hedge and repeated evaluations finish with two total closing orders, no residual positions in either the paper account or the strategy projection, and an exited option run. The test fails if it tries to load a broker client or use a whole-book exit. This rebuilds an in-process runtime and retains PostgreSQL state. It does not exercise a host reboot. All quantities and thresholds are synthetic.

The existing lost-reply test verifies one simulated submission when an owner exit races server protection and the reply disappears. A separate simulated manual intervention retained its original 60-second deadline across restarts and requested the exit once. The manual intervention test mocks the execution boundary. This evidence complements the autonomous grant rehearsal in 6c. No new category has qualified.

Test commands and results overlap. All PostgreSQL runs used only disposable databases on port 15433.

- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated PAPER_EXEC_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout --signal=INT 210 .venv/bin/python -m pytest tests/integration/test_paper_execution_postgres.py::test_ready_made_protection_closes_paper_shorts_first -q --tb=short --disable-warnings --show-capture=no -k bull_call_spread` — 1 passed, 4 deselected
**5 paper protection cases passed. The two targeted owner and intervention restart cases passed with two unrelated cases deselected.**

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated PAPER_EXEC_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout --signal=INT 210 .venv/bin/python -m pytest tests/integration/test_paper_execution_postgres.py::test_ready_made_protection_closes_paper_shorts_first -q --tb=short --disable-warnings --show-capture=no
first=$?
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout --signal=INT 165 .venv/bin/python -m pytest tests/integration/test_option_run_owner_exit_postgres.py -k 'owner_reply_lost_while_protection_triggers_survives_restart or manual_intervention_recovers_first_deadline_and_claim' -q --tb=short --disable-warnings --show-capture=no
second=$?
exit $((first + second))
```

### Stage 6i · Gateway recovery, rollback and phone delivery

**What changed**

- `backend/strategies/supervisor_isolation.py` mounts only the packaged socket's dedicated directory read-only. A replacement socket is visible to an existing isolated process. Operator-supplied paths keep file-only mounts.
- `worker_gateway_entrypoint.py` locks that directory, checks its identity and mode, and removes a stale owned socket only after connection refusal and a matching inode check. A competing starter, listener or unexpected entry blocks startup.
- `Dockerfile.supervisor` adds Python 3 for gateway startup under the gateway UID.
- `compose.supervisor.yml` points both the health probe and runner at the same endpoint.
- `documents/operations/worker-gateway.nginx.conf` separates the socket from nginx's PID and temp files.
- `tests/strategies/test_supervisor_process.py` proves connection to a replacement server in the same sandbox and refusal of writable or contaminated directories.
- `tests/ops/test_supervisor_packaging.py` checks the shared path, entrypoint, mutual exclusion, stale socket recovery and live socket and regular file preservation.
- `tests/ops/test_worker_gateway.py` uses the updated listener in its HTTP and WebSocket drill.
- `documents/kite-algo-platform-reference.md` describes the upgrade and retry boundary.
- `documents/plans/2026-12-17-autonomous-master-plan.md` separates the five release steps and records remaining evidence.
- `documents/operations/autonomy-engineering-review.md` records commands, results and limits.

**Gateway.** The original e20eec3 drill retained connectivity after SIGHUP. An orderly shutdown and fresh nginx left the old sandbox disconnected because its file mount pinned the original socket. A new worker connected in 303 ms. Separately, killing a test nginx with SIGKILL left a stale socket. An unguarded restart exited 1 with EADDRINUSE. The corrected tests exercised real nginx 1.22.1, socat and bubblewrap against an ephemeral synthetic API. The only substitutions were fixture paths, child source, the test UID and upstream. All 11 upstream requests per corrected drill used worker prefixes. Headers, unauthenticated requests, forbidden routes and a WebSocket frame were checked. A fresh connection from the same child returned HTTP 200 after 53 ms on orderly restart and 103 ms on forced restart. A replacement child passed after 252 and 336 ms respectively. These are individual observations of retry connectivity. A lost request receives no automatic permission to resubmit. During the crash, startup stopped before strategy import.

**Application switch.** Five native processes used e20eec3 and fef856a modules against disposable PostgreSQL. A quiesced writer kept its sole lock. The standby refused dispatch. The previous revision read the evidence and a trial write failed with SQLSTATE 25006. The candidate returned with the same pending decision, unknown reduction and unresolved protection owner. The worker token was still revoked, with DECISION_AUTHORITY_LOST and zero requests or plans. Disconnecting the writer blocked dispatch. Recovery reacquired one lock and retained the synthetic budget entry. The scratch database was removed by the harness. This proves preservation and refusal. Unknown work still requires reconciliation.

**Phone.** At 13:51:14 IST on 18 December the isolated application sender delivered one labelled H1 test to the existing ntfy channel. Provider HTTP 200, message matched and Krishna confirmed receipt. No endpoint or credentials belong in evidence. The host timer was active and its last run successful. An authenticated read returned HTTP 200 for readiness but 404 for the new watchdog route. The deployed watchdog-to-phone path has yet to be demonstrated.

**Deployment boundary.** No containers or production services were changed or restarted. Rebuild the gateway and runner together with the matching config after draining old workers. Preserve the new endpoint directory on restart and verify existing volume ownership, UID 10003 and the configured child GID. On an authorized test stack repeat with distinct users and the deployment security profile, confirm watchdog outage and recovery notifications, verify application and dependency restoration, and cross-check broker evidence and outstanding work before reopening. No practice or trading authorization follows.

**Commands and results.** Local scratch scripts and logs are retained privately in `_local/autonomy/h1-e20eec3.bOOEXQ/drills/`. Run the original gateway drill against the original checkout only. The final suite includes the earlier test selection.

- `timeout 90 .venv/bin/python -u /tmp/kite-6i-switch/run.py` — one application switch passed.
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/home/krishna/kite-algo PYTHON_DOTENV_DISABLED=1 timeout 35 /usr/bin/python3 -u /tmp/kite-6i-gateway/drill.py` — original drill reproduced the disconnection.
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/home/krishna/kite-algo PYTHON_DOTENV_DISABLED=1 timeout 35 /usr/bin/python3 -u /tmp/kite-6i-gateway/reconnect.py` — one clean restart passed.
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/home/krishna/kite-algo PYTHON_DOTENV_DISABLED=1 timeout 35 /usr/bin/python3 -u /tmp/kite-6i-gateway/kill_restart.py` — one forced restart passed.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated HOSTED_ISOLATION_TEST=1 HOSTED_WORKER_GATEWAY_NGINX=/tmp/kite-6i-gateway/nginx-root/usr/sbin/nginx .venv/bin/python -m pytest tests/strategies/ tests/ops/test_supervisor_packaging.py tests/ops/test_worker_gateway.py -q --tb=short --disable-warnings` — 1,362 passed, 1 skipped, 76 subtests passed before adding crash recovery.
- `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated HOSTED_ISOLATION_TEST=1 HOSTED_WORKER_GATEWAY_NGINX=/tmp/kite-6i-gateway/nginx-root/usr/sbin/nginx .venv/bin/python -m pytest tests/strategies/ tests/ops/test_supervisor_packaging.py tests/ops/test_worker_gateway.py -q --tb=short --disable-warnings -rs` — 1,363 passed, 1 skipped, 76 subtests passed, two warnings. Only `test_child_identity_reads_source_writes_scratch_cannot_alter_source` required root to drop privileges.

### Stage 6j · Full session and peak replay

**Scope.** Candidate `de8f11283f405ada53281fa7b85b1da57e23e3f1` from a clean Git archive. The isolated harness uses 20 setups with two decision threads and two pooled database connections. Five consume a common sequence, five run each second, five receive events each second and five run once. Each callback increments state without sending a proposal. The timer separately measures an in-process five-position MIS protection evaluation including thread wake-up. CPU and RSS refer to the Python test process. This does not time the entire hosted stack, a broker fill or a real session of practice. Machine was a shared KVM x86_64 guest with 10 logical CPUs and 15,983,836 KiB of memory. CPython 3.14.0 and disposable PostgreSQL on port 15433. No deployment capacity change.

**Window.** For non-expiring H1 index options the longest regular session used here runs from 09:15 to 15:45 IST, or 23,400 seconds. [NSE market timings](https://www.nseindia.com/market-data/market-timings) and [Zerodha's expiry exception](https://zerodha.com/z-connect/general/changes-to-closing-auction-session-cas) distinguish the earlier 15:30 close for expiring index contracts. The imported NSE cash calendar on 18 December and `backend/strategies/market_session.py` currently use 15:30 for the platform’s NFO window. The schedule can stop 15 minutes early for later expiries. Verify a contract-aware schedule before claiming full coverage. No trading hours were expanded here.

**Attempts.** The original 22,500-second cash-window run was interrupted after the calendar check. The first 23,400-second attempt on e20eec3 reached 6,548 commits and then stopped advancing during another test suite. It was interrupted after 692 seconds and retained as a failed attempt. The fresh run started at 14:01:03 IST on de8f112 without another test suite. The harness blocks a setup for the rest of the run if its last callback is still outstanding at the next arrival. At about 14:17:19 IST, four stream consumers stopped advancing at 1,878 commits each. A read of the disposable ledger confirmed that one stream and ten periodic callbacks continued. This proves a missed processing window in this harness. Actual hosted streaming uses a separate backlog and freshness policy in `sdk/python/kite_algo_worker/cadence.py`. The blocked count cannot predict a number of missed live orders.

**Peak input.** A passive subscriber recorded 24,353 NIFTY 50 index arrival times between 13:47 and 15:29 IST, retaining only relative integer milliseconds. It observed both boundaries, zero clock reversals, zero shard changes, zero intervals above five seconds, and a maximum publisher-to-reader age of 42 ms. The feed lacked epoch and sequence fields. It cannot prove exchange continuity, coverage of the option legs, or the busiest window of the entire day. Among 4,921 whole-second starts, rank by total count, then maximum one-second bucket, then earliest. The selected interval 14:18:58–14:38:58 IST contains 4,785 observations. First and last offsets were 173 and 1,199,924 ms, with intervals between 14 and 502 ms. No smoothing or padding. At 2× the mean is 7.975 arrivals per second and the shortest interval is 7 ms. SHA-256 of the complete relative trace is `47c3a2349328460badf82209e1f66487dcb4701136bf897f1378d99773c225a2`. The replay input digest is `3b442191acb5086a2db32118a5f11daf4e30d340a2dee8e3cd788ebbf69e77d9`.

**Independent review.** A separate reviewer recomputed the full trace digest and selection. Eleven windows tied for count and maximum one-second bucket (five arrivals). The earliest produced the same JSON bytes. This verifies selection and integrity. Missing publisher sequence evidence still prevents a feed-completeness claim.

**Where progress stopped.** At 15:36:34 IST the last stream had committed 11,386 decisions, five interval consumers had committed 5,694 each and five event consumers 5,693 each. The five one-offs completed once. The full-duration run then continued measuring timer probes and counting blocked inputs, with no further commits. This left roughly 4 hours 55 minutes without decision processing. The overall protection p99 of 0.396 ms versus 0.366 ms baseline is therefore unsuitable for a sustained-load claim. Nine probes exceeded the 10 ms deadline. These are software timer samples. The test never placed an order.

In the separate replay all five stream consumers stopped at observation 234, about 29.34 seconds into the replay. The next observation followed 125.5 ms later. The first two consumers took approximately 135 ms between the decision and commit timestamps alone. This happened before the 10 ms and 7 ms pairs at 39 and 67 seconds. Reproduce the first 70 seconds with one real paper worker and compare backlog, database time and callback completion against this two-thread harness before changing runtime limits. The precise cause of the slowdown is unconfirmed.

For scale, the 6g single-breach sample under decision load measured 48.359 ms to claim and 204.218 ms to simulated handoff (12 samples, p99 equals maximum). Twenty simultaneous exits measured 532.306 ms and 3,030.521 ms. The earlier 0.585 ms timer difference is small relative to those handoffs. The long pauses and missed processing windows warrant investigation even if only one spread is intended. No fill time or financial loss can be inferred here.

**Reproduction.** Private local inputs, command wrappers and output are under `_local/autonomy/h1-e20eec3.bOOEXQ/de8f112/`, with the original capture one directory above. Use the archived source as the working directory. Each invocation has its own disposable database and the same 30-second timer baseline. No broker, container or real funds were used.

```sh
cd /home/krishna/kite-algo/_local/autonomy/h1-e20eec3.bOOEXQ/de8f112/source
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_SECONDS=23400 SETUP_LOAD_PG_TEST=1 SETUP_LOAD_REQUIRE_BUDGET=1 timeout --signal=INT --kill-after=90 23700 /tmp/kite-h1-runtime.RrPeJt/venv/bin/python -u -m pytest tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated SETUP_LOAD_PG_TEST=1 SETUP_LOAD_REQUIRE_BUDGET=1 SETUP_LOAD_PEAK_OFFSETS="/home/krishna/kite-algo/_local/autonomy/h1-e20eec3.bOOEXQ/de8f112/peak-offsets.json" timeout --signal=INT --kill-after=75 850 /tmp/kite-h1-runtime.RrPeJt/venv/bin/python -u -m pytest tests/integration/test_setup_load_postgres.py -q -s --disable-warnings --tb=short
```

**Both invocations failed** at `test_mixed_setup_load` on incomplete work. The table uses raw metrics. Each timing series is p50 / p95 / p99 / maximum in milliseconds. Commit percentiles describe only the completed inputs.

| Measurement | Full session | Observed peak at 2× |
| --- | ---: | ---: |
| Offered | 585,005 | 29,930 |
| Committed | 75,838 | 7,175 |
| Blocked | 509,167 | 22,755 |
| Setups stopped | 15 | 5 |
| Ledger writes | 151,676 | 14,350 |
| Baseline probes | 3,001 | 3,001 |
| Loaded probes | 2,340,001 | 60,001 |
| Missed 10 ms deadlines | 9 | 0 |
| Wall seconds under test | 23,400.001 | 600 |
| CPU seconds | 621.806 | 34.72 |
| Peak RSS in KiB | 130,584 | 117,924 |
| Drain in ms | 0.936 | 0.321 |
| Queue | 35.840 / 100.046 / 167.845 / 1596.745 | 32.087 / 70.946 / 85.028 / 161.040 |
| All commits | 53.015 / 120.472 / 212.777 / 2095.653 | 47.452 / 88.038 / 103.625 / 176.004 |
| Tick to commit | 19.777 / 51.273 / 65.049 / 1676.549 | 34.586 / 58.564 / 69.641 / 176.004 |
| Baseline timer | 0.202 / 0.299 / 0.366 / 4.455 | 0.156 / 0.266 / 0.323 / 2.710 |
| Loaded timer | 0.175 / 0.300 / 0.396 / 19.551 | 0.168 / 0.310 / 0.626 / 6.643 |
| Baseline wake delay | 0.107 / 0.148 / 0.167 / 4.247 | 0.094 / 0.138 / 0.161 / 2.495 |
| Loaded wake delay | 0.098 / 0.144 / 0.212 / 19.335 | 0.096 / 0.156 / 0.522 / 6.512 |
| Baseline evaluator | 0.095 / 0.158 / 0.195 / 0.343 | 0.062 / 0.128 / 0.168 / 0.304 |
| Loaded evaluator | 0.078 / 0.155 / 0.193 / 9.134 | 0.072 / 0.143 / 0.183 / 0.930 |

Raw metrics SHA-256 digests are `7d92c70fded56838e5f2f3890c9eb52c41cedad00be8c6010099448762e3eab9` (soak) and `779d10ec31c792ad36bbb5091e330afbf8ae13031287791ff71093f85613fd51` (peak). Both runs retain the original release thresholds. No release sign-off.

## Stage 6k · SDK imports and request checks

The Python 3.14 cold import probe used seven new processes per case on the same host. Median elapsed time and peak RSS fell from 260.2 ms / 35,004 KiB to 40.8 ms / 17,636 KiB for the package and from 247.7 ms / 35,516 KiB to 50.0 ms / 20,084 KiB for the hosted module. Constructing a sync client including import went from 239.5 ms / 35,176 KiB to 223.8 ms / 32,468 KiB. This measures local startup. It excludes attach, networking and trading latency.

- `sdk/python/kite_algo_worker/__init__.py` defers the HTTP clients using the existing lazy exports.
- `sdk/python/kite_algo_worker/managed_run.py` forwards the nonce on logging, reports reasonless refusals and checks a proposal against its frozen plan before requesting execution. Old first responses without a kind remain supported.
- `examples/hosted_platform/autonomy/recipes.py` uses the actual account and decision-log fields.
- `examples/hosted_platform/autonomy/paper_session_capture.py` counts observed no-op receipts in this process. The durable state stays in the ledger.
- `tests/sdk/test_lazy_package.py` checks delayed imports and public client identities.
- `tests/sdk/test_worker_practice.py` exercises the hosted attribution shape.
- `tests/sdk/test_worker_practice_capture.py` covers the 1,000-observation log with no state on receipts.
- `tests/sdk/test_worker_sdk.py` checks attached and unattached decision logs.
- `tests/sdk/test_worker_sdk_proposals.py` covers mismatched or unverifiable retries, normal targets and repeat refusal.
- `tests/sdk/test_worker_sdk_transport_parity.py` checks sync and async log transport.
- `documents/kite-algo-platform-reference.md` §4.5, the master plan §5.7 and this record track behavior and verification.

Independent review reproduced an existing limitation in `backend/strategies/proposals.py::_resolve_existing`. Reusing one evaluation ID with identical payload and a different target kind can return the old plan. The combined SDK method now refuses to request that plan. Raw clients must keep the same target for retries. No backend digest, approval or execution rules changed.

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest tests/sdk/ -q --tb=short --disable-warnings -rs
```

424 passed, one optional missing-dependency case skipped because the dependencies were installed. This included the initial 6l changes in the worktree. The updated authoring checks follow below.

## Stage 6l · Hosted paper examples

- `sdk/python/kite_algo_worker/hosted.py` derives a finite evaluation from the hosted identity, delegates session execution to the durable SDK and polls a single request. An unrecorded progress update stops polling. Transport timeouts still apply.
- `sdk/python/kite_algo_worker/cadence.py` reports progress from active tick input at most once per five seconds. The supervisor heartbeat alone cannot establish child progress. There is no synthetic idle or reconstruction heartbeat.
- `sdk/python/README.md` explains the two workflows and approval deadlines. A finite request can outlive the worker's wait. Reject late approvals.
- `examples/hosted_platform/autonomy/h1_paper_spread.py` runs one fresh paper NIFTY bull call spread with premium and time exits.
- `examples/hosted_platform/autonomy/h1_paper_spread.schema.json` describes index threshold, lots and expiry.
- `examples/hosted_platform/autonomy/monthly_etf.py` sets an absolute target from verified CNC holdings plus the requested monthly units.
- `examples/hosted_platform/autonomy/monthly_etf.schema.json` requires a positive integer monthly increment.
- `tests/sdk/test_hosted_bootstrap.py` checks identity, requests, progress, terminal outcomes and timeout.
- `tests/sdk/test_paper_strategy_examples.py` checks paper-only guards, the actual ready-made builder and monthly decision inputs against synthetic API replies.
- `tests/sdk/test_cadence.py` covers stream progress timing and refusal before the next claim.
- `tests/sdk/test_worker_practice_capture.py` acknowledges progress in the capture fixture.
- The platform reference §§4.5–4.6, master §5.7 and this record describe behavior and proof limits.

**Isolated rehearsal.** The first spread attempt returned early on a queued request, leaving a recovery block. Waiting for a terminal receipt let both final child processes finish with job status `stopped`, no recovery block and one request each. Both used the phase 5 harness, scratch PostgreSQL, a real local HTTP API, supervisor and SDK child, paper grant, synthetic clock, calendar and chain. The fixture used `nearest` for an available later expiry and two 50-unit lots. Only the 20% premium stop and 15:10 IST time exit were active. After the child exited, a simulated adverse price in one run and a clock crossing from 15:09:58 to 15:10:01 in another produced one 100-unit short buy-back each. A new protection runtime loaded the durable state, closed the 100-unit hedge and stayed flat on repeated evaluation. Redis broadcasts were unavailable by design.

**Monthly ETF.** Two independent ASGI and PostgreSQL probes used a synthetic January holiday, first session January 4 and 09:24 IST catch-up. The actual SDK submitted a target of nine from seven published units. Rejection produced no new order. In the approved paper probe the dispatcher and paper executor produced one simulated buy of two at ₹100.25. A new run with a different schedule ID returned `decision_already_completed` in both cases. Neither probe uses market prices from the timing trace.

**Verification.** SDK directory 426 passed, one skipped because the numerical dependencies were present. The isolated wheel built locally at the existing version, installed into a scratch directory and passed 49 focused tests. No release was published. The following local commands include scratch probes, which are retained on this workstation only. Both spread checks and both ETF checks passed.

```sh
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest tests/sdk/ -q --tb=short --disable-warnings -rs
set -eu
work=$(mktemp -d /home/krishna/kite-algo/_local/autonomy/sdk-pilot.K6sEUU/wheel.XXXXXX)
echo "$work"
export PYTHON_DOTENV_DISABLED=1 PYTHONDONTWRITEBYTECODE=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated
git ls-files -z -- sdk/python/README.md sdk/python/pyproject.toml ':(glob)sdk/python/kite_algo_worker/**/*.py' | tar -cf - --null -T - | tar -xf - -C "$work"
.venv/bin/python -m pip wheel --no-deps --no-build-isolation --no-index "$work/sdk/python" -w "$work"
.venv/bin/python -m pip install --no-deps --no-index --target "$work/install" "$work"/*.whl
PYTHONPATH="$work/install:." .venv/bin/python -c 'import os, sys, pathlib, kite_algo_worker as k
assert pathlib.Path(k.__file__).is_relative_to(sys.argv[1]), k.__file__
assert "requests" not in sys.modules and "httpx" not in sys.modules
from kite_algo_worker.hosted import ChildContext
assert all(hasattr(ChildContext, attr) for attr in ("propose_and_execute_once", "request_decision_execution", "wait_for_execution"))
import pytest
raise SystemExit(pytest.main(["tests/sdk/test_hosted_bootstrap.py","tests/sdk/test_paper_strategy_examples.py","tests/sdk/test_worker_sdk_proposals.py","-q","--tb=short","--disable-warnings"]))' "$work/install"
/usr/bin/env -i HOME=/home/krishna/kite-algo/_local/autonomy/sdk-pilot.K6sEUU PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated ACCEPTANCE_ADMIN_DSN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 145 .venv/bin/python /home/krishna/kite-algo/_local/autonomy/sdk-pilot.K6sEUU/h1stop.py && /usr/bin/env -i HOME=/home/krishna/kite-algo/_local/autonomy/sdk-pilot.K6sEUU PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated ACCEPTANCE_ADMIN_DSN=postgresql://postgres:testonly@127.0.0.1:15433/postgres timeout 145 .venv/bin/python /home/krishna/kite-algo/_local/autonomy/sdk-pilot.K6sEUU/h1time.py
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated timeout --signal=INT 70 .venv/bin/python -B -m pytest -p no:cacheprovider -o faulthandler_timeout=30 _local/autonomy/sdk-monthly-probe/test_fill.py _local/autonomy/sdk-monthly-probe/test_monthly.py -q -s -x --tb=short
```

## Stage 6m · Watchdog and trading windows

- `scripts/ops/watchdog.py` reads the HTTP status separately from the body. An authenticated missing route names the app/version mismatch. Only HTTP 401 prompts a single login retry per sample.
- `tests/ops/test_watchdog.py` checks that a 404, a service failure and an unreachable host leave prior protection incidents open without attempting login.
- Platform reference §2, the master §5.7 and this record document the monitoring boundary.

**Recovery.** A loopback HTTP fixture with real curl, synthetic auth, health dependencies, container results and notification receiver observed two 404 responses, one incident, no login attempts, then a 401, one login, a 200 and one recovery. The next sample reused the session. The existing deployment previously returned 404. No deployed endpoint was probed or updated in this stage.

The isolated gateway checks used local nginx, socat and bwrap with the same test UID, and synthetic upstream routes. The existing worker reconnected in 39 ms after an orderly stop and 77 ms after a forced stop. During the outage a fresh launch failed closed. A separate local application switch from the 6c14207 baseline to fef856a and back retained unresolved evidence, rejected a revoked worker and enforced one writer. The forced disconnection produced an expected closed-connection diagnostic. No container recovery or distinct-user proof follows from these rehearsals. Keep the 6i deployment checks open.

**Trading windows, IST.** [Zerodha's December change](https://zerodha.com/z-connect/general/changes-to-closing-auction-session-cas) keeps the regular equity close at 15:30. The auction opens at 15:31 and ends randomly from 15:38 to 15:40. The index derivatives expiry-day close is 15:30. Other index and all stock derivatives close at 15:45. Expiry settlement uses 15:00–15:30 VWAP. MIS square-off is a separate broker deadline, 15:25 for equities and 15:26 for derivatives.

The app's worker MIS defaults remain 15:20 and 15:25 respectively (`backend/app/background.py:67-75`). The verified session gate and watchdog use an exchange window without a contract expiry discriminator (`backend/strategies/market_session.py:143-183`, `backend/platform/status.py:447-458`). With a normal NSE CM calendar the NFO gate can close 15 minutes early. Do not extend every contract to 15:45. Before using that interval, distinguish contract type and expiry across scheduling, admission and monitoring. The spread example avoids same-day expiry and requests a time exit by 15:10 or earlier on a shortened day. This is a trigger time. Execution and fills still need independent evidence.

**Checks.** The combined watchdog, packaging, gateway and API suite passed 56 tests at the normal umask. Its first run with a private scratch umask of 077 produced 55 passes and one `test_gateway_recovers_only_a_stale_socket` failure, `worker_gateway_entrypoint.py:15`. The directory had mode 0700 instead of the required 0750. No permission check was relaxed. The five calendar and cutoff test files passed 93 tests. One local route drill passed. The gateway and switch probes repeated the 6i procedure with scratch scripts under `/tmp/kite-pilot-ops.uh1NhC/`.

```sh
umask 022; PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated KITE_TEST_NTFY_LOOPBACK=1 HOSTED_WORKER_GATEWAY_NGINX=/tmp/kite-6i-gateway/nginx-root/usr/sbin/nginx .venv/bin/python -m pytest tests/ops/test_watchdog.py tests/ops/test_supervisor_packaging.py tests/ops/test_worker_gateway.py tests/api/test_platform_routes.py -q --tb=short --disable-warnings
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest tests/strategies/test_market_session.py tests/strategies/test_mis_squareoff_harness.py tests/strategies/test_schedule_next_occurrence.py tests/options/test_expiry_policy.py tests/options/test_options_market_expiry_selectors.py -q -rs --tb=short --disable-warnings
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -B /tmp/kite-pilot-ops.uh1NhC/watchdog_route_drill.py
```

## Stage 6n · One hosted worker at twice the recorded peak

**Pass for the one-worker diagnostic. Keep the release hold.** The same 4,785 NIFTY arrival offsets used in 6j were played over 600 seconds. All 4,785 callbacks committed one consecutive no-op each. The final state, revision and cursor agreed at 4,785. Zero queue drops, gaps, pending triggers or execution requests. On 23 occasions the next input arrived before the worker received the prior response. It continued each time, including beyond updates 234 and 235, which reached the ledger timestamp in 46.161 and 38.758 ms.

| From scheduled arrival, milliseconds | p50 | p95 | p99 | Maximum |
| --- | ---: | ---: | ---: | ---: |
| PostgreSQL row timestamp | 39.259 | 61.969 | 88.539 | 169.798 |
| API commit response ready | 43.156 | 73.781 | 104.563 | 182.565 |
| SDK received the receipt | 43.722 | 74.365 | 105.151 | 183.107 |

The row timestamp is recorded within the transaction. Worker receipt includes the return path after commit. Use that last row for observed worker latency. The child issued 118 successful progress requests. The fixture independently called the supervisor heartbeat service 19 times every 30 seconds with a 120-second lease. Both timestamps persisted. A separate six-second smoke passed 48/48 and the earlier 70-second slice on de8f112 passed 558/558.

**Method and limits.** The immutable 7c7b5cb SDK ran on CPython 3.14.0 in a child process against a loopback CPython 3.11.2 API, with worker authorization, SSE, ordered market queue, the observation callback from `paper_session_capture.py` and disposable PostgreSQL. The replay used synthetic prices, sequence numbers, calendar and instruments. No order-producing callbacks, Go feed, Redis, gateway, actual supervisor process or broker were involved. The original recording cannot demonstrate price-dependent behavior or original feed completeness. The spread and ETF used separate synthetic markets in 6l. This result does not measure simultaneous exits, protection latency or capacity across setups. The 6j mixed-load and protection limits still apply.

**Fixture correction.** The first timing fixture supplied a protocol-zero socket. The installed asyncio stack omitted TCP_NODELAY. A standalone HTTP probe reproduced approximately 44 ms per response versus 0.8–0.9 ms with explicit IPPROTO_TCP, matching the protocol used by Uvicorn's normal host/port listener. Only the scratch listener changed. The old 6j overload results were not rerated.

**Evidence.** Local-only artifacts under `_local/autonomy/pilot-sdk-replay/`. Input SHA-256 `3b442191acb5086a2db32118a5f11daf4e30d340a2dee8e3cd788ebbf69e77d9`. Full log SHA-256 `dbea9d6d335c0a54e8ef7108ad929d096dc834131d9f77768e65e16621f2c00c`. Each replay command passed one targeted check. The master §5.7 and this report record the results.

```sh
scratch=/home/krishna/kite-algo/_local/autonomy/pilot-sdk-replay
/bin/sh "$scratch/run.sh" /home/krishna/kite-algo/_local/autonomy/h1-e20eec3.bOOEXQ/de8f112/source de8f11283f405ada53281fa7b85b1da57e23e3f1 70
/bin/sh "$scratch/run.sh" "$scratch/candidate-7c7b5cb" 7c7b5cbed509e2c840ab518ce85012d10dbdff2e 6
/bin/sh "$scratch/run.sh" "$scratch/candidate-7c7b5cb" 7c7b5cbed509e2c840ab518ce85012d10dbdff2e 600
PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 .venv/bin/python -B "$scratch/http_probe.py"
PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 TCP_EXPLICIT=1 .venv/bin/python -B "$scratch/http_probe.py"
```

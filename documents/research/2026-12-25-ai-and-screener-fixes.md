# AI and screener fixes · 25 December 2026

> Historical test record. The [25 December release](../plans/2026-12-17-autonomous-master-plan.md#5122-release-and-browser-sign-in--25-december-2026-ist) supersedes the deployment status below.

**Local candidate only.** The [review](2026-12-25-alerts-screeners-ai-review.md) and its [eight-stage plan](../plans/2026-12-25-screeners-alerts-ai-master-plan.md#approval) were checked against the code and the [earlier AI replay](2026-12-25-ai-verification.md). The plan is approved for engineering with conditions. The main decision is to fix the calculations before widening automation. Keep one sender during the trial, preserve user history and keep all trading actions outside the assistant.

## What changed for the user

| Request | Result |
|---|---|
| Hi | Real DeepSeek replied “Hi! What would you like to look at today?” without opening a panel. |
| How many NIFTY 50 stocks rose in the last hour? | 28 up and 22 down, 14:30–15:30 IST on 24 December. The 15-minute question separately returned 30 up, 18 down and two unchanged. |
| Which of those had news? | The test included news in the original 15-minute request. Only the 30 gainers were checked. A match published on 25 December cannot explain the 24 December move. The answer distinguishes the 24-hour news sample from the price period. |
| Compare Infosys over a week and three months | The card and real model used the Dec 24 close on the Dec 25 holiday. Verified −1.07% and +9.25% from captured Kite daily bars. |
| HDFCBANK hourly RSI | Wilder RSI 14 was 39.09 on 375 bars. The answer gives a reading, not a trace. |
| Screen NIFTY 50 IT stocks for EMA 8, 16 and 50, RSI, return over 30 sessions and points contributed to NIFTY 50 | The exact prompt now reaches the technical evaluator with the requested lookback in an isolated routing test. The earlier data check found 4 of 30 attribution sessions. Full historical points remain unavailable. |
| Alert me when INFY crosses 1600 | Asks above or below. Either opens an editable alert. A typed direction can complete the immediately preceding choice. |
| Tell me when RELIANCE RSI drops below 30 | Offers a daily RSI 14 draft. The editor shows RSI 30 without rupees or price shortcuts. The level counts on touch. Confirm the instrument and settings before saving. |
| Pause my INFY alert | Opens Alerts filtered for INFY. The user selects the exact alert and pauses it there. |
| Screen NIFTY 500 for EMA 9 crossing above EMA 18 | Chat explains the missing capability and directs the user to Screeners. No substitute universe or background scan. |
| Make a closing note with breadth and leaders | A real model selected both sections and the closing schedule. The notebook test created, edited, reopened and searched a disposable note. No schedule was activated. |

### Specialist accuracy

The application loads short guidance by subject. Five additional real DeepSeek 4.1 Flash checks used synthetic evidence through Pi and the application’s answer validator. All five respected the critical constraint in that run.

- News rejected a headline published the following day as the cause of the earlier move.
- Screener distinguished two EMAs being ordered from having crossed. It also refused an RSI trend from one reading.
- Research requested reported earnings and the estimate when given only a board meeting notice.
- Options declined to quote a live strangle from an archived same-strike straddle.
- Market gave the correct hour count of 22 advances among 46 covered stocks, excluding the 32 day advances.

These are sampled responses. The deterministic checks enforce scope, data access and numerical boundaries. A model can still word a reply poorly. Topic matching is mainly English. General model calls receive public evidence only. Private strategy, portfolio, journal and automation panels keep their existing local permissions.

## Review disposition

| Original finding | Local result and release caveat |
|---|---|
| 1 and 4 · Crossovers | Compare both operands at both times. Fixed levels retain touch semantics. A moving level first establishes a baseline. Existing moving-level state without a prior second operand cannot fire on that first observation. |
| 2 and 5 · Bar rules | Percentage change uses the previous completed candle. Tick baselines retain existing semantics. Daily scans evaluate prior high and low, streaks and previous indicator values. NSE scans stop at calendar or candle gaps. Unknown inputs on a completed bar break live cross and percentage comparisons. A wholly absent live feed remains a separate continuity concern. |
| 3 · Constant rules | The compiler rejects a constant percentage base or comparisons between constants. Review the saved invalid rule with its owner. No replacement was guessed. |
| 6 and 7 · Schedule | A clock time can anchor a repeating interval. The scheduler uses verified session hours and skips holidays and prior-day catch-up. Frequency of checking is distinct from candle resolution. The current scanner still uses daily candles. |
| 8 and 9 · Lifecycle | Screener pause persists on the revision. Scheduled runs recheck before claim and publication. Expired and triggered alerts have distinct states. A deliberate manual run can still publish. Pause cannot withdraw a delivery already queued. |
| 10 · Notifications | Entry-only rules exclude exits. Exit delays track consecutive absences. Group by run, attachment and channel, retaining bounded member evidence. No external message was sent during testing. |
| 11 · Old work | Expired manual leases are marked failed on a scheduler pass. Archive and replacement stop old subscriptions. No old production rows were changed. |

## Release limits

- Keep the deployed login callback. No production restart, writes, orders or delivery changes were made. No migration was added.
- The next trading morning rechecks the last three verified sessions for the configured refresh universe. Earlier candles alone cannot confirm a missing target close. Saved fallback bars are labelled unverified. The discrepancy on 62 of 100 INFY and 2 of 43 TCS dates still requires a separate source audit and approved repair. A three-session refresh cannot reconstruct older adjustments.
- Confirm historical index membership and weights before reporting 30-session attribution. Never backdate current weights.
- Review the old constant rule, stale subscriptions and manual run before release. Verify real worker privileges, concurrent pause, already queued deliveries and actual delivery counts. The full alert and screener redesign, named chat management, IV and OI recording changes, one-engine migration, phone acceptance and five-session trial are outstanding. Stage 1 remains open.
- The public market replay used the previously captured Kite and Newsy data and a live model. It did not query a live market, sign into a production browser or send an alert. Three earlier provider-enabled unit assertions depended on wording or routing. Their isolated versions passed. The new live probes use evidence checks and do not establish deterministic model prose.

## Checks

1,200 backend and integration checks passed, 291 frontend tests passed and one further live-provider notebook test passed. The 270-test group initially skipped the owner-lock check. That check passed in the 32-test PostgreSQL group and is counted once. Local wrappers and logs are in `_local/fix2512/`. Test databases were disposable on loopback port 15433. The standalone build used a copied tree, two CPUs and a local substitute for remote font loading. One async run stalled inside the sandbox and was stopped after the equivalent isolated run passed.

```bash
# From the repository root. The local test wrapper disables dotenv and uses the test port.
R=_local/fix2512
bash "$R/test" tests/market/test_returns.py tests/broker_api/test_daily_candle_finalization.py # 18
bash "$R/test" tests/assistant/test_local_tools.py tests/assistant/test_price_history.py tests/assistant/test_analysis.py tests/assistant/test_intraday.py tests/assistant/test_orchestrator.py tests/assistant/test_runtime.py # 496
timeout 90 bash "$R/test" tests/alerts tests/screeners tests/workflows/test_session_routing.py tests/workflows/test_catalog_token_map.py tests/workflows/test_failure_isolation.py # 270
bash "$R/test" tests/api/test_alerts_operator.py tests/api/test_alerts_operator_ops.py tests/api/test_alerts_operator_platform.py tests/api/test_worker_workflows.py tests/api/test_worker_screeners.py # 177
bash "$R/test" tests/notifications/test_delivery_worker.py tests/notifications/test_outbox.py # 52
bash "$R/pgplus" # 32 + 155, including the owner lock
bash "$R/webtest" # 291 plus ESLint and tsc --noEmit
D="$PWD/$R" bash "$HOME/.cache/kite-opus-chat2512/buildui" # Next.js build
bash "$R/live" > "$R/live2.log" 2>&1 # service replay plus 1 live notebook test
python3 "$R/verify.py" # independent calculations and request scopes
bash "$R/topics" > "$R/topics.log" 2>&1 # five synthetic specialist probes
python3 "$R/ruff.py" # no new diagnostics relative to HEAD
git diff --check -- backend frontend-next/features frontend-next/lib tests ':!tests/sdk'
```

The PostgreSQL and web wrappers use the following commands after setup.

```bash
.venv/bin/python -m alembic -c backend/alembic.ini upgrade head
.venv/bin/python -m pytest -q --tb=short tests/integration/test_screener_postgres.py tests/integration/test_alerts_postgres_hardening.py tests/integration/test_screener_candle_warming_postgres.py tests/workflows/test_failure_isolation.py::test_postgres_owner_guard_blocks_takeover_after_redis_expiry
.venv/bin/python -m pytest -q --tb=short tests/assistant/test_{pi_analysis,specialists,notebook_changes,notebook_format}.py tests/integration/test_assistant_{candles,workflows,threads,strategy_context,notebook}_postgres.py
ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest -s -q --tb=short _local/verify-2512/test_notes_live.py
cd frontend-next
npx --no-install vitest run lib/server/assistant app/internal/assistant features/assistant/components/{local-answer,conversation}.test.tsx features/alerts/lib/{alert-state,status,screener-authoring,authoring,plain-language}.test.ts features/alerts/components/{alerts-list-page,unified-alert-editor}.test.tsx
npx --no-install eslint $(git diff --name-only --relative -- features lib | grep -E 'tsx?$')
npx --no-install tsc --noEmit
```

## Changed files

| File | Purpose |
|---|---|
| `backend/alerts/predicates.py` | Compare both sides of a cross and use adjacent completed candles. |
| `backend/api/routers/alerts_operator.py` | Present effective lifecycle and use shared pause and archive logic. |
| `backend/api/routers/worker_workflows.py` | Route worker state changes through the same repository. |
| `backend/assistant/agents.py` | Explain missing index scan support and count news matches. |
| `backend/assistant/analysis_parser.py` | Recognise session lookbacks and distinguish filters and news periods. |
| `backend/assistant/local_tools.py` | Parse bounded alert drafts and searches without writes. |
| `backend/assistant/price_history.py` | Date returns by observation and report uncertain saved closes. |
| `backend/assistant/service.py` | Route alert requests and distinguish price and news windows. |
| `backend/broker_api/market/candle_ingestion.py` | Report the last fetched daily session on forced refresh. |
| `backend/broker_api/market/daily_candle_finalization.py` | Recheck three sessions and verify the target date. |
| `backend/market/returns.py` | Keep cached prices and session dates together. |
| `backend/notifications/message.py` | Render bounded screener summaries. |
| `backend/notifications/worker.py` | Resolve grouped and legacy messages. |
| `backend/screeners/runner.py` | Evaluate completed scan history and derive due slots. |
| `backend/screeners/scheduler.py` | Check active revision and expire abandoned manual runs. |
| `backend/workflows/compiler.py` | Reject meaningless constant conditions. |
| `backend/workflows/repository.py` | Persist pause and stop superseded subscriptions. |
| `backend/workflows/runtime.py` | Read verified NSE session dates once per scan. |
| `backend/workflows/screener_repository.py` | Group deliveries, enforce direction and check revision before publish. |
| `backend/workflows/worker_entry.py` | Connect the scheduler to exchange session hours. |
| `frontend-next/features/alerts/components/alerts-list-page.tsx` | Search from chat and show effective filters. |
| `frontend-next/features/alerts/components/alerts-new-page.tsx` | Open validated draft links for review. |
| `frontend-next/features/alerts/components/screener-editor.tsx` | Separate interval and fixed-time choices. |
| `frontend-next/features/alerts/components/unified-alert-editor.tsx` | Hide price shortcuts for indicator values. |
| `frontend-next/features/alerts/components/unified-alert-editor.test.tsx` | Check RSI units and shortcuts. |
| `frontend-next/features/alerts/lib/alert-state.ts` | Model terminal alert states. |
| `frontend-next/features/alerts/lib/alert-state.test.ts` | Test terminal labels. |
| `frontend-next/features/alerts/lib/authoring.ts` | Validate and apply only supported draft fields. |
| `frontend-next/features/alerts/lib/authoring.test.ts` | Round-trip links and reject invalid drafts. |
| `frontend-next/features/alerts/lib/plain-language.ts` | Show indicator labels and percentage units in summaries. |
| `frontend-next/features/alerts/lib/screener-authoring.ts` | Restore interval schedules with the correct default. |
| `frontend-next/features/alerts/lib/status.ts` | Respect server lifecycle on list rows. |
| `frontend-next/features/alerts/lib/status.test.ts` | Check lifecycle classifications. |
| `frontend-next/features/alerts/types.ts` | Share lifecycle with detail and summary views. |
| `frontend-next/features/assistant/components/local-answer.tsx` | Render review choices and a safe search link. |
| `frontend-next/features/assistant/components/local-answer.test.tsx` | Check links and invalid payload handling. |
| `frontend-next/features/assistant/lib/api.ts` | Type local alert responses. |
| `frontend-next/lib/server/assistant/conversation.ts` | Pass relevant context and accurate tool limits. |
| `frontend-next/lib/server/assistant/conversation.test.ts` | Exercise specialist guidance and evidence rules. |
| `frontend-next/lib/server/assistant/pi.test.ts` | Check strategy, evidence and notebook instructions. |
| `frontend-next/lib/server/assistant/skills.ts` | Refine orchestrator and specialist skills. |
| `tests/alerts/test_price_rules.py` | Reproduce moving thresholds, gaps and percent changes. |
| `tests/api/test_alerts_operator.py` | Cover lifecycle and ownership. |
| `tests/assistant/test_analysis.py` | Verify compound lookbacks, narrow scope and news wording. |
| `tests/assistant/test_local_tools.py` | Check alert review, clarification and refusal paths. |
| `tests/assistant/test_orchestrator.py` | Exercise unavailable scans and dated return fixtures. |
| `tests/assistant/test_price_history.py` | Check market hours, holidays and source uncertainty. |
| `tests/broker_api/test_daily_candle_finalization.py` | Verify morning refresh and missing closes. |
| `tests/integration/test_screener_postgres.py` | Check slots, publications and verified dates on PostgreSQL. |
| `tests/market/test_returns.py` | Verify returned bar dates. |
| `tests/notifications/test_delivery_worker.py` | Check groups, direction and withdrawn revisions. |
| `tests/screeners/test_runner.py` | Reproduce historical rule calculations and gaps. |
| `tests/screeners/test_scheduler.py` | Check pauses, timing and expired runs. |
| `tests/screeners/test_screener_schema.py` | Check invalid constant conditions. |
| `documents/plans/2026-12-25-screeners-alerts-ai-master-plan.md` | Record the conditional engineering approval. |
| `documents/kite-algo-platform-reference.md` | Explain the changed behavior and limits. |
| `documents/plans/2026-12-17-autonomous-master-plan.md` | Record progress in §5.117. |
| `AGENT_MEMORY.md` | Leave the local candidate and remaining checks for the next session. |
| `documents/research/2026-12-25-ai-and-screener-fixes.md` | Record verification, limitations and file-level changes. |

## Follow-up verification · 25 December

**Correction to the saved scan review.** [NSE CMTR/76941](https://nsearchives.nseindia.com/content/circulars/CMTR76941.pdf) confirms the 8 November session. Regenerating the calendar changed only that Sunday in the exported range. With the corrected calendar, the EMA 9/18 rule returned **8** upward crosses across 50 stocks over the 18 sessions of 1–24 December. All 900 evaluations agreed with an independent calculation seeded with the initial simple average. The 9 reported earlier used the holiday calendar. These results describe the exported candles only.

| Stock | Prior date in December | Corrected date in December |
|---|---|---|
| GRASIM, TITAN | 8 | 9 |
| HINDALCO | 15 | 16 |
| SBILIFE | 15 and 17 | Neither |
| BAJFINANCE | Missing | 23 |

No production calendar refresh, scan archive, deployment or delivery took place. Verify the new calendar version before restarting the EMA rule. Use a fresh baseline to avoid sending old matches.

**Chat handoff.** “Alert me when INFY EMA 9 crosses above EMA 18” keeps both periods. “Alert me when INFY price crosses SMA 50 on 15-minute candles” asks for a direction. “Tell me when RELIANCE falls 2% on daily candles” uses the preceding completed close. The user must review and save. A percentage request without a candle interval needs clarification. The local parser and editor were tested independently of model availability.

**Options evidence.** Reuse the existing five-minute NIFTY archive for its limited range. It samples up to 11 nearby strikes, 22 legs. The option reader distinguishes usable strike IV from fallback values and discards invalid OI while keeping zero. An isolated synthetic PostgreSQL replay recorded 75 slots, 1,650 legs and 75 valid snapshots. This does not establish historical completeness, continuous live collection or support for full-chain metrics.

### Additional checks

Run from the repository root unless a directory is given. Scripts under `_local` are local verification artifacts. Test counts overlap across runs.

```sh
timeout 90 bash _local/fix2512/test tests/assistant/test_local_tools.py tests/assistant/test_orchestrator.py tests/assistant/test_analysis.py tests/broker_api/test_nse_calendar_source.py tests/broker_api/test_exchange_calendar.py tests/broker_api/test_daily_candle_finalization.py # 417 passed, two SQLAlchemy warnings
bash _local/fix2512/optionchecks # 79 passed, temporary PostgreSQL
PYTHONPATH=. PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/postgres REDIS_URL=redis://127.0.0.1:1/0 .venv/bin/python _local/fix2512/muhurat.py # matched 900/900
cd frontend-next
npx --no-install vitest run features/assistant/components/local-answer.test.tsx features/alerts/lib/authoring.test.ts lib/server/assistant/conversation.test.ts # 89 passed
npx --no-install eslint features/assistant/lib/api.ts features/assistant/components/local-answer{,.test}.tsx # clean
npx --no-install tsc --noEmit # clean
```

### Follow-up files

| File | Change |
|---|---|
| `backend/assistant/local_tools.py` | Preserve crossing operands and candle intervals when preparing a draft. |
| `frontend-next/features/assistant/lib/api.ts` | Share the alert editor's draft type. |
| `frontend-next/features/assistant/components/local-answer.tsx` | Show the requested average in direction choices. |
| `frontend-next/features/assistant/components/local-answer.test.tsx` | Check links with both moving averages and percentage moves. |
| `tests/assistant/test_local_tools.py` | Check direction, intervals, explicit periods and unsupported rules. |
| `backend/broker_api/market/nse_calendar_source.py` | Include the verified Muhurat session and circular reference. |
| `tests/broker_api/test_nse_calendar_source.py` | Verify the special Sunday, neighboring closures and import evidence. |
| `backend/assistant/agents.py` | Explain missing evidence for IV rank, PCR and max pain. |
| `backend/assistant/observations.py` | Validate OI at capture. |
| `backend/assistant/derivatives.py` | Count usable strike IV and OI separately. |
| `frontend-next/lib/server/assistant/skills.ts` | Explain options data limits to the assistant. |
| `tests/assistant/test_observations.py` | Check stored OI and baseline handling. |
| `tests/assistant/test_derivatives.py` | Verify evidence coverage and missing inputs. |
| `frontend-next/lib/server/assistant/conversation.test.ts` | Cover the option specialist's constraints. |
| `documents/kite-algo-platform-reference.md` | Document draft capabilities, option coverage and the historical calendar. |
| `documents/plans/2026-12-17-autonomous-master-plan.md` | Record §5.118. |
| `AGENT_MEMORY.md` | Hand off the corrected count and release status. |
| `documents/research/2026-12-25-ai-and-screener-fixes.md` | Preserve the offline comparison, commands and evidence. |

# Market intelligence and trading journal implementation plan

20 December 2026 · Delivery under [autonomous master §4.15](2026-12-17-autonomous-master-plan.md#415-market-intelligence-and-journal--20-december-2026). Track delivery in master §5.30–32. I1–I7 are [deployed with off-hours checks](../operations/2026-12-20-assistant-rollout.md). [Scope and qualification limits](#i4i7-local-delivery-and-recovery) apply. The live market-session pilot remains open.

> **For implementers** Use the repo’s `executing-plans` skill one phase at a time. Start with the acceptance example, add a failing test, implement the smallest change, then record the result and remaining gaps. Confirm commit and deployment authority separately.

**Goal** Open Kite-algo, understand what changed, follow a question automatically, then learn from decisions using only the evidence available at the time.

**Architecture** One assistant calls tested Python functions. A question, a scheduled report and a journal comparison share the same calculation and evidence. The model interprets intent and explains results. The backend owns numbers, permissions, schedules and notifications.

**Stack** Existing FastAPI, PostgreSQL, Next.js, Pi AI SDK, direct Newsy API and optional Hindsight. Keep the existing self-hosted deployment. No new always-on service, agent framework or separate data warehouse.

## What a day should feel like

| When | What Krishna gets |
|---|---|
| Before open | One NIFTY 50 brief. Which stocks meet my checklist? Who contributed the points? Did participation improve? What changed overnight and what events are due? Open any number to see members, inputs, source and timestamp. |
| In the session | “Tell me if NIFTY stays green while fewer than 15 stocks advance for two consecutive five-minute checks.” Preview it, confirm once, hear only when it matters. Open the notification to the original evidence. |
| Considering a straddle | Compare today's range, breadth, premium, OI and event calendar with comparable sessions. Inspect the exact expiry and legs. Record the thesis and what would invalidate it. |
| After close | See what changed after entry, what the strategy did, what it cost and whether the planned exit was followed. Add a private note or correct the assistant. |
| At the weekend | “How did my neutral straddles do when a few heavyweights held up the index?” Inspect comparable trades, exceptions and missing evidence. Save a lesson or turn it into a new watch. |

**Scope discipline.** First ship the morning brief with a reliable schedule. Then build the full page and deepen the analysis. All times, thresholds, storage windows and filters below are proposed defaults. No watch, external delivery, account sharing or trading permission follows from this plan.

## Starting point and ownership

[The existing implementation](2026-12-20-in-app-assistant.md#6-local-implementation-and-release-evidence) is local and disabled by default. Reuse chart Ask, the three fixed question types and watches, Alerts, direct Newsy reads and explicit preferences. Preserve their contracts while adding the new path. Production coverage, resource use and runtime memory still need verification.

- **Codex** owns integration, data, calculations, APIs, access control and acceptance. **Claude Sonnet via Pi** owns the frontend. Reuse the existing **DeepSeek Flash** development sessions for data mapping, synthetic fixtures and bounded checks.
- **Runtime** uses DeepSeek 4.1 Flash through Pi for intent and wording, Jev 1.14 for optional classification of public headlines. No background model loop. No private ledger, positions, notes or raw broker payloads sent to model providers. Keep sensitive journal questions and answers local through typed filters and templates. Preview and obtain consent before any wider sharing.
- Every saved result has an owner or public market scope, calculation version, observation time, source time, coverage and evidence references. Store UTC and display IST. Compare like periods and definitions. A revision must leave the original decision view intact.

## I1 · Start preserving the evidence

**Outcome** Ask for a past session and see exactly which inputs exist. Start collecting the inputs most likely to disappear before attempting a large backfill.

- [ ] Inventory the actual licensed sources and oldest usable dates. Record availability, publication lag and gaps per series. Verify a normal session, special session, holiday, split and index reconstitution. A missing source disables only the affected calculation.
- [x] Extend `backend/broker_api/instruments/index_ingestion.py:408–495` to retain dated membership and weight observations before current rows are replaced. Identify effective date and when the values became known. Preserve reported fundamentals, publication time, first observation and revisions. The [current loader](../../backend/workflows/fundamentals_context.py) alone cannot answer historical questions.
- [x] Capture a small options sample during authorized sessions, initially nearest NIFTY expiry, ATM ±5 listed strikes and explicitly tracked legs every five minutes. Store contract identity, spot, timestamp, quotes, OI and available volatility inputs. Record gaps and day baseline. Link existing journal events to the latest eligible snapshot at entry, adjustment, intervention and exit. Asynchronous collection must never delay order handling. Record “unknown” when the link is missing.
- [x] Use `backend/schema.sql:403–420` and `backend/broker_api/market/candle_{ingestion,storage}.py` for local-first candles. Start with daily bars for NIFTY members and index benchmarks, enough for the checklist, its warm-up and 60 sessions of comparisons. Keep five-minute NIFTY 50 and BANK NIFTY spot bars locally. Derive hours from session open, preserving the shorter final bar. Obtain finer data on demand if needed.
- [x] Repair only missing ranges through the existing rate-limited historical path. Resume by verified range, deduplicate and back off on outages. Use the bounded operator command for repair.
- [ ] Start recent, measure storage and extend the two indices toward 20 years where available. Defer broad constituent intraday history until a workflow needs it. No synthetic weekends, missing candles or expired option chains.

**Sizing** At 250 ordinary sessions a year and 75 five-minute bars per session, two indices over 20 years are about 750,000 stored rows. Derived hourly views avoid another 70,000. Measure a month of options, table indexes and backup growth separately before widening coverage.

**Pass** Repeat an interrupted import with identical results. A later earnings correction, changed constituent or later quote cannot appear in an earlier view. Missing observations remain visible. A failed capture has no effect on execution.

## I2 · Make the NIFTY 50 brief useful on demand

**Outcome** Ask from the chart and receive a short answer, with a full 50-stock drill-down. Build one deterministic report in `backend/assistant/nifty_report.py` and expose it through `backend/assistant/router.py`. Reuse the indicator definitions in `sdk/python/kite_algo_worker/indicators/` and fundamental fields in `sdk/python/kite_algo_worker/fundamentals.py:58–63`.

- [x] Use the last completed session for the morning price checklist. Label newer earnings, overnight stock news and today's scheduled Indian events separately by cutoff. Show Newsy links, publication times and coverage. An empty feed cannot establish that nothing happened.
- [x] For each member show weight, sector, latest published quarterly net profit above zero, YoY profit growth separately, close above EMA20, EMA20 above EMA50 and rising versus five sessions ago, Wilder RSI14, relative return versus NIFTY and percentage above 40/60-session lows. Use supplied corporate-action adjustments when available. Start with RSI ≥50. Show each test and the near misses. Define technical strength from the three EMA checks and RSI. Show profitability, strength and their intersection separately.
- [x] Show equal-count and index-weighted participation, sector concentration, the biggest positive and negative contributors and membership changes since yesterday and five sessions ago. Report known counts, qualifying index weight and covered weight. With missing values use unknown, never silently count a failure or normalize to 100%.
- [x] For 30, 40 and 50 trading sessions sum each stock’s daily estimated point contributions. Use prior index close × effective start-of-day weight fraction × aligned stock price return. Use the correct constituent set each day. Reconcile to the price index move and display the residual and coverage. Keep today's intraday estimate separate. The current-weight approach in `backend/market/movers.py:129–134` cannot support historical attribution. With missing dated weights show unavailable or explicitly partial windows.
- [x] Save a structured close snapshot and short daily summary for at least 60 sessions, independent of chat history. Preserve longer-lived source data and evidence linked to journal entries. Distinguish observed reports from later calculations. The intraday alert reads quotes alone. An explicit new brief recomputes the close checklist with earnings known at request time.

- [ ] Qualify adjustment coverage. Unadjusted smaller corporate actions may still distort the results.

**Pass** A synthetic index at 25,000 with one 8% member up 2% attributes +40 points to it. Test a green index with a declining majority, one missing profit, a weight change and a split. Every headline drills down to the inputs. The report remains available with both models offline.

## I3 · Turn a question into a reusable workflow

**Outcome** “Give me that report before each trading day, then notify me only if participation breaks down.” Show the proposed report and watch separately so the user can change either.

- [x] Extend the Pi contract and use separate `recipes.py` and `workflows.py` beside the existing fixed watches. Use a small validated record with universe, named metrics, filters, comparison, cadence, freshness and coverage limits, output and notification rule. Reuse validation and calculations from `backend/workflows/` where suitable. Keep observations outside trading signals and the order outbox. No visual programming editor, free-form code or model-generated SQL.
- [x] Show the exact interpretation, a sample run, near misses, historical match count when available and next run in IST. Ask one clarifying question only when the ambiguity changes the answer. Confirm the exact version before activation. Allow run now, edit, pause, resume, clone and archive. Reject stale confirmations.
- [x] Support on demand, trading-day morning, every N minutes in session, close and weekly. Use the exchange calendar. Reuse leases and uniquely identify each run by owner, workflow, version and logical time. On recovery catch up the latest still-useful report once, label missed checks and reset consecutive observations across gaps. Suppress repeated alerts until the condition clears. Keep notices in-app, linked to immutable results.
- [x] Prove reuse with a second recipe without a code change. “Every Friday after close, rank profitable NIFTY bank members with rising EMA20 by distance from their 60-session low.” Preview the holiday rule. If a requested metric is absent, name it and prepare a small developer task with a fixture. Only reviewed skills enter the catalog.

**Pass** The same inputs yield identical values in chat and scheduled runs. Two workers, a retry, a paused version and a stale observation produce no duplicate or incorrect notice. Neither model is needed to execute confirmed workflows.

## I4 · Give the assistant a home

**Outcome** Open **AI** at `/assistant` and see what's changed since the last visit. Keep chart Ask one tap away.

- [x] Claude adds `frontend-next/app/(app)/assistant/page.tsx` and reuses `frontend-next/features/assistant/`, `components/left-rail.tsx` and phone More. Default to **Today** with the latest brief, changes, due events, triggered watches and data warnings. Expand a finding to its chart, stocks, source or journal.
- [x] Add **Chat** for named, resumable threads and **Workflows** for previews, next run, last result, gaps and pause. Keep Alerts and Workflows on the same records. Carry chart context and thread when expanding into the page. Link to the existing Journal and add **Memory** controls when I7 lands.
- [x] Show loading, stale, partial, empty, offline and disabled states. Use the same controls on phone and desktop. Keep trading actions and alerts accessible when Ask is open.

**Pass** From a phone chart open a report, inspect one stock, save a schedule, reopen the same thread, pause it in Alerts and confirm the page agrees. A second user cannot read the thread, linked evidence or schedule.

## I5 · Add specialist depth where it helps a decision

**Outcome** One general assistant handles follow-ups and combines specialist results. Each specialist is a skill with a bounded input, output and test. Add it when its first question works. Users never need to choose a model or agent.

| Skill | First useful question | Evidence |
|---|---|---|
| Market intelligence · I2 | Who is holding up the index? | Participation and contribution by member |
| Workflow · I3 | Can you repeat this and tell me only when it changes? | Verified rule, example, next run |
| Company research | Which strong names also improved earnings? | Dated results, revisions, price checklist |
| News and events | What changed for those names since yesterday? | Deduplicated Newsy sources, company mapping, scheduled events |
| Derivatives | How different is this straddle from similar sessions? | Exact contracts, price path, OI, volatility and comparable observations |
| Portfolio and strategy | Which of my holdings or setups are affected? | Owner-only holdings, exposure and run references, computed locally |
| Journal · I6 | What happened when I took this setup before? | Original evidence, costs, decisions and outcomes |

- [x] Extend `backend/assistant/newsy.py` and existing events evidence. Keep headlines and documents as untrusted data. Verify symbol matches and distinguish scheduled, reported and unconfirmed events. No invented explanations for price moves.
- [x] Use the existing option snapshot and chain data through the local archive. Show exact expiry, strike, combined premium, spread, IV, skew, theta where supported, realized movement, strike OI and change with a named baseline. Distinguish first observed from previous close. Keep the selected pair fixed when ATM rolls.
- [x] Compare with prior sessions matched by time of day and time to expiry. Show sample size, range, adverse excursion and premium change when available. Show the stop and invalidation levels supplied for the comparison, plus upcoming events. Never infer option P&L from spot alone or present a flat-market forecast as fact.
- [x] Join relevant news and events to the owner’s holdings and open setups locally. Make the same metrics available to workflows. A missing optional source degrades its own section only.

**Pass** An ATM roll cannot create a false premium move. Stale OI, missing Greeks, thin history and conflicting headlines are visible. No automatic entry, exit, stop change or strategy edit is possible.

## I6 · Make the journal answer questions

**Outcome** Open a trade and see what was known, what happened and what can be learned. Extend [Journal v3](api/journal-v3.md), `backend/journaling/strategy_journal.py`, `strategy_analytics.py` and `backend/api/routers/{journal,analytics}.py`. Keep one ledger.

- [x] Build a timeline from strategy version, parameters, decision evidence, planned exits, fills, fees, adjustments, interventions and I1 snapshots. Include a skipped setup only with a recorded reason. Separate user notes, generated summaries and original facts. Later corrections remain auditable.
- [x] Add **Ask Journal** from a trade, strategy or date range. Link to the current five-minute index chart and show eligible prior closes inline. Default to separate live and paper results. Show net results, drawdown, execution versus plan, slippage where a reference exists, sample size, unresolved exclusions and counterexamples. Avoid causal claims and intrabar conclusions unsupported by the data.
- [x] Produce a daily review and weekly comparison from the same records. Offer “Save lesson” and “Watch this next time.” Learning requires confirmation. Never change a strategy or overwrite the owner's thesis.

**Pass** “What did I know at 10:15?” excludes the 10:20 headline and later accounting corrections. A hand-checked straddle cohort reconciles to the ledger after charges, with individual trade links. Missing historical context stays unknown. A profitable trade can still show a missed rule.

## I7 · Let memory improve with evidence

**Outcome** The assistant remembers how Krishna works, can explain why, and accepts correction. PostgreSQL remains authoritative for facts, settings, workflow versions and approvals.

- [x] Extend `backend/assistant/preferences.py:50–124`. Reuse the existing owner-hashed assistant bank for **Trader** preferences and principles. Add a separate owner-scoped **Journal** bank only for approved redacted lessons. Introduce **Research** only when reference documents need passage retrieval. Keep development bank `kite-algo` and personal bank `krishna` outside the product. No bank per agent or stock.
- [x] Gate remote sync on a separate operator attestation. Retain only approved content with source IDs, scope, date and version. Recall relevant context, consolidate repeated observations and use weekly reflection to suggest changes to living summaries. Cite contrary examples. Require approval before a suggestion becomes a preference. Memory cannot modify an active workflow.
- [x] Let users inspect, edit, reject and forget from **Memory**. Immediately exclude revoked items and invalidate derived summaries. Show pending remote cleanup and retry safely. Keep financial records intact. If Hindsight fails, reports, journal queries and watches continue.

**Pass** A corrected preference wins over older recall. A forgotten lesson stays absent after reflection and restart. Cross-owner retrieval is denied. A suggested rule never becomes active on its own.

## Verification and release

Use the smallest relevant test set per phase. Extend existing suites before adding focused tests for new calculations. Run PostgreSQL checks only on the disposable server at port 15433.

| Area | Starting checks from repo root |
|---|---|
| I1–I2 | `.venv/bin/python -m pytest -q tests/market/test_movers.py tests/workflows/test_fundamentals_context.py tests/assistant/test_evidence.py` plus new snapshot and report fixtures |
| I3 and I7 | `.venv/bin/python -m pytest -q tests/assistant/test_runtime.py` and `ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest -q tests/integration/test_assistant_postgres.py` |
| I4 | In `frontend-next`, run `npx vitest run features/assistant/components/assistant-panel.test.tsx app/internal/assistant/infer/route.test.ts` plus page tests, changed-file lint and type checks for changed signatures. Smoke-test phone and desktop. |
| I5 | `.venv/bin/python -m pytest -q tests/assistant/test_newsy.py tests/assistant/test_evidence.py` plus contract rollover and local exposure fixtures |
| I6 | `.venv/bin/python -m pytest -q tests/api/test_strategy_journal_v3.py tests/journaling/test_strategy_journal_v3.py` plus point-in-time cohort fixtures |

**First pilot after I3.** Use synthetic sessions first. With operator approval, observe one morning, an intraday gap and a close on read-only feeds. Check freshness, duplicate notices, broker request volume, storage growth, memory, CPU and impact on the existing trading path against its baseline. Prove that disabling the assistant stops its jobs and keeps evidence intact. Resolve the [existing release gaps](2026-12-20-in-app-assistant.md#6-local-implementation-and-release-evidence) relevant to each enabled capability. Record proof and update the platform reference as behaviour ships.

**Stop expanding when the workflow works.** Defer tick archives, full options-chain history, a strategy backtester, custom runtime code generation, autonomous model teams and additional infrastructure. No real-money proof is required for this read-only product scope. Existing trading qualification gates remain separate.

## Local implementation and verification

Initial local pass · I1–I3. No deployment, active user rule, real-money proof or production import. The [original assistant setup](2026-12-20-in-app-assistant.md#6-local-implementation-and-release-evidence) still applies. With Ask enabled, successful index and fundamental ingestion can append observations. Watches additionally enable the scheduler, daily roster and close collection, and option sampling. The feature remains off by default.

### Use from Market and Alerts

1. Open **Ask → NIFTY brief**. Check the close date, earnings observations, unknown count and covered weight. Expand a member, filter near misses or open an attribution window. Live estimates, when available, use fresh prices and opening weight estimates in a separate section.
2. Select **Schedule** or **Workflow**. Preview “NIFTY 50 report every morning”. Read the sample and next run. Only **Confirm and save** activates the displayed version. Previews expire after ten minutes or if the next slot changes.
3. Try “Every Friday after close rank profitable NIFTY bank members with rising EMA20 by distance from their 60-session low”. This means the intersection of NIFTY 50 and NIFTY Bank. The filter uses prior five-session EMA movement. The ranking can also use 40 sessions, omit filters or add an RSI threshold. Historical counts use complete eligible snapshots among the latest 60 saved closes. Morning screens have no claimed historical replay.
4. Try “Tell me if NIFTY stays green while fewer than 15 stocks advance for two consecutive five-minute checks.” Green means above previous close. Require all 51 fresh quotes. A gap breaks the streak. A verified clear re-arms it. This is a separate rule from the daily brief.
5. Open **Alerts → Assistant follows and workflows** to see results, edit, clone, run once, pause, resume or archive. Confirmed rules can run with both models offline. The composer accepts bounded phrases. Chat can use Pi to interpret variations. Unsupported filters require developer review. No agent can install code or access order tools through these routes.

The defaults are 15 minutes before verified open, 15 minutes after close, Friday after close with holidays skipped, or 1–120 minutes for the intraday condition. Only the latest valid slot can catch up. Daily runs wait for missing closing bars until 22:00 IST before allowing a partial result. Daily evidence is separate from the 40-turn conversation. Active schedules prune interval results after 30 days and other results after 180 days during subsequent runs. Shared close snapshots remain independent.

### Data limits and pilot

- The first valid brief needs a roster observed by the relevant session open. Daily refreshes and local observations preserve the actual confirmation time. There is no retroactive inference of earlier index membership. Point estimates use observed free-float factors and prior closes. Unknown weights and missing windows remain visible. No official historical weights were downloaded.
- Consolidated earnings require a confirmation within 48 hours. The source does not establish actual publication time. Show the observed time. Price discontinuities above 35% break continuity when unexplained. This cannot detect every corporate action. Newsy checks one bounded sample of up to 30 recent articles and shows up to eight matching headlines. Coverage remains unqualified.
- During verified NSE cash hours, a five-minute sample uses the nearest available NIFTY chain around ATM and available tracked legs. First observed OI is its own baseline. No new market subscription starts. The journal view links only prior usable samples less than five minutes old, leaving gaps when the chain is idle.
- The operator coverage command is `.venv/bin/python -m backend.assistant.candles {day,5minute} START END [--symbol SYMBOL]` using inclusive ISO dates. Use one interval per invocation. The daily cap is 550 calendar days and the five-minute cap is 90. Only explicitly authorized repair adds `--repair --max-ranges 10`. A rerun reads remaining gaps. Coverage needs verified calendar dates. No scheduled historical backfill was added.
- The read-only pilot still needs an approved environment, actual data coverage and disk checks, an open session, an interruption, a close and measured trading-path impact. See the later delivery notes for I4–I7.

### Local checks

All checks below used synthetic fixtures. PostgreSQL was a temporary PostgreSQL 16 server bound to loopback port 15433. No external market or AI provider was contacted by the test suite.

```sh
PYTHON_DOTENV_DISABLED=1 ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest -q tests/assistant tests/market/test_movers.py tests/workflows/test_fundamentals_context.py tests/broker_api/test_index_ingestion.py tests/fundamentals/test_fundamentals_ingestion.py tests/integration/test_assistant*_postgres.py tests/integration/test_observations_postgres.py -x --tb=short
.venv/bin/ruff check backend/assistant backend/alembic/versions/20261220_*.py tests/assistant tests/integration/test_assistant*_postgres.py tests/integration/test_observations_postgres.py
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/alembic -c backend/alembic.ini upgrade head
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/alembic -c backend/alembic.ini downgrade 20261220_assistant
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/alembic -c backend/alembic.ini upgrade head
cd frontend-next
npx vitest run features/assistant/components/assistant-panel.test.tsx features/assistant/components/assistant-workflows.test.tsx app/internal/assistant/infer/route.test.ts
npx eslint features/assistant/components/{assistant-panel,assistant-panel.test,assistant-provider,assistant-watches,assistant-workflows.test,evidence,report,workflows}.tsx features/assistant/lib/api.ts lib/server/assistant/pi.ts
npx tsc --noEmit
```

93 Python checks and 16 frontend checks passed. Two existing Python deprecation warnings appeared. Ruff, ESLint and type checks passed. The fresh migration, empty rollback and re-upgrade passed. A synthetic transaction also exercised the migrated schema with a 20-day-old constituent refresh. Isolated Chromium component checks at 360 and 1600 px opened a member, previewed a schedule and confirmed it against mock responses. The PostgreSQL test separately exercises the real API through delivery and owner isolation with mocked calendar hours and external feeds.

### Changed files for I1–I3

| Path | Change |
|---|---|
| `backend/alembic/versions/20261220_market_history.py` | Membership and earnings observations |
| `backend/alembic/versions/20261220_research_rules.py` | Workflow previews, schedules and results |
| `backend/alembic/versions/20261220_observations.py` | Option samples and journal context view |
| `backend/alembic/versions/20261220_daily_briefs.py` | Immutable daily close reports |
| `backend/app/bootstrap.py` | Start and stop background work with the existing watch flags |
| `backend/broker_api/instruments/index_ingestion.py` | Capture dated index inputs during refresh |
| `fundamentals/ingestion.py` | Record fresh and reconfirmed consolidated results |
| `backend/assistant/candles.py` | Coverage inspection, gap repair and derived hours |
| `backend/assistant/market_history.py` | Capture and load point-in-time inputs |
| `backend/assistant/observations.py` | Sample cached chains and pinned quotes |
| `backend/assistant/nifty_report.py` | Calculate checklist, breadth and attribution |
| `backend/assistant/briefs.py` | Combine close, live and external context and save close reports |
| `backend/assistant/newsy.py` | Match members against one direct API sample |
| `backend/assistant/pi.py` | Validate new intent types |
| `backend/assistant/router.py` | Expose the brief and authenticated workflow routes |
| `backend/assistant/service.py` | Handle direct and interpreted questions |
| `backend/assistant/recipes.py` | Validate, preview and evaluate supported research |
| `backend/assistant/workflows.py` | Persist and schedule confirmed versions |
| `backend/assistant/workflow_routes.py` | Handle preview, confirmation, actions and evidence retrieval |
| `frontend-next/lib/server/assistant/pi.ts` | Extend the DeepSeek intent prompt |
| `frontend-next/features/assistant/lib/api.ts` | Typed report, preview and lifecycle requests |
| `frontend-next/features/assistant/components/assistant-panel.tsx` | Add brief and workflow actions |
| `frontend-next/features/assistant/components/assistant-provider.tsx` | Send NIFTY scope without changing chart selection |
| `frontend-next/features/assistant/components/assistant-watches.tsx` | Show workflows alongside follows in Alerts |
| `frontend-next/features/assistant/components/evidence.tsx` | Share evidence rendering |
| `frontend-next/features/assistant/components/report.tsx` | Show coverage, filters and member details |
| `frontend-next/features/assistant/components/workflows.tsx` | Preview and manage scheduled research |
| `frontend-next/features/assistant/components/assistant-panel.test.tsx` | Cover concurrent refresh timers |
| `frontend-next/features/assistant/components/assistant-workflows.test.tsx` | Check report, workflow and version handling |
| `tests/assistant/test_candles.py` | Verify hours and gaps |
| `tests/assistant/test_newsy.py` | Check the shared sample |
| `tests/assistant/test_nifty_report.py` | Check weights, missing data and adjustments |
| `tests/assistant/test_observations.py` | Check chain selection and expiry |
| `tests/assistant/test_recipes.py` | Check intent, screening and fresh quotes |
| `tests/assistant/test_workflow_schedule.py` | Check session windows |
| `tests/integration/test_assistant_candles_postgres.py` | Verify resumable repair |
| `tests/integration/test_assistant_history_postgres.py` | Verify historical cutoffs and isolated capture failure |
| `tests/integration/test_assistant_workflows_postgres.py` | Verify lifecycle, recovery, permissions and end-to-end delivery |
| `tests/integration/test_observations_postgres.py` | Verify journal time links |
| `documents/kite-algo-platform-reference.md` | Record behavior and scope |
| `documents/plans/2026-12-17-autonomous-master-plan.md` | Update §5.30 |
| `documents/plans/2026-12-20-market-intelligence.md` | Track tasks, usage, checks and outstanding proof |
| `AGENT_MEMORY.md` | Record handoff |

## I4–I7 local delivery and recovery

20 December 2026 · Implemented and tested locally. The boxes above describe implementation. Live-source accuracy, resource use on the target host, operator configuration and permission to deploy are separate release checks.

- **I4** Open AI from the rail or More. Today reads saved evidence and compares it with the previous visit. Chart Ask expands to Chat. Named threads retain 40 turns each. Workflows and Alerts share the same records. Use Tools for private questions. General chat sends entered text to the configured model for interpretation. A keyword check redirects common private questions, and cannot recognize every possible sensitive sentence.
- **I5** Tools supports company results, a local exposure match and fixed NIFTY straddles. Newsy supplies a broad 24-hour sample of up to 30 stories, with up to eight displayed matches. India events cover today and the next two days. Holdings require a prior Portfolio read for the authorized account within 24 hours in the same process. Comparisons use five-minute samples matched by clock, strike offset and calendar days to expiry over 120 days. Private pinned legs are excluded. User levels are local to one comparison. The archive can lack a selected contract. A workflow ends at expiry.
- **I6** Ask Journal accepts a day, rolling week, range up to 93 days, strategy group, setup or trade, and optional cutoff. As-of answers omit revised accounting, notes and news. Historical news has no verified observation archive. Eligible prior bars appear inline. Links open the current five-minute chart or current journal. Retrospective comparisons support straddles and prior-close divergence. Other prose receives a structured review. A plan timing check compares final fill time with a recorded time exit. It cannot prove the cause of a late fill.
- **I7** Enable local memory separately. Approve lessons before saving. The maintenance loop retries remote cleanup and groups the last seven days of approved lessons by scope and topic on Sundays IST. Reflections cite their inputs and flag possible counterexamples with a keyword check. Suggestions need approval. Correcting or removing a source invalidates dependent summaries. Historical cutoff answers and scheduled runs do not receive memory annotations. Remote sync requires a configured endpoint plus operator review of provider and retention policy through `KITE_ASSISTANT_MEMORY_REVIEWED=1`. Lesson text remains local. The existing stock preference can send its symbol. No new external bank was provisioned. Research retrieval remains deferred until there are reference documents.

Try “INFY company report every morning”, “Portfolio events every morning”, “Paper journal review every Friday after close” or a fixed pair using “NIFTY straddle YYYY-MM-DD STRIKE after close”. Preview and confirm each schedule. Run now is a bounded one-time sample and leaves the schedule unchanged. No workflow, remote memory or order permission was activated during development.

### What recovers automatically

| IST | Behavior | Remaining review |
|---|---|---|
| 05:45 | Check the NSE CM holiday source. Update a valid current year independently of an unpublished future year. Preserve existing special sessions and other years. Retry up to twice an hour apart before 09:00. | The sanity check requires ten weekday holidays and entries spanning all four quarters. Removing an existing weekday holiday requires review. An initial plausible feed can still be incomplete. |
| 08:40 | After the instrument job, confirm Nifty 50, Nifty Bank and Nifty 500 membership independently. Retry failed lists or quote batches at five-minute intervals before 09:00. A pre-open restart catches up. | Changed constituents invalidate the basket basis. Check Settings → Index lists. The process must be running. A missed check after the pre-open window waits until the next day. |
| During use | Recompute daily point estimates with all prior-close prices and matching factors. Unknown or mixed weights suppress attribution. Live breadth can still use a complete unweighted roster. The calendar retries an unavailable read after five seconds. | Factors change with corporate actions, caps and share counts. Actual session coverage, provider credentials and timing remain unverified. |

A failed list download preserves stored rows and marks current coverage incomplete. The 72-hour age cap also catches missed refreshes. A failed quote batch hides the current derived values while preserving factors for recovery. Complete same-date legacy baskets can continue as labeled estimates. Historical reports include departed names during their observed membership. The implementation accepts 50, 14 and 500 ordinary tradable members after filtering dummy rows. A genuine index size change needs review. See the [Bank index factsheet](https://www.niftyindices.com/Factsheet/ind_nifty_bank.pdf).

The older importer in `99afbb9^` read `nifty50_data.csv`. The later code in `99afbb9` included static baselines. The original vendor and dates of each starting value could not be established. Static reset now returns 409. For replacements, paste a full previous-close basket in Settings. The permitted rounding difference is 0.5 percentage points. The backend checks symbols, totals and quotes before replacing factors. [NSE Indices offers constituent weights by subscription](https://www.niftyindices.com/offerings/data-subscription). No subscription was purchased or configured.

The imported NSE cash session is shared by several venues. It cannot express every derivative expiry cutoff or special opening. For example, NSE publishes [special cash session hours](https://archives.nseindia.com/content/circulars/CMTR76941.pdf) separately from [derivatives hours](https://archives.nseindia.com/content/circulars/FAOP76940.pdf). Special hours need a verified record. Some hosted daily and weekly schedules also have weekday filters. No live order or execution policy was changed.

### Local verification

The focused run passed 218 Python checks with three deprecation warnings, and 49 frontend checks. ESLint and TypeScript passed. A disposable PostgreSQL migration round trip passed with empty new tables. The safety guards refuse a downgrade that would discard new records. A synthetic Chromium harness rendered Today, Chat, Workflows, Tools and Memory at 360 and 1600 pixels. It exercised member expansion, a paper journal query and a company check with mocked responses. The full deployed stack and real feeds remain untested.

```sh
PYTHON_DOTENV_DISABLED=1 ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest -q tests/assistant tests/integration/test_assistant*_postgres.py tests/integration/test_observations_postgres.py tests/platform/test_owner_views.py tests/journaling/test_strategy_journal_v3.py tests/api/test_strategy_journal_v3.py tests/market/test_movers.py tests/market/test_live_history.py tests/app/test_index_refresh.py tests/integration/test_index_ingestion_postgres.py tests/broker_api/test_index_ingestion.py tests/broker_api/test_nse_calendar_source.py tests/broker_api/test_exchange_calendar.py tests/strategies/test_market_session.py tests/api/test_algo_worker_api.py::test_worker_index_status_route_locks_v1_contract tests/api/test_algo_worker_api.py::test_worker_index_constituents_route_locks_v1_contract -x --tb=short
.venv/bin/ruff check backend/assistant backend/market/{movers,index_membership,market_hours}.py backend/broker_api/{market/nse_calendar_source,instruments/index_ingestion}.py backend/api/routers/{ingestion,marketwatch}.py backend/app/schedulers.py tests/assistant tests/integration/test_assistant*_postgres.py tests/integration/test_{index_ingestion,observations}_postgres.py tests/app/test_index_refresh.py backend/alembic/versions/20261220_{threads,learning}.py
# Only on the empty disposable server
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/alembic -c backend/alembic.ini upgrade head
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/alembic -c backend/alembic.ini downgrade 20261220_daily_briefs
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/alembic -c backend/alembic.ini upgrade head
cd frontend-next
npx vitest run features/assistant features/journal/components/day-view.test.tsx tests/journal-day-page.test.tsx app/internal/assistant/infer/route.test.ts components/settings/index-baselines-panel.test.tsx features/market/lib/movers.test.ts
npx eslint features/assistant components/left-rail.tsx features/journal/components/day-view.tsx 'app/(app)/journal/page.tsx' 'app/(app)/assistant/page.tsx' tests/journal-day-page.test.tsx components/settings/index-baselines-panel.tsx lib/settings/api.ts components/settings/index-baselines-panel.test.tsx features/market/components/movers-panel.tsx features/market/types.ts
npx tsc --noEmit
# Temporary synthetic browser harness, outside the repository
cd /tmp/kite-i47-ui.CtKIhXY4
node build.mjs
node smoke.mjs
```

### Changed files for I4–I7 and scheduled recovery

| Path | Change |
|---|---|
| `AGENT_MEMORY.md` | Local handoff and session identifiers |
| `backend/alembic/versions/20261220_learning.py` | Local memory, consent and cleanup records |
| `backend/alembic/versions/20261220_threads.py` | Names, history index and last visit |
| `backend/api/routers/ingestion.py` | Reject duplicates and retire the static reset |
| `backend/api/routers/marketwatch.py` | Hide incomplete weights |
| `backend/app/bootstrap.py` | Manage the memory loop and daily list task |
| `backend/app/schedulers.py` | Morning checks, catch-up, retries and review status |
| `backend/assistant/briefs.py` | Version reports and label estimated weights |
| `backend/assistant/derivatives.py` | Fixed-option comparisons |
| `backend/assistant/evidence.py` | Use the shared index size in cards |
| `backend/assistant/journal_review.py` | Journal v3 timelines, cutoffs and comparisons |
| `backend/assistant/market_history.py` | Retain dated rosters, identities and factor provenance |
| `backend/assistant/memory_learning.py` | Approved context, weekly topics, sync and cleanup |
| `backend/assistant/memory_routes.py` | Explicit save, reflect, review and removal actions |
| `backend/assistant/newsy.py` | Local symbol matching and deduplication |
| `backend/assistant/nifty_report.py` | Handle joins, departures and missing weights |
| `backend/assistant/observations.py` | Separate public chain rows from private pins |
| `backend/assistant/pi.py` | Limit prior context to public subjects |
| `backend/assistant/preferences.py` | Consent, separate banks and remote gating |
| `backend/assistant/recipes.py` | Validate and execute specialist requests |
| `backend/assistant/research.py` | Typed research and journal routes with optional local context |
| `backend/assistant/router.py` | Mount signed-in routes |
| `backend/assistant/service.py` | Local and public question routing |
| `backend/assistant/specialists.py` | Company and exposure checks with events |
| `backend/assistant/store.py` | Fence late replies and limit each thread to 40 turns |
| `backend/assistant/threads.py` | Saved evidence, changes, visits and thread actions |
| `backend/assistant/watches.py` | Match the verified breadth denominator |
| `backend/assistant/workflow_routes.py` | Bound run-once samples |
| `backend/assistant/workflows.py` | Stop fixed-pair schedules at expiry |
| `backend/broker_api/instruments/index_ingestion.py` | Validate complete baskets and publish atomically |
| `backend/broker_api/market/nse_calendar_source.py` | Verify scheduled imports against active coverage |
| `backend/market/index_membership.py` | Shared index sizes and eligibility rules |
| `backend/market/market_hours.py` | Parse session times in IST and retry missing reads |
| `backend/market/movers.py` | Derive daily points from prior closes and complete factors |
| `backend/platform/owner_views.py` | Read only cached holdings for the verified account |
| `compose.assistant.yml` | Default remote review gate to off |
| `documents/kite-algo-platform-reference.md` | Current behavior and boundaries |
| `documents/plans/2026-12-17-autonomous-master-plan.md` | Progress in §5.31 |
| `documents/plans/2026-12-20-market-intelligence.md` | Local implementation and test evidence |
| `frontend-next/app/(app)/assistant/page.tsx` | Signed-in AI route |
| `frontend-next/app/(app)/journal/page.tsx` | Guard cross-mode links and open the selected drawer |
| `frontend-next/components/left-rail.tsx` | AI navigation on desktop and phone |
| `frontend-next/components/settings/index-baselines-panel.test.tsx` | Reject invalid pastes and confirm a valid basket |
| `frontend-next/components/settings/index-baselines-panel.tsx` | Complete basket paste, validation and status |
| `frontend-next/features/assistant/components/assistant-home.test.tsx` | Interactive assistant behavior |
| `frontend-next/features/assistant/components/assistant-home.tsx` | Page and tab states |
| `frontend-next/features/assistant/components/assistant-links.test.tsx` | Navigation and mode guards |
| `frontend-next/features/assistant/components/assistant-panel.test.tsx` | Validate Bank thresholds |
| `frontend-next/features/assistant/components/assistant-panel.tsx` | Chart expansion |
| `frontend-next/features/assistant/components/assistant-provider.tsx` | Resume and forget thread state |
| `frontend-next/features/assistant/components/chat.tsx` | Shared conversation and local tool guidance |
| `frontend-next/features/assistant/components/follow.tsx` | Bank threshold bounds |
| `frontend-next/features/assistant/components/journal-ask.tsx` | Local journal form and lesson confirmation |
| `frontend-next/features/assistant/components/memory.tsx` | Review suggestions and cleanup |
| `frontend-next/features/assistant/components/research.tsx` | Company, portfolio and fixed-pair tools |
| `frontend-next/features/assistant/components/threads.tsx` | Thread picker and management |
| `frontend-next/features/assistant/components/today.tsx` | Saved changes and evidence |
| `frontend-next/features/assistant/lib/api.ts` | Typed page requests |
| `frontend-next/features/journal/components/day-view.tsx` | Ask about the day, strategy or trade |
| `frontend-next/features/market/components/movers-panel.tsx` | Explain coverage and weight dates |
| `frontend-next/features/market/types.ts` | Expose weight basis |
| `frontend-next/lib/settings/api.ts` | Baseline provenance in status |
| `tests/app/test_index_refresh.py` | Startup recovery and selective retry |
| `tests/assistant/test_derivatives.py` | Pair stability and data gaps |
| `tests/assistant/test_evidence.py` | Bank member count |
| `tests/assistant/test_journal_review.py` | Accounting and evidence cutoffs |
| `tests/assistant/test_nifty_report.py` | Membership-aware attribution |
| `tests/assistant/test_recipes.py` | Live evidence labels |
| `tests/assistant/test_research.py` | Local routing, expiry and request validation |
| `tests/assistant/test_specialists.py` | Reported and unconfirmed news |
| `tests/broker_api/test_index_ingestion.py` | Identity, counts and baseline API |
| `tests/broker_api/test_nse_calendar_source.py` | Release checks and retry timing |
| `tests/integration/test_assistant_history_postgres.py` | Roster freshness and identity conflicts |
| `tests/integration/test_assistant_journal_postgres.py` | Prior-only evidence and eligible bars |
| `tests/integration/test_assistant_memory_postgres.py` | Approval, forget and cleanup retries |
| `tests/integration/test_assistant_postgres.py` | Migrations, API privacy and context isolation |
| `tests/integration/test_assistant_specialists_postgres.py` | Revisions and account boundaries |
| `tests/integration/test_assistant_threads_postgres.py` | Visit and history isolation |
| `tests/integration/test_assistant_workflows_postgres.py` | Versioned reports and delivery |
| `tests/integration/test_index_ingestion_postgres.py` | Refresh, membership churn, quote repair and reports |
| `tests/integration/test_observations_postgres.py` | Private pin exclusion |
| `tests/market/test_live_history.py` | Verified holidays, special sessions and retry |
| `tests/market/test_movers.py` | Opening weights and incomplete quotes |
| `tests/platform/test_owner_views.py` | Portfolio cache isolation |

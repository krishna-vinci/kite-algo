# Market assistant rollout · 20 December 2026

Krishna approved commit and deployment, a private backup, seven assistant migrations, research scheduling, local memory and insert-only repair of missing historical bars. The live order permissions and broker session were preserved. No user workflow, preference or watch was created. External Hindsight sharing remains off. No Git push.

## Services and recovery

- The in-app release `65fe6e6` applied the seven migrations from `20261218_setup_loss` to `20261220_learning`. The pre-migration inventory is `rollback-20261220-180717-ai-65fe6e6`. The earlier GPG signing attempt failed. Releases were committed unsigned, matching the preceding local releases.
- API `477cec6` fixes a journal failure found in the deployed logs. The previous staged exit writer could save a text confirmation such as `broker_and_ledger_flat`. The journal had treated this as a dictionary. The new reader checks structured reasons, falls back to the matching order stage and otherwise reports unknown. The candidate and running image replayed 23 live and 10 paper trades under read-only transactions. The journal worker cursor advanced, with no recurrence in the verification window. No execution or ledger repair was required. Inventory `rollback-20261220-181339-ai-477cec6` includes the post-import backup.
- Both dumps passed restore-index checks. The gateways were recreated on their existing image because they share the API network namespace. The existing strategy runner stopped first and resumed unchanged. No force flags, new grant, broker order, manual broker login or strategy start. Release checks found one writer, unchanged grants and zero unsettled work.
- Builds used Git archives. The scoped Compose invocations preserved configuration from the running services in memory, with the [assistant overlay](../../compose.assistant.yml) settings and a read-only Newsy mount. No credentials were written to the repository. Container restarts retain this configuration. A later Compose recreation must supply the overlay settings to both services, including the same private service secret. The base stack alone disables the assistant. For application rollback preserve the database and restore the paired images and matching settings. Do not downgrade populated assistant tables.

## Data and market-open checks

| Check | Result |
|---|---|
| History | 486 verified NSE sessions across 1 January 2025 through 18 December 2026. Added 68 NIFTY 50 and 486 NIFTY Bank daily bars plus 36,387 five-minute bars per index. The 50 current members needed no daily inserts. The input calendar has no earlier verified year. |
| Independent coverage | Matched 72,774 of 72,774 intraday timestamps and 25,272 of 25,272 daily timestamps across the expected grids. No nonpositive lows or high/low bounds violations in this check. The checks establish time coverage, not corporate-action adjustments or historical index membership. |
| Constituents | All 50, 14 and 500 official tradable members mapped to the local catalog on the dry run. NIFTY 50 and Bank memberships matched stored identifiers. The stored NIFTY 500 list had 501 entries. The scheduled refresh will recheck before replacing it. |
| Weights | BSE lacked a factor in the stored NIFTY 50 baseline. A misleading 100% total had been spread across 49 members. Weighted metrics stay unavailable until a complete verified previous-close basket is supplied in Settings → Index lists. NIFTY Bank has 14 legacy factors. Treat derived weights as estimates. |
| Calendar | The [NSE holiday source](https://www.nseindia.com/resources/exchange-communication-holidays) returned 2026 dates and no 2027 CM holidays on this run. The last verified date is 31 December 2026. Friday 25 December is closed. The weekly dry run stopped at the calendar boundary. Check the next official release, especially for special sessions. |
| Timers | Fundamentals at 02:00, calendar at 05:45 and index lists at 08:40 IST. Dry-run times for Monday 21 December were 09:00 for a morning report, 09:20 for the first five-minute check and 15:45 for a close report. These were calculations only. No personal notification rule is active. |
| First usable brief | The Friday report was correctly withheld because there was no verified opening roster snapshot. Check the first fresh roster, dated earnings and finalized close on Monday. The earliest new close brief is after 15:45 IST if the inputs arrive. Historical contribution comparisons accumulate from dated observations. |
| Live inputs | The existing NIFTY options session could not prime at after-hours startup. Verify the underlying, exact expiry and strikes, fresh prices, OI, IV and Greeks after the open. Check live breadth, a gap and a close, alert timing, resource cost and trading-path latency before relying on the reports. |
| AI | Signed-in research and both journal modes returned 200. DeepSeek selected breadth for a synthetic question. Jev classified a synthetic results headline. Direct Newsy returned 30 eligible articles in one sample. An Infosys query returned zero. Stock-specific coverage and event completeness remain open. Free text in general chat can reach the provider. Use Ask Journal for private questions. |

## Tests and files

The [in-app inventory](../plans/2026-12-20-in-app-assistant.md#changed-files), [I1–I3 inventory](../plans/2026-12-20-market-intelligence.md#changed-files-for-i1i3) and [I4–I7 inventory](../plans/2026-12-20-market-intelligence.md#changed-files-for-i4i7-and-scheduled-recovery) cover the implementation. The journal fix changed `backend/journaling/strategy_replay.py`, its regression in `tests/journaling/test_strategy_journal_v3.py` and the platform reference. See master §5.32 for release status.

Only disposable PostgreSQL on port 15433 was used for integration tests. An uninitialized test database lacked strategies and a separate empty legacy fixture lacked signal_events. Both passed after migrating the scratch database. The journal regression first reproduced the AttributeError. A sandboxed TestClient run stalled and was stopped. The bounded rerun passed. The groups below overlap and should not be added together.

- [Release tests and exact commands](../plans/2026-12-20-market-intelligence.md#local-verification) after scratch migration passed 218 Python and 49 frontend checks.
- The journal rerun passed 153 tests with 10 skips. The separate PostgreSQL invocations passed 14 and 9 tests.
- Each API release passed two rounds of seven pages, five platform GETs, eight private assistant GETs and three access controls. The private adapter refused an unauthenticated POST. The isolated frontend also passed login, session redirect, inference protection and model registry checks.

```sh
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/journaling/test_strategy_journal_v3.py -q -k distinguishes --tb=short
timeout 85 env PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest -q tests/journaling/ tests/api/test_strategy_journal_v3.py tests/assistant/test_journal_review.py -x --tb=short -o faulthandler_timeout=25
export PYTHON_DOTENV_DISABLED=1
ATTRIBUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest -q tests/journaling/test_strategy_journal_postgres.py -x --tb=short
export DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
.venv/bin/alembic -c backend/alembic.ini upgrade head
TEST_DATABASE_URL=$DATABASE_URL .venv/bin/python -m pytest -q tests/journaling/test_v2_db_integration.py -x --tb=short
```

## Final frontend and pre-open check

The first production dependency audit identified nine findings compared to seven on the prior lockfile. The two additional packages were Undici and [Zod](https://github.com/advisories/GHSA-mrhx-c7xc-m3w5). The prior Next.js version also had a critical finding. Frontend `846004e` changes only `frontend-next/package.json` and `frontend-next/package-lock.json`. Next.js 16.5.3, Undici 7.30.5 and Zod 4.6.7 were verified inside the running service. The production audit returned zero findings. The full development install still reported 16 findings, including two critical. Review development tooling separately. The build warns about the deprecated middleware convention.

Isolated archive checks passed 56 tests across 11 files plus TypeScript and the production build. The isolated image passed both access guards and model registry checks. Two signed-in passes checked 11 pages, seven existing APIs, 38 JS assets and six UI markers, plus the AI routes and access checks described above. The service and grant comparison found no backend or permission changes. Rollback inventory `rollback-20261220-182305-ui-846004e`.

```sh
# Run in the isolated frontend archive
npm ci --no-fund --ignore-scripts
npm audit --omit=dev --json
npx vitest run features/assistant features/journal/components/day-view.test.tsx tests/journal-day-page.test.tsx app/internal/assistant/infer/route.test.ts components/settings/index-baselines-panel.test.tsx features/market/lib/movers.test.ts tests/app-shell-smoke.test.tsx tests/secondary-pages.test.tsx
npx tsc --noEmit
docker build --target production -t kite-algo-frontend-next:ai-deps-check .
```

**Current provider limit.** The initial DeepSeek and Jev calls succeeded. After the frontend update, the same synthetic checks returned HTTP 503 from the adapter. A direct Pi call returned HTTP 429 for the OpenCode Go weekly limit with 39,907 seconds to retry, around 05:30 IST on 21 December. The status endpoint indicates registration and credential configuration only. Local research and both paper and live journal questions returned HTTP 200 under the limit. No paid fallback or remote memory was enabled.

A one-shot host user timer `kite-ai-readonly-20261221.timer` is scheduled for 08:58 IST on 21 December. It will run `_local/ai-release-20261220/preopen.py --preopen` and record aggregate market coverage, worker status and two synthetic model checks in `_local/ai-release-20261220/preopen-result.json`. The aggregate-only dry run passed. This is a transient local check and requires the host user manager to remain running. It sends no notification and creates no watch. A provider reset time does not guarantee availability.

## 21 December follow-up

This supersedes the earlier local-only memory and missing BSE status. The owner approved a new commit and pre-market deployment after 05:40 IST checks. GPG failed to sign and the local release commit `57f3b88` is unsigned. No push. The [test record](../plans/2026-12-17-autonomous-master-plan.md#533-dated-index-factors-and-hindsight--2021-december-2026) includes the targeted commands. The final API image matched all 79 prior Python package versions. The verified rollback inventory is `rollback-20261221-055349-ai-57f3b88`. No schema changes. The gateway was reattached to the API. The same runner resumed and the frontend stayed in place. One writer, unchanged grants and no outstanding writes at deployment. Read-only journal replay passed before and after the change. Two signed-in passes verified seven pages, five platform APIs, eight AI reads and three access checks each.

Use [compose.hindsight.yml](../../compose.hindsight.yml) after the assistant overlay on recreation. It requires a trusted Hindsight service root, explicit provider review and a private token file mounted read-only in the API. Protect the credential as a service secret. Owner-specific banks separate research and journal labels within the service. Bank names do not restrict the underlying service credential. Assume the service may use external inference. The app sends approved lesson topic labels and opaque IDs, and a selected stock symbol on explicit results-preference saves. Existing local-only records remain local. On the synthetic banks, save, recall, structured reflection and document removal succeeded. The running API authenticated to both test banks. No personal lesson or watch was created.

At 08:40 IST, all 50 NIFTY 50 and 14 NIFTY Bank members received separate NSE factors dated 30 November. Derived weights summed to 99.9997% and 100% respectively. BSE had a published weight of 1.37% and a derived pre-open estimate of 1.484%. The current NIFTY 500 roster has 500 rows. At 08:58, the timed check showed four healthy services, 50 recent earnings records by distinct member, both successful model checks and remote memory enabled. Friday’s missing opening roster prevents a verified Friday close report. Monday has a valid opening snapshot and all 50 prior closes. A verified close report still requires finalized bars. No historical membership was invented.

The NSE cash calendar still ends on 31 December 2026. Verify fresh options, feed quality, protection timing, watch delivery and the end-of-day report in session. Historical projection differences and the practice and real-money gates remain open. This release adds no live trading authority.

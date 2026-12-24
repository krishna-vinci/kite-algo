# Frontend refinement implementation plan · 20 December 2026

**Goal** — A trader should know what a click affects, whether it uses real money and how recent the evidence is. On a phone, the first priority is checking exposure and intervening. On a desktop, preserve the dense workspace for building and reviewing trades.

**Status** — [Implemented and verified locally](#implementation-results--20-december-2026), then [deployed as `733103f` in §5.19](2026-12-17-autonomous-master-plan.md#519-frontend-release--20-december-2026). The release includes the [§5.16 strategy screens](2026-12-17-autonomous-master-plan.md#516-strategy-screens--19-december-2026).

**Assignment** — Claude Sonnet 5.5 owns the React and TypeScript work in `frontend-next/`. Codex verifies data contracts, reviews each diff and checks the resulting journeys. Follow the repo executing-plans skill during implementation. Use existing components, typography, spacing, TanStack Query hooks and Vitest fixtures. Keep [product rules](../PRODUCT.md) and [platform map §9](../kite-algo-platform-reference.md#9-frontend-map-frontend-nextappapp) in view.

**Boundary** — Preserve server authority, permissions, request IDs, confirmations, expiry, busy states, retries and exit access. No backend changes, new endpoints, features, AI, theme replacement, dashboard rebuild or extra confirmation steps. Keep orange for real money. Test only with synthetic fixtures and stubbed requests. No production access, broker calls, commits or deployment as part of this handoff.

## How to execute

Work in order. Deliver **1A as the first small diff**. For each change, extend the nearest test with the failure case, run the matching command below, make the smallest correction and rerun. If a check already passes, record the evidence and leave the screen alone. Report any missing server data as a separate gap. Paths below are relative to `frontend-next/` unless stated otherwise.

### 1. Decide on the correct request

- [x] **1A · Approvals inbox.** In `features/strategies/components/approvals-inbox-page.tsx` (lines 28–45 and 82–110) keep the summary first. Group strategy, money mode, request reference and expiry with it. Show a short reference that distinguishes visible rows, expanding on collisions. Make the full ID accessible without hover. Use the same identity for assistive technology. Keep the live button **Approve with real money** and label the paper action **Approve practice**.
- [x] Use `margin.checked_at` from `lib/hosted-strategies/types.ts` (615–635). Replace “you have … free” and “Kite will reject this trade” with a dated observation. Example for synthetic data — “Checked today, 10:45 am IST · Needed ₹70,036 · Free ₹50,000 · Short ₹20,036 at that check.” Keep unavailable amounts unknown, omit the shortfall if either operand is missing and handle invalid time explicitly. Retain the existing advice when Kite cannot supply margin. Do not infer legs, lots, maximum loss or current balance from the summary.
- [x] **1A proof.** Extend the three-Condor fixture in `approvals-inbox-page.test.tsx` with overlapping IDs and an older timestamp. Approve the second request and verify exactly one call with its strategy and request IDs. Assert the dated shortfall, missing operands, invalid time, unavailable advice and both money labels. At 360 px the identity and decision stay together. Stop this diff at the inbox and its test.
- [x] **1B · Strategies list.** In `features/strategies/components/strategies-list-page.tsx` (167–174, 375–380) apply the same money-specific verbs and include the strategy name in the accessible name. The current button says “Approve” and calls the decision directly. Preserve maximum loss when supplied, the existing call and rejection behavior. A success notice may confirm approval. It cannot certify a broker fill.
- [x] **1B proof.** Exercise live and practice in `strategies-list-page.test.tsx`. Verify accessible names, the correct mocked decision and no duplicate submission while busy. At 360 px keep both actions inside their own row.

The inbox supplies `item.environment`. The list uses `row.mode` for the displayed pending request. In the repo root, `backend/platform/strategy_overview.py` (407–410, 462–463, 486–505) selects it by strategy and execution environment. This evidence applies only to that list action. Never generalize it to the target of a position exit.

### 2. Explain what Safety and exits affect

- [x] In `features/platform/components/safety-page.tsx` (79–101), replace “All checks passed” with “Entry checks passed.” Replace “Nothing is running” with “No account close or kill switch is in progress.” These flags can coexist with open positions. Keep loading, failed discovery, active operations and blocked entries distinct.
- [x] In `features/platform/components/account-close-panel.tsx` (23–41, 143–210) explain the account-wide scope before review. Use “Review eligible positions and orders” and keep the warning that new real-money trades will be turned off. Keep lists of positions, cancellations, exclusions and GTT warnings. On narrow screens use “Qty” with an accessible “Quantity” header if the long label splits mid-word.
- [x] **Proof.** In `safety-page.test.tsx`, show three open positions alongside idle operations. No statement implies a flat account. Verify preview expiry at the earlier of server expiry or 120 seconds, changed preview requiring review again, duplicate-click protection and the separate kill-switch phrase `FLATTEN ALL`.
- [x] **Regression check.** In `features/strategies/components/`, inspect `hosted-strategy-detail-page.tsx`, `strategy-detail-header.tsx` and `exit-now-dialog.tsx`. Exercise both mixed-book directions. Switch the selector, open the exit confirmation and cancel. Verify the visible book, position or run, real-order warning and eventual stubbed target agree. Distinguish Exit now from Flatten. §5.16 already added scope labels. Only adjust placement if the target cannot be identified without hover.

### 3. Make phone status and portfolio age readable

- [x] In `components/top-bar.tsx` (TradingState) the current phone view hides the words beside the dot. Keep the existing Safety link. Show “Entries blocked” when confirmed and “Status unknown” on failure. Preserve loading and problem states. Keep real-money permission separate. Neither flag proves exit readiness. Check the header with a long index name and the More sheet open.
- [x] In `features/portfolio/portfolio-page.tsx` (297–312) replace the time-only cached warning with “Showing saved portfolio · Yesterday, 10:45 am IST” or an explicit date for older data. Use `lib/format.ts` and an unknown-time fallback. Preserve the distinction between cached data, no data, failed refresh and zero. Avoid attributing every stale response to a Kite outage.
- [x] **Proof.** Extend `tests/app-shell-smoke.test.tsx`. Add `features/portfolio/portfolio-page.test.tsx` with fresh, previous-day and invalid-time examples. In a ten-unit holding, six strategy-owned and four manual units must still be separately identifiable. Open Safety and locate pending approvals using touch and keyboard. Confirm the Settings switch describes a permission change without implying order submission.

### 4. Verify setup, options and partial execution

- [x] In `features/options/components/`, exercise `options-chain-page.tsx`, `legs-editor.tsx` and `chain-table.tsx` with the real responsive layout. The existing test forces wide mode. Select phone below 1024 px, tabs at 1280 px and wide at 1600 px. Replace hover-only instructions where touch actually reveals the controls. Check delayed data before selection, stale and empty states, retry, and existing launch restrictions. Never bypass them.
- [x] On desktop, trace expiry, side, size, payoff and displayed loss through a synthetic preview. On mobile, verify quote age and warning visibility. A static chart placeholder cannot establish that payoff rendering works. Do not redesign the builder from a forced-wide phone screenshot.
- [x] In `features/strategies/components/`, use `hosted-strategy-composer.tsx` and `hosted-setup-guide.tsx` to verify version, trigger, practice, partial code checks and acknowledgement. In `timeline-feed.tsx` and `execution-diagnostics-card.tsx` test a quiet run and “Delivered” with four of ten units filled. Keep the six outstanding units visible and never equate delivery with a broker fill. In `features/alerts/components/alerts-list-page.tsx` distinguish watching, quote freshness and money mode.
- [x] **Proof.** Record any reproduced confusion with a before/after pair. Keep working layouts, stage labels and §5.16 warning filters. Make only the copy or placement change supported by the interaction.

### 5. Make results interpretable and close the review

- [x] In `features/journal/components/day-view.tsx` check that “Check” on an unreconciled trade explains the uncertainty. Keep net, gross, charges and unknown amounts distinct. Align the inconsistent example win rate in `day-view.test.tsx` with its trade count. The fixture alone gives no evidence of a production accounting error.
- [x] In `features/journal/components/comparison-table.tsx` verify scope, dates, strategy name and net result at phone width. Keep scrolling local to the table. Change column placement only if the strategy and net result cannot be read together. Verify practice/live filters and missing values in `tests/analytics-pages.test.tsx`.
- [x] Return the changed files, exact checks and counts, screenshots and remaining uncertainties to Codex. Update the master log and platform map for changes actually made. Record the rollout separately.

## Targeted verification

Run only the relevant line for the current step in `frontend-next/` using Bash or Zsh. For step 3 create the portfolio test first. Run `npx eslint` on the changed files and `npx tsc --noEmit` only if types or signatures change.

```sh
# 1A
npx vitest run features/strategies/components/approvals-inbox-page.test.tsx
# 1B
npx vitest run features/strategies/components/strategies-list-page.test.tsx
# 2
npx vitest run features/platform/components/safety-page.test.tsx features/strategies/components/{hosted-strategy-detail-page,manual-intervention-panel}.test.tsx
# 3
npx vitest run tests/app-shell-smoke.test.tsx components/settings/live-trading-panel.test.tsx features/portfolio/portfolio-page.test.tsx
# 4
npx vitest run features/options/components/{options-chain-page,panels,builder}.test.tsx
npx vitest run features/strategies/components/{hosted-strategy-composer,timeline-feed,execution-diagnostics-card}.test.tsx features/alerts/components/alerts-list-page.test.tsx
# 5
npx vitest run features/journal/components/day-view.test.tsx tests/analytics-pages.test.tsx
```

**Browser exit criteria** — At 360 and 1280 px, use the same synthetic dataset across related screens. Verify keyboard focus and touch, retry after failure, cancel without mutation, single submission and correct scope in the captured mock request. No page-wide horizontal scrolling, clipped primary controls or color-only warnings. Check the options grid at 1600 px too. Use an interactive browser with stubbed requests for this gate.

## Audit record · 20 December

Codex supplied a seven-journey review brief to Claude Sonnet 5.5 using the first-party Claude subscription. Claude reviewed static previews. Codex checked the source and corrected the preview layout and portfolio fixture. The final local gallery contains 17 states at two widths. It covers navigation, indices, list, safety, approvals, settings, mixed books, portfolio, composer, setup, builder, stale chain, alerts, warnings, diagnostics, journal and comparison.

The previews used a disposable copy of the frontend with the §5.16 edits, temporary DOM capture and one synthetic portfolio test. Chromium rendered static markup with compiled styles and networking blocked. Long captures may stop at 2100 px. Separate fixtures cannot establish cross-page consistency. The checks below establish a baseline only. The later implementation and browser checks are recorded below.

```sh
npx vitest run --maxWorkers=3 features/strategies/components/{strategies-list-page,hosted-strategy-detail-page,hosted-strategy-composer,approvals-inbox-page,timeline-feed,execution-diagnostics-card}.test.tsx features/options/components/options-chain-page.test.tsx features/platform/components/safety-page.test.tsx features/journal/components/day-view.test.tsx features/alerts/components/alerts-list-page.test.tsx features/market/components/index-strip.test.tsx components/settings/live-trading-panel.test.tsx tests/{app-shell-smoke,analytics-pages}.test.tsx tests/ux-portfolio.test.tsx
npx vitest run features/options/components/options-chain-page.test.tsx -t 'shows a stale chain|builds a trade from clicks'
npx vitest run tests/ux-portfolio.test.tsx
```

The first command passed 109 tests across 15 files. The second passed two tests with five deselected in each of two runs using phone and tab mocks. The final temporary portfolio run passed one test after adding the percentage to the fixture. These reruns overlap the baseline. Temporary harness files are outside the repo.

## Implementation results · 20 December 2026

**Implemented locally.** Claude Sonnet 5.5 drafted the inbox, list, safety, portfolio, header and journal changes in an isolated frontend copy. Codex reviewed and integrated them, added the shared request reference, fixed a touch interaction and verified the results. No server, scheduling, grant, execution, account or deployment changes.

| Journey | Evidence and decision |
| --- | --- |
| Approvals | The old list button said “Approve” and two rows could look identical. Both screens now label the money mode and show expandable references. The inbox dates the margin check and reports the observed shortage. Missing required margin still directs the owner to Kite. A retry followed by selecting the second similar proposal produced one mock POST for the second strategy and request. |
| Safety | “Nothing is running” could coexist with three positions. The new message names only the two operations it checks. The preview sent no order. Cancel sent no mutation. Confirming an option exit in a separate test targeted the expected mock run. Mixed-book tests, preview expiry including a shorter server deadline, changed previews and typed kill confirmation passed. |
| Phone and portfolio | The first draft squeezed the index price. Stacking money permission and entry status kept the price readable at 360 px. The previous-day saved portfolio showed six units attributed to the strategy and four manual. The Settings permission confirmation already explained the effect. |
| Options and diagnostics | In Chromium touch emulation, a first price tap revealed Sell under the finger on pointer down and added a draft sell leg without a separate selection. The corrected interaction first reveals controls. A second tap on Buy produced one long call with the fixture’s ₹9,750 premium and payoff. No trade was submitted. The delayed quote remained visible. Existing setup checks, warnings, partial fill diagnostics and mixed-book behavior passed targeted component tests. Alerts now label the quote “Live price” alongside “Watching”. |
| Results | The 360 px comparison initially cut off Net result. It now appears next to Strategy. The journal displays “Position unverified” for unresolved evidence, including an unavailable historical position. This avoids guessing the cause. Backend evidence lives in `backend/journaling/strategy_replay.py` (349–354). |

### Files for this pass

Paths below are relative to `frontend-next/`. Earlier §5.16 changes are preserved.

- `components/top-bar.tsx` — Keep entry status legible beside the money mode on phones.
- `features/alerts/components/alerts-list-page.test.tsx` — Check that Watching and Live price are distinct.
- `features/alerts/components/alerts-list-page.tsx` — Label a fresh quote as Live price.
- `features/journal/components/day-view.test.tsx` — Correct the example win rate and assert visible uncertainty.
- `features/journal/components/day-view.tsx` — Replace Check with Position unverified.
- `features/journal/lib/comparison.ts` — Place Net result beside Strategy.
- `features/options/components/chain-table.tsx` — Wait for the completed price tap before revealing the side controls.
- `features/options/components/legs-editor.tsx` — Explain touch, hover and the two sides.
- `features/options/components/options-chain-page.test.tsx` — Assert the new instruction in the empty builder.
- `features/platform/components/account-close-panel.tsx` — Check that a touch starts with hidden controls and requires a separate Buy tap.
- `features/platform/components/safety-page.test.tsx` — Name the scope and shorten Quantity on phones.
- `features/platform/components/safety-page.tsx` — Check idle operations with positions, the accessible quantity header and a shorter server expiry.
- `features/portfolio/portfolio-page.test.tsx` — Separate entry checks from account-close and kill-switch progress.
- `features/portfolio/portfolio-page.tsx` — Cover fresh, saved and invalid timestamps and split ownership.
- `features/strategies/components/approvals-inbox-page.test.tsx` — Date portfolio snapshots in IST and distinguish saved data.
- `features/strategies/components/approvals-inbox-page.tsx` — Cover ambiguous requests, stale margin, missing values and the exact approval target.
- `features/strategies/components/strategies-list-page.test.tsx` — Group request identity with expiry, dated margin and the approval action.
- `features/strategies/components/strategies-list-page.tsx` — Check approval descriptions, both money modes and the busy state.
- `tests/analytics-pages.test.tsx` — Expose request identity and money mode at the decision point.
- `tests/app-shell-smoke.test.tsx` — Check the leading comparison columns.
- `features/options/components/panels.test.tsx` — Check the Safety link on blocked and unknown status.
- `features/strategies/components/approval-reference.tsx` — Expand colliding prefixes and provide the full ID by touch or keyboard.
- `../documents/plans/2026-12-20-frontend-ux-audit.md` — Record the results and verification boundary.
- `../documents/plans/2026-12-17-autonomous-master-plan.md` — Log §5.18.
- `../documents/kite-algo-platform-reference.md` — Update the frontend map in §9.
- `../AGENT_MEMORY.md` — Record local status for the next agent.

### Final checks

The following commands ran in a clean frontend copy with installed dependencies. All 22 changed source and test files were compared byte for byte with the working tree.

```sh
npx vitest run --maxWorkers=3 features/strategies/components/{approvals-inbox-page,strategies-list-page,hosted-strategy-detail-page,manual-intervention-panel,hosted-strategy-composer,timeline-feed,execution-diagnostics-card}.test.tsx features/platform/components/safety-page.test.tsx tests/{app-shell-smoke,analytics-pages}.test.tsx components/settings/live-trading-panel.test.tsx features/portfolio/portfolio-page.test.tsx features/options/components/{options-chain-page,panels,builder}.test.tsx features/alerts/components/alerts-list-page.test.tsx features/journal/components/day-view.test.tsx features/journal/lib/comparison.test.ts
npx tsc --noEmit
xargs npx eslint < ../files
```

- Vitest passed **160/160** across 18 files. TypeScript passed. The temporary `../files` manifest contained the 22 frontend paths above. ESLint returned zero errors and two existing unused-variable warnings in `tests/analytics-pages.test.tsx` for `render` and `SUMMARY_FIXTURE`.
- The disposable Vite and Chromium harness used `node ../web/build.mjs` from its frontend copy and `node journeys.cjs` from its browser directory. **13/13 journeys, 45 assertions** passed. Checks covered inbox retry and approval, Safety preview, exit cancellation and confirmation, portfolio and navigation, and comparison at 360 and 1280 px. The options builder ran at 360, 1280 and 1600 px. The harness rendered real React components with synthetic data, stubbed Next navigation and API calls, and blocked network traffic. The gallery contains 16 local screenshots. Fixed navigation appears partway down some full-page captures.
- Remaining limits include physical-device behavior, the full authenticated Next deployment and real broker qualification. The wider §4.9 gates are unchanged. No rollout or real-money proof was attempted.

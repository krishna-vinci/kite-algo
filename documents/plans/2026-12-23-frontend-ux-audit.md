# Reading a trading day in Kite Algo

23–24 December 2026 · Frontend review and production verification

The first five seconds should tell you which money is involved, what is open, what changed today and what needs a decision. Keep the next action near its evidence. Leave the broker and execution permissions in charge of what can actually happen.

## Walkthrough

| Question | Where to look | What the screen can establish |
| --- | --- | --- |
| How did today go? | Market, above the chart | Real money and Practice each have a before-charges strategy result, open setup count and oldest open mark. A setup count is different from a count of stocks. |
| Is this my broker result? | Bottom bar | Broker day P&L comes from the account or complete daily position marks. Missing, partial or stale fallback marks do not become zero or profit since entry. The Runs count separates real and simulated runs. |
| Which strategy needs me? | Strategies → Real money or Practice | Review pending approvals and highlighted setups first. A real-money problem stays visible when browsing Practice. A strategy with several setups can have different results in each mode. |
| Why is Total below Today? | Strategy → setup | Today is the change for the day. Total includes earlier results and open trades. For example, starting at −₹600 and gaining ₹1,000 leaves +₹400 total. The strategy page shows the opening result when available. |
| What is it holding? | Setup → Overview | See the next run when supplied, holdings, the last decision and the current exit controls. For options inspect the legs, exit evidence and exposure. A recorded position can be old. Verify the source and time before relying on it. |
| What happened earlier? | Timeline or Performance | Timeline groups events, requests, runs and trades. Performance holds the results and run history. Only the selected section mounts. |
| How do I change it? | Manage | Open Checklist, Schedule, Money or Controls and code. Existing schedule and permission links still work. Entering Manage does not change the setup. |
| Can it trade? | Top bar → Safety | Account permission, entry readiness and kill-switch progress answer different questions. A Practice setup remains simulated. Safety lists failed checks and distinguishes blockers. |
| What did completed trades earn? | Journal → day | Closed totals identify their charge basis. Open marks appear separately. Unverified runs are counted separately and incomplete amounts stay unknown. |

### Evidence and limits

The [dashboard](../../frontend-next/features/market/components/market-briefing.tsx) uses the [overview](../../backend/platform/strategy_overview.py) already refreshed by the signed-in deck. The [strategy list](../../frontend-next/features/ideas/components/ideas-list-page.tsx) also reads [setup-specific checks](../../backend/api/services/strategy_ideas.py) such as missed runs and stale approvals. An empty dashboard warning list cannot establish that every setup is clear. Use the strategy link for the full review.

The [setup header](../../frontend-next/features/strategies/components/strategy-detail-header.tsx) keeps the amounts and timestamp together. The [journal calculation](../../backend/journaling/strategy_pnl.py) owns the daily basis. The [broker bar](../../frontend-next/features/deck/lib/deck-model.ts) is a separate account view. A price-age warning is informational. The thresholds are two minutes during market hours and one day even when closed. A weekend can therefore flag a Friday mark.

On a phone, Sigma, Options, Global and Events are available below Movers. Opening a panel mounts that panel only. The [setup links](../../frontend-next/features/strategies/components/strategy-tabs.tsx) retain parent strategy and intervention context across sections. The [screener](../../frontend-next/features/alerts/components/screener-page.tsx) identifies the selected run by its creation time. The [portfolio](../../frontend-next/features/portfolio/portfolio-page.tsx) labels position P&L explicitly.

## Second pass · 23 December

1. **Year-end coverage.** The prior read-only preview failed for 1–6 January with `CALENDAR_RANGE_UNCOVERED`. The [scheduled calendar refresh](../../backend/broker_api/market/nse_calendar_source.py) can fill 2027 NSE cash dates from [Zerodha holidays](https://zerodha.com/marketintel/holiday-calendar/) checked against [NSE CMTR/78111](https://nsearchives.nseindia.in/content/circulars/CMTR78111.pdf). After deployment, confirm the refresh succeeded and recheck the two-week preview. Production still needs verification.
2. **Options.** The [chain](../../frontend-next/features/options/components/options-chain-page.tsx) distinguishes unavailable sessions, missing expiries and empty quotes. Retry keeps the draft. The phone shortcut takes selected legs to review. Launch confirmations stay in place.
3. **Journal.** Today, date navigation and week/month views use IST. Ask Journal keeps the filters used for each answer visible when the current filters change.
4. **Strategies.** A single active setup opens directly when the server identifies it. Mixed and ambiguous strategies retain the chooser. Back navigation remembers Practice or Live.
5. **Research.** Screeners show matches first and flag missing or stale data. Ask shows the prior analysis window. A change of symbol clears the previous analysis context.
6. **Market → Events.** Keep the default calendar or choose India economy, broker bulletins, exchange circulars or the incident archive. Open the original for effective dates. Dates in the incident archive are publication dates. The public economic calendar supplies no exact release time.

## Verification boundary

Four Opus 5.6 High sessions reviewed selected source and tests and were reused for the follow-up. The first browser pass used an isolated frontend with read-only requests. Mutations and trading sockets were blocked. Phone and laptop checks covered navigation, mode filters, both setup types, the bottom bar, Safety, Journal and Portfolio. Wide-screen checks included scrolling with the deck open and closed.

The second pass used disposable PostgreSQL for the rollover and setup navigation. Public feed reads succeeded. The Events panel was checked at 360 and 1366 pixels with public feed fixtures. These checks do not qualify broker execution or unattended trading.

On 24 December the deployed frontend passed read-only browser checks at 390 and 1366 pixels. Both sizes opened Assistant, Chat, Screeners and Strategies. The India impact filter, three notice searches, the NSE cash preview and the portfolio's recorded refusal were verified against production. The January preview returned all six requested dates after the scheduled refresh. See the [release log](2026-12-17-autonomous-master-plan.md#591-release-and-pre-open-verification--24-december-2026-ist).

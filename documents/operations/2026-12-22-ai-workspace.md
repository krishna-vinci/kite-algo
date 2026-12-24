# Asking a market question and keeping the result

The signed-in workspace launched on 23 December. The 24 December changes are described below. Check the master log for deployment status. The examples use synthetic prices. No trading permission is needed to ask questions. The assistant cannot place orders, change a setup, acknowledge a risk warning or approve a trade.

## Start with a question

Open **AI** and ask “In last one hour how much stocks gained in Nifty 50?” Read the time range and coverage first. The assistant uses two completed minute closes in one verified NSE session. If a stock was 105 yesterday, 99 an hour ago and 100 now, it gained over the hour while remaining down on the day. Missing observations are excluded and counted. If too few members share a recent endpoint or the session is too short, the calculation is unavailable.

1. Ask “Which of those are still down today?” in the same conversation. This uses the original group and cutoff even if prices have changed.
2. Ask “Make that 30 minutes” to run a new calculation. Expand the table for the individual stocks.
3. Choose **Save to Screeners**. A link always starts as an unsaved manual draft. Review the sample, choose when to check and how much history to keep, then confirm. **AI drafts** holds saved drafts. **Move to My screeners** keeps the same history and schedule. A scheduled draft can already run before promotion.
4. Refresh a saved card to compare the new result with its previous sample. The two on-screen samples disappear on reload. Scheduled recordings can be opened from History. Editing creates a new version, so check the definition shown with each result.

## Two ways to study a move

- Ask “NIFTY 50 movement in 15 minutes, 1 hour, 2 hours and 5 hours”. The first interval defines the group. Net return shows direction. Travel adds absolute changes along the path, so a round trip can have high travel and little net movement. Expanding the evidence shows estimated upside, downside and net index points. Where the full basket is priced, compare them with the observed index change and the residual. Estimates use dated weights repriced to the start of each window. Gaps, stale weights and corporate actions can affect them.
- Ask “Show Nifty 50 IT stocks EMA 8, 16, 50, RSI 14 and contribution over 30 days”. This uses completed daily closes and trading sessions. Try banks as a second group. The advanced editor accepts bounded formulas over columns, such as `spread = ema8 - ema50`. Changing lookback changes the comparison close. Missing values stay unknown. This is a limited set of supported analyses. It cannot run arbitrary programs, reconstruct every historical weight or combine independent saved workflows.

## Explore the same stocks · 24 December

In an empty NIFTY chat open **Try a question**. Selecting a question fills the box. Edit it or press **Send**. The examples work without model access when the assistant and the required data are available.

| To find out | First ask | Then ask in the same conversation |
| --- | --- | --- |
| Which recent gainers are still below the previous close? | How many NIFTY 50 stocks gained in the last hour? | Which of those are still down today? |
| Is a rise speeding up? | NIFTY 50 price velocity over 15 minutes, 1 hour, 2 hours, 5 hours | Which of those are rising faster? |
| Which technology stocks meet a momentum check? | NIFTY 50 IT stocks EMA 8, 16, 50 and RSI 14 | Which of those have RSI above 60? |
| Which of that smaller group added the most index points? | Start with the technology question and the RSI follow-up above. | Which of those contributed the most points? |

**Explore this result** offers questions supported by the latest original table. Type another follow-up to narrow an answer again when it still has the columns you need. Check the data time in the answer. Reopening a conversation preserves the original observation, even after the day changes. A request such as “Make that 30 minutes” directly after filtering reruns the base screen at a fresh cutoff and drops the extra follow-up filters.

**Read the movement table.** Choose **Movement** for the preceding interval, travel and efficiency, or **Index impact** for estimated points. A move from 100 to 104 and back to 100 travelled 8% with zero net return and zero efficiency. A move from 100 to 104 and then 108 also travelled 8%, with an 8% net return and 100% efficiency. Missing minutes can leave path metrics unavailable even when both endpoints exist. The first interval controls the motion and point rankings.

**Combine timeframes.** Try “NIFTY 50 gainers in the last hour with daily EMA 8, 16, 50 bullish stack and RSI above 55”. Use **Daily technicals** in the table to inspect the completed close, then **Movement** for intraday prices. Read both timestamps. The RSI and EMAs use daily closes. If the daily indicator is unavailable, a stock cannot pass that condition.

**Measure a sudden change.** Ask “Which of those have rising volatility?” on an intraday table with enough history. The app compares the first requested window to the preceding window of equal length. It takes the square root of the sum of squared one-minute log returns and shows a percentage without annualising. Both windows need every minute. A rising price and rising volatility are different checks.

**Save a reusable check.** When **Save to Screeners** appears under a filtered answer, it carries up to four supported conditions. Every new run tests the conditions again. A ranking is a snapshot and cannot be saved as a filter. **Screeners → New screener** also offers editable examples. Check the sample and schedule before choosing **Confirm and save**. Opening another chat draft while a form is open keeps the edits in that form. Save or close it to open the waiting draft. Reloading can still lose unsaved edits.

When comparing two samples, check their data times. Different dates can mean different previous closes. A stock can disappear because its data went missing or it no longer passes a filter. The comparison requires compatible definitions and uses unsigned differences if it cannot establish time order.

**Read the brief.** Use **Points window** for 30, 40 or 50 sessions. A whole-index window can include stocks that left during that period. The member list ranks current constituents. Filtered reports label their narrower scope. Unknown contributions stay unranked. Prices use the dated close, while earnings can include observations available by the later report run.

**Compare Journal periods.** Open **AI → Tools → Ask Journal**, select the mode and a completed day, week or range, and ask. Choose **Compare with previous period** for a second local read with the same mode, question and strategy. The prior period immediately precedes the first and contains the same number of calendar days. Check the weekday counts and holidays before comparing totals. A missing result cannot establish break-even. A single trade or a context-only cutoff cannot stand for a completed period.

## India events and broker notices · 24 December

- In **AI → Today**, open **India events and broker notices** to see high and medium impact India events today and tomorrow in IST and notices published over the last seven days. **Refresh** asks for the latest cached copy. Compare the source time with the date of your saved brief.
- In **Strategies → setup → Ask about this strategy**, pick a mode and decision. Open the same section to find recent bulletins that mention its recorded order symbols. The browser checks the title only. A mention cannot establish why a strategy acted. Read the original for effective dates and eligibility. No symbol is sent to Zerodha. Check the general notices for derivatives, ambiguous abbreviations, and companies named differently from their ticker.
- Ask for a **NIFTY 50 brief** or use an existing morning workflow. The sources section can include up to three additional date-only India events today and three recent bulletins. The primary calendar retains precise release times. A matching timed event that has already passed stays out of the upcoming list. The app does not infer an announcement time from midnight or the publication date.
- The public card can show cached information during an outage. If one source fails, read the warning before treating an empty result as meaningful. Broker incident history and selected exchange circulars are available separately under **Market → Events**.

In **Market → Events**, choose **NSE cash sessions** to read seven scheduled dates, including weekends and verified special sessions. A failed week offers a single-date check. Import time identifies the stored calendar version. Read time shows when the app retrieved it. Neither establishes current exchange status. Try “Is tomorrow a trading day?” or “When is the next NSE session?” in Ask. The lookup stops at a gap in verified dates.

Try “Show Zerodha bulletins”, “Show exchange circulars for F&O” or “Zerodha disclosures”. Search matches loaded titles only. Use **High only** in the India events view to narrow its impact levels. Check the source link for details and effective dates. The disclosure feed covers past broker incidents.

Reading public context does not create schedules, change event alerts, approve trades or alter strategy decisions.

## Asking without recording

On-demand history was deployed on 23 December 2026. For a NIFTY 50 movement question, a manual preview or a card refresh, the assistant checks verified membership and the NSE session before looking for missing prices. It can read completed one-minute bars directly from Kite for the index and relevant stocks. A cold request for the full index can take around 17 seconds. The existing history limiter is shared. If the latest common close is delayed, check the time shown in the answer. Missing bars can leave the travel column blank even when both endpoints are available.

The fallback keeps prices in process memory for reuse for up to 90 seconds. It does not insert candles, set up a screener or change retention. Chat history still contains the answer. Enabling a visible card’s automatic refresh can request more bars each minute. Background schedules and interval previews continue to rely on stored bars. A successful interactive answer does not establish coverage for a scheduled screener.

## Control collection and delivery

The visible card can refresh once a minute. Scheduled intraday checks poll every 5–60 minutes. Neither is a tick stream. A saved interval check with 7, 30 or 90 days of recording also requests shared minute capture for NIFTY 50 and its constituents. This needs both assistant and watches enabled, verified membership and market data. Allow time for a full window to accumulate. Capture is shared across rules. Up to 19,125 bars can be produced in a 375-minute session, about 4.78 million bars in 250 such sessions. Result expiration does not remove shared market history. Budget for database indexes and backups separately. A restart can leave a partial opening minute and the final minute may await a later tick.

Leaving recording off keeps the latest check status without a scheduled result archive. A conversation can still contain the original answer. Pausing a rule stops new scheduled checks for that rule. Expired snapshots are swept daily while the scheduler is running. Collection and retention require an operator pilot before broad use.

Optional Updates require the delivery feature and a separate owner confirmation. Review the ntfy destination, what can appear on a lock screen, IST delivery times, quiet hours and expiry. An article can link to several setups in one in-app update. Missing links mean exposure could not be confirmed. External messages omit holdings and setup links. Safety notices use their existing delivery path.

## Study one strategy

Open **Strategies → your setup → Ask about this strategy**. Type a question or select a suggestion. Enter sends and Shift+Enter starts a new line. Check the mode, version, run and decision above the conversation. **Change mode, run or decision** selects another record. Its date field applies to daily exceptions. To investigate an earlier trade, pick its run and decision explicitly.

Try a short conversation.

1. “Why did we buy despite weak breadth?” Check the recorded reason separately from the market context. Missing decision inputs stay unknown.
2. “What if we had waited 30 minutes?” This compares recorded NIFTY levels where available. It cannot reconstruct alternative option fills or P&L.
3. “Which holdings are losing momentum?” This reads the current setup book and compares completed closes over one, five and twenty sessions. The setup book can span multiple runs. “How did this strategy perform over the last 30 days?” reviews closed trades in the selected mode, across versions.
4. “Remember to check breadth before entry.” Review the note and confirm to keep it for this version and mode. It cannot change entry rules. Only topic labels from approved notes are eligible for Hindsight. The original text stays local.
5. “Notify me if a run fails.” Confirm to monitor the version named in the preview. Checks run about every five minutes and notices stay in the app. You can also watch refusals, daily exceptions or unusual run times and refusal counts. Historical comparisons require at least eight prior runs. They do not monitor investment returns. “Stop monitoring” requires confirmation and stops these checks for this setup and mode.

Chat keeps the last 40 messages and their answers per selection. A new run, decision, mode, version or exception day opens a separate history. Clearing assistant history also removes strategy conversations. AI can interpret a masked question and supply labelled general context. The app reads the evidence locally. When the model is unavailable, local question matching covers common requests. The chat cannot trade, approve orders, run strategy code or change a trading schedule.

Expand **Records and settings** for the original structured checks. Decision evidence, daily exceptions and missing data are local. Saved priorities affect display for that version only. **Since entry** uses the recorded option contracts and available samples. A quote is not a fill. Practice versus live comparison checks compatibility before interpreting results. Journal and the run drawer distinguish estimated, recorded and unknown charges. A missing charge schedule cannot establish final broker costs.

Open **What didn’t trade, and why?** to separate holds, refusals and unfinished work. Pick a recorded hold or refusal to check NIFTY 50 at the first minute close at or after that decision and 15 and 60 minutes later. The comparison needs exact local bars in one verified session. It gives market context only. It cannot establish an order price or missed profit.

In **Since entry**, read contract changes before comparing premiums. The quantity changes come from fills. For stable legs the app estimates time decay and the effect of IV changes over short intervals with complete quotes. It uses average endpoint Greeks, actual elapsed time and signed quantity. Earlier samples can lack vega. The displayed coverage excludes gaps. **Recent change** uses a separate approximation with the latest theta held constant. Neither view changes the trade ledger.

Use **Download for research** on a portfolio decision and take the file to the separate research computer. The allowed numeric fields and version fingerprint are defined in [the exporter](../../frontend-next/features/strategies/components/research-export.tsx). Use the SDK research environment with the original bars and backtest output.

```sh
python examples/research/compare_portfolio.py decision.json --bars bars.parquet --result result.json
```

A missing stage is unknown. A comparison is only as complete as the report. A generic target with no unit cannot establish shares or weights.

## Release boundary

See [the master plan](../plans/2026-12-17-autonomous-master-plan.md) §§5.66–67. The deployed migration is `20261222_assistant_workspace`. It adds strategy preferences and delivery state. Downgrade refuses to discard populated tables. The Compose overlay leaves `KITE_ASSISTANT_DELIVERY` off by default. See the [rollout record](2026-12-23-personal-rollout.md) for verification and limits. New channels and live proofs require separate decisions.

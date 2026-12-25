# Asking a market question and keeping the result

The signed-in workspace launched on 23 December. The 25 December changes are described below. Check the master log for deployment status. The examples use synthetic prices. No trading permission is needed to ask questions. The assistant cannot place orders, change a setup, acknowledge a risk warning or approve a trade.

## When AI quota runs out

Leave Assistant and scheduled checks enabled. The app can still run existing screeners, price alerts, scheduled research, notebook reviews and Journal queries. Open **Quick checks** for NIFTY reports, breadth, news and calendar events. News may lack categories and questions that require interpretation may need simpler wording. A missing market data source still limits what can be calculated.

DeepSeek and Jev recover independently. The first failed call can take time. The next eligible request tries again after 30 seconds, doubling the wait after each failure up to five minutes. Only one request per model per web process tests recovery. Idle periods use no model calls. A successful request clears the wait. Previous questions are never replayed. A web restart resets the in-memory cooldown. A missing or invalid key still needs to be configured.

## Compare prices and check news

These examples use the [native tool update](../research/2026-12-25-assistant-native-tools.md). Use uppercase NSE tickers. The historical price check accepts up to three instruments and uses completed dates in India. “November 2 to November 30” uses the current year in India. Specify both years for a range across New Year. If Kite is unavailable, daily checks may use saved bars. Check the dates shown before comparing stocks. Missing intraday bars cannot be replaced by daily closes.

- “Compare INFY and TCS prices from 2026-11-02 to 2026-11-30.” Look at each stock’s first and last available bars. A gap in the record can affect the comparison.
- “Show HDFCBANK hourly RSI 14 over the past 90 days.” This calculates the latest RSI from returned hourly closes across the preceding 90 completed calendar dates. It does not return a row for every hour.
- “Compare INFY returns for 1 week and 3 months.” The return comparison can use a live price. Check the source and cutoff in the evidence.
- “NIFTY 50 gainers over the last 15 minutes and related news.” Only passing stocks are checked. Headlines cover a limited 24-hour sample. A headline is not proof of why the price changed.

If a check needs more data, keep the verified part of the answer and read the missing requirement. A historical price lookup cannot reconstruct dated index weights or an options chain. Chat cannot execute a trade.

## Start with a question

Open **AI** and ask “In last one hour how much stocks gained in Nifty 50?” Read the time range and coverage first. The assistant uses two completed minute closes in one verified NSE session. If a stock was 105 yesterday, 99 an hour ago and 100 now, it gained over the hour while remaining down on the day. Missing observations are excluded and counted. If too few members share a recent endpoint or the session is too short, the calculation is unavailable.

1. Ask “Which of those are still down today?” in the same conversation. This uses the original group and cutoff even if prices have changed.
2. Ask “Make that 30 minutes” to run a new calculation. Expand the table for the individual stocks.
3. Choose **Save to Screeners**. A link always starts as an unsaved manual draft. Review the sample, choose when to check and how much history to keep, then confirm. **Drafts** holds saved drafts. **Move to My screeners** keeps the same history and schedule. A scheduled draft can already run before promotion.
4. Refresh a saved card to compare the new result with its previous sample. The two on-screen samples disappear on reload. Scheduled recordings can be opened from History. Editing creates a new version, so check the definition shown with each result.

## Follow up and manage saved work

In the [25 December update](../research/2026-12-24-assistant-integration.md), try “What drove that?” and “What offset that?” after a market result. The answer refers to the original time. **Facts selected by DeepSeek** means the model selected facts from the displayed market evidence. The app calculates the figures. A **Local summary** uses the same evidence without a successful model selection. To get current figures, run the check again.

Open **Screeners** from Assistant or Alerts. Use **My screeners** for saved analyses, **Drafts** for work in progress, **Rankings** for ranked lists and **Classic** for existing account scans. Use **Alerts** for price alerts. Its updates section holds scheduled reports, rules, follows and delivery when enabled. “Show my alerts” in chat opens a shortcut. Change an item in its own controls.

In strategy chat, try “Summarise properly” after a rules answer. Open **Code lines** to see the redacted source. Use a run or decision question to check what actually happened.

## Investigate a move and keep a research note

In **Assistant → Chat** select **NIFTY**. Under **Try a question**, choose “Investigate NIFTY 50 breadth and what drove the last hour” and send. For a broader check, ask “Investigate Nifty participation, intraday leadership and daily trend”.

The investigation can combine three different questions.

| Check | What the figures mean |
|---|---|
| Breadth | How many members are above, below or unchanged from the previous close |
| Last hour | Movement, participation and estimated point contributions over the most recent 60 completed session minutes |
| Daily trend | EMA 8, 16 and 50, RSI 14 and estimated contributions over 30 sessions, using daily closes |

Read the times and coverage for each check. The last daily close can be older than the intraday sample. Failed checks are shown separately. The optional **DeepSeek interpretation** compares supplied facts and names the supporting rows. Check those rows yourself. A valid reference does not guarantee that the model interpreted it correctly. If the model times out, the figures still work.

Use “What offset that?” to reuse the original investigation. A new investigation requests new evidence. Use an ordinary screener for other intraday windows and sector filters. The combined investigation cannot be scheduled as a new workflow.

### Keep the reasoning you had at the time

1. Choose **Make note** on an investigation, movement or technical result, breadth card or NIFTY report. The note uses the existing answer. Opening it never requests another quote or model reply.
2. When stock values are available, compare the biggest positive and negative moves. Switch between estimated contributions and percentage changes where available. The investigation uses the intraday table first, then daily data if no intraday table is available.
3. In **My view**, write what you think the evidence means and what would change your mind. For example, “Check whether participation improved by the close.” Keep your opinion separate from the recorded figures.
4. Choose **Save to Research**, **Add to existing note** or **Download Markdown**. Leaving the chat can discard an unsaved draft. A saved note keeps a separate copy of the evidence even if you clear the chat. The Markdown file includes your view and can contain private information.

### Keep more than one note on the same day

Open **Assistant → Research → New note**. Choose an IST date, including a holiday, and optionally give the note a title. Write your thesis, add tags such as `INFY` or `range-bound`, then save. You can keep morning, intraday and closing views separate or add later evidence to the first note. Use the date filter or search for a title, phrase, tag, saved scope or linked strategy. A newer edit from another device requires you to check the newer version before saving.

### Reuse a format

1. Open **Templates → New template**. For a public example, type “Every trading morning show NIFTY 50 breadth, contribution leaders and upcoming India events. Only show material changes since yesterday.” **Suggest format** can send this instruction to DeepSeek. Keep private information out of the prompt. You can also choose the sections directly.
2. Check the gaps. The market choices are breadth at the last completed close, estimated contribution over 30 sessions, India events and stocks near a 40-session low. Tick **Changes only** to compare the two most recent verified closes, even on a weekly schedule. Breadth needs a net change of at least five advancing stocks with the same 50 members. Leaders need a different biggest contributor or detractor over 30 sessions. Near lows needs a new name in the closest ten. The app lists missing coverage separately and keeps India events unfiltered. Reorder or hide sections and give the template a name.
3. **Preview sample** shows the data and sources available now. **Save template** creates a manual format. Run it on demand or use **Set schedule**. Preview the timing and **Confirm schedule** separately. Scheduled notes stay in Research. To stop future runs, pause or archive the template.
4. Morning runs use the 15 minutes before the verified NSE open. Close runs start 15 minutes after close. Weekly, monthly and yearly templates use the last verified trading day of that period. Missing calendar coverage can block scheduling. No extra service is needed.

### Check an expectation later

To test a range idea, open **New note** before today's verified NSE close and expand **Check a NIFTY 50 closing range**. Enter a percentage from 0.01 to 20. For example, 0.5 means the closing index must be within ±0.5% of the previous trading close. Exactly 0.5% counts. A large intraday swing can still end inside the range. This measures the close alone and makes no claim about a trade's profit.

The threshold locks when the note is created. Reopen it after the close to see the signed move and result. A missing session or an unfinished daily candle keeps the check pending. Updated prices can change the result when you reopen the note. Reopen a review and choose **Update review** to incorporate it.


1. Open a saved note and expand **Journal outcomes**. Choose Practice or live, find the trade for that date and record a measurable criterion such as “Absolute closing move within 0.5%”. Leave open trades unscored. For settled trades, enter your own assessment and a comment. A later score for the same trade and note supersedes the earlier one in reviews. The original entries remain visible.
2. Use **New review** for a day, Monday–Sunday week, month or year. A review counts original notes by date and links to their saved evidence. Counts show missing sessions, partial periods and unresolved assessments. Results are split by mode and count each linked closed trade once for net P&L. These are snapshots at linking time. You score linked trades yourself. Automatic NIFTY checks appear separately.
3. Reopen a source to check the original view. An older review shows a warning when its sources or results change. **Update review** refreshes it. Reviews are read-only. For recurring reviews choose the period as the template format.
4. A lesson worth keeping goes through **Memory** and its approval controls. The notebook never sends saved text, Journal records or evidence to Hindsight. The existing opt-in sync shares approved labels and opaque identifiers.

The notebook requires migration `20261224_assistant_notebook`. Notes have no automatic expiry. A note holds up to 12 saved answers and 512 KiB of JSON, with a 16,000-character body. Reviews accept up to 2,500 source notes within that size limit. Downgrade refuses to discard saved notebook data.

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

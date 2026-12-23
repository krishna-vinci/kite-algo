# Asking a market question and keeping the result

Deployed for the signed-in app on 23 December. The examples use synthetic prices. No trading permission is needed to ask questions. The assistant cannot place orders, change a setup, acknowledge a risk warning or approve a trade.

## Start with a question

Open **AI** and ask “In last one hour how much stocks gained in Nifty 50?” Read the time range and coverage first. The assistant uses two completed minute closes in one verified NSE session. If a stock was 105 yesterday, 99 an hour ago and 100 now, it gained over the hour while remaining down on the day. Missing observations are excluded and counted. If too few members share a recent endpoint or the session is too short, the calculation is unavailable.

1. Ask “Which of those are still down today?” in the same conversation. This uses the original group and cutoff even if prices have changed.
2. Ask “Make that 30 minutes” to run a new calculation. Expand the table for the individual stocks.
3. Choose **Save to Screeners**. A link always starts as an unsaved manual draft. Review the sample, choose when to check and how much history to keep, then confirm. **AI drafts** holds saved drafts. **Move to My screeners** keeps the same history and schedule. A scheduled draft can already run before promotion.
4. Refresh a saved card to compare the new result with its previous sample. The two on-screen samples disappear on reload. Scheduled recordings can be opened from History. Editing creates a new version, so check the definition shown with each result.

## Two ways to study a move

- Ask “NIFTY 50 movement in 15 minutes, 1 hour, 2 hours and 5 hours”. The first interval defines the group. Net return shows direction. Travel adds absolute changes along the path, so a round trip can have high travel and little net movement. Expanding the evidence shows estimated upside, downside and net index points. Where the full basket is priced, compare them with the observed index change and the residual. Estimates use dated weights repriced to the start of each window. Gaps, stale weights and corporate actions can affect them.
- Ask “Show Nifty 50 IT stocks EMA 8, 16, 50, RSI 14 and contribution over 30 days”. This uses completed daily closes and trading sessions. Try banks as a second group. The advanced editor accepts bounded formulas over columns, such as `spread = ema8 - ema50`. Changing lookback changes the comparison close. Missing values stay unknown. This is a limited set of supported analyses. It cannot run arbitrary programs, reconstruct every historical weight or combine independent saved workflows.

## Asking without recording

On-demand history was deployed on 23 December 2026. For a NIFTY 50 movement question, a manual preview or a card refresh, the assistant checks verified membership and the NSE session before looking for missing prices. It can read completed one-minute bars directly from Kite for the index and relevant stocks. A cold request for the full index can take around 17 seconds. The existing history limiter is shared. If the latest common close is delayed, check the time shown in the answer. Missing bars can leave the travel column blank even when both endpoints are available.

The fallback keeps prices in process memory for reuse for up to 90 seconds. It does not insert candles, set up a screener or change retention. Chat history still contains the answer. Enabling a visible card’s automatic refresh can request more bars each minute. Background schedules and interval previews continue to rely on stored bars. A successful interactive answer does not establish coverage for a scheduled screener.

## Control collection and delivery

The visible card can refresh once a minute. Scheduled intraday checks poll every 5–60 minutes. Neither is a tick stream. A saved interval check with 7, 30 or 90 days of recording also requests shared minute capture for NIFTY 50 and its constituents. This needs both assistant and watches enabled, verified membership and market data. Allow time for a full window to accumulate. Capture is shared across rules. Up to 19,125 bars can be produced in a 375-minute session, about 4.78 million bars in 250 such sessions. Result expiration does not remove shared market history. Budget for database indexes and backups separately. A restart can leave a partial opening minute and the final minute may await a later tick.

Leaving recording off keeps the latest check status without a scheduled result archive. A conversation can still contain the original answer. Pausing a rule stops new scheduled checks for that rule. Expired snapshots are swept daily while the scheduler is running. Collection and retention require an operator pilot before broad use.

Optional Updates require the delivery feature and a separate owner confirmation. Review the ntfy destination, what can appear on a lock screen, IST delivery times, quiet hours and expiry. An article can link to several setups in one in-app update. Missing links mean exposure could not be confirmed. External messages omit holdings and setup links. Safety notices use their existing delivery path.

## Study one strategy

Open **Ask about this strategy** on the setup. Check mode, version, job and run. Decision evidence, daily exceptions and missing data are local. Saved priorities affect display for that version only. **Since entry** uses the recorded option contracts and available samples. A quote is not a fill. Practice versus live comparison checks compatibility before interpreting results. Journal and the run drawer distinguish estimated, recorded and unknown charges. A missing charge schedule cannot establish final broker costs.

Use **Download for research** on a portfolio decision and take the file to the separate research computer. The allowed numeric fields and version fingerprint are defined in [the exporter](../../frontend-next/features/strategies/components/research-export.tsx). Use the SDK research environment with the original bars and backtest output.

```sh
python examples/research/compare_portfolio.py decision.json --bars bars.parquet --result result.json
```

A missing stage is unknown. A comparison is only as complete as the report. A generic target with no unit cannot establish shares or weights.

## Release boundary

See [the master plan](../plans/2026-12-17-autonomous-master-plan.md) §§5.66–67. The deployed migration is `20261222_assistant_workspace`. It adds strategy preferences and delivery state. Downgrade refuses to discard populated tables. The Compose overlay leaves `KITE_ASSISTANT_DELIVERY` off by default. See the [rollout record](2026-12-23-personal-rollout.md) for verification and limits. New channels and live proofs require separate decisions.

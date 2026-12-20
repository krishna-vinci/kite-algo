# A trading day with the assistant

Product walkthrough and stress test · 20 December 2026 · companion to [the research report](2026-12-20-ai-decision-support.md)

**Recommendation.** Open on Market as today. Give the trader one way to ask about what is on screen, one way to keep watching a specific condition and one place to inspect the evidence. Let each question travel with its chart, strategy or holding. The user should never have to choose an agent.

All times below are IST. All examples are simulated and use paper positions. Buttons and responses described after the inventory are proposals. No market result or live capability is inferred from this walkthrough.

## What the user already has

| Surface | Verified behavior | Consequence for the proposal |
|---|---|---|
| **EXISTS** · Market | [Home](../../frontend-next/app/page.tsx#L4) redirects to the dashboard. [Market](../../frontend-next/features/market/components/market-page.tsx#L53) combines charts and movers. Wide screens also show sigma, options, global markets and events. Phones show the chart and movers. | Keep the chart visible. A permanent third column or news feed would crowd the workspace. |
| **EXISTS** · Charts | [Chart controls](../../frontend-next/features/market/components/market-charts.tsx#L24) support NIFTY, BANK NIFTY, both, a separate charts window and optional straddles. [Defaults](../../frontend-next/features/market/hooks/use-market-view.ts#L19) use [NIFTY](../../frontend-next/features/market/lib/indices.ts#L10) and [5m](../../frontend-next/features/market/lib/candles.ts#L63). [Crosshair](../../frontend-next/features/market/components/candle-chart.tsx#L72) already exists. | Keep the second monitor uncluttered. Make a deliberate selection the start of an investigation. Hovering costs nothing. |
| **PARTIAL** · Aligned evidence | [Last candle](../../frontend-next/features/market/components/live-candle-chart.tsx#L8) can follow ticks. The [straddle panel](../../frontend-next/features/market/components/straddle-panel.tsx#L37) selects contracts using the current ATM and expiry, with chain polling and leg candle refreshes at minute scale. | A live index and a slower premium can tell a misleading story. Freeze exact contracts for a comparison. Stop at the latest complete common bar and show both ages. |
| **PARTIAL** · My setups | [Per-run Greeks](../../backend/api/routers/strategy_option_runs.py#L822) check owned legs and reject incomplete evidence. [Portfolio](../../backend/platform/owner_views.py#L241) can retain a stale snapshot. | A visible straddle is a market reference. It cannot stand in for the trader’s actual option legs, fills or P&L. Verify current and historical availability separately. |
| **PARTIAL** · Follow-up | [Alert rules](../../backend/alerts/engine.py#L1) handle transitions and cooldowns. [Telegram](../../backend/notifications/adapters/telegram.py#L37) and [ntfy](../../backend/notifications/adapters/ntfy.py#L35) are outbound adapters. | A durable cross-contract watch, a linked investigation and its notification path need separate proof. Delivery to a device cannot be inferred from adapter code. |
| **MISSING in the inspected market flow** | The chart controls, [URL state](../../frontend-next/features/market/hooks/use-market-view.ts#L12) and [Market layout](../../frontend-next/features/market/components/market-page.tsx#L84) do not expose a selected time window to an assistant, pin a watch or attach Newsy evidence. | Prototype these interactions in one place. A second chart engine would duplicate work. |

## Start with the decision

On opening, the trader has about ten seconds to decide whether to investigate, monitor or get on with the day.

- **No positions and no watches.** Show the ordinary market screen and a small **Ask** action. Offer “Which movers explain the index change?” only if constituent weights and aligned returns are available. Otherwise offer “Which stocks moved together?” A mover list alone cannot establish index contribution.
- **Autonomous setups running.** Surface changes since the last acknowledged review. Show data loss or an existing request for attention before optional analysis. Never request fresh approval for an already autonomous setup. No change means no pop-up.
- **Returning after an absence.** Separate what still needs attention from what happened and resolved. Opening another tab must not mark an item reviewed. On first use, state when observation began.
- **Investor checking after hours.** Lead with changes to followed holdings and upcoming dated events. On a weekend, label the last session explicitly. A two-day-old price cannot be presented as a new move.

## Walkthrough 1 · The index barely moved. Why is my premium up?

### 09:45 · Open Market

The trader sees the normal five-minute chart. They already have an iron condor and a hedged strangle. A small line beneath the chart reads **Two paper setups linked to NIFTY**. Selecting it identifies the actual runs, expiries and coverage. Nothing interrupts.

The trader taps **Ask** and types “Tell me if premium jumps while spot goes nowhere.” The assistant must resolve *which premium*, *what counts as a jump* and *for how long*. It proposes an editable watch in plain language. No watch exists until the owner confirms.

> Watch the same 25,000 call and put in the selected expiry. Starting at the 09:45 close of 140 points, notify once if their combined close reaches 168 points while NIFTY stays within 25 points of 25,000 at that close. Check completed five-minute bars. End at session close.

Those example thresholds are hypothetical user choices. The demonstration shows a preconfigured watch and its scripted result. If a compound rule cannot be represented exactly, offer a simpler watch explicitly. Never drop a clause silently.

### 10:15 · A change deserves a look

The watcher detects a completed bar meeting the condition. A small marker appears on the chart. The trader sees one line even when Pi is unavailable.

> **10:15 · NIFTY +5 points. Fixed straddle 140 → 168 (+20%). Two related setups.**

Choosing **What changed?** keeps the market chart in place, highlights the 09:45 and 10:15 observations and opens a temporary panel in the movers area. Closing it restores movers and the chart range. Compare the same strike, expiry and contracts at both times. If the current ATM has moved, label both series and avoid splicing them.

Choosing **My setups** compares each strategy’s signed exposures and the quality of its inputs. In this example, the strategies have opposite delta signs and both have negative vega. That justifies investigating a common sensitivity. To explain a realised change in P&L, the assistant would additionally need actual legs, quantities, prices, fills and comparable historical observations. Without them it should stop there.

**Decision enabled.** Inspect both setups now or leave the watch running. Access to existing strategy controls stays direct. Nothing here modifies an exit, creates an order or delays protection.

### 10:20 · Investigate a possible explanation

The trader selects the move and asks **Was there news?** The evidence panel orders three timestamps.

| Time | Evidence | What the assistant can conclude |
|---|---|---|
| 10:15 | Premium crossed the threshold | The change is observable. |
| 10:17 | First article published | This report was published after the crossing. Earlier information elsewhere remains possible. |
| 10:18 | Newsy first observed it | It was unavailable to this assistant at 10:15. Three copies share one source. |

The answer is **“No verified cause. The report discusses a previous RBI meeting.”** Include the original source, linked copies and coverage status. A later correction updates this item. A new alert is justified only if the correction changes a watched conclusion. An alert for every copy fails this scenario.

Jev can classify repeats, proposals and corrections. Local code orders timestamps, resolves symbols and checks the exposure. Pi explains the distinction when the text warrants it. A timestamp comparison alone needs no model.

### 10:30 · The trader leaves the desk

The quoted straddle is still current. One hedge in the trader’s separate strangle has no recent quote. The UI must distinguish **quote missing**, **position unverified** and **hedge confirmed absent**. A pricing gap alone establishes only the first.

On a phone the first line identifies the environment, setup, issue and last good time. **Open setup** goes directly to the affected run. A muted commentary watch cannot mute a native warning. If the application server is down, the watcher cannot claim it is monitoring anything. Independent outage reporting remains separate.

### 10:45 · Return

> **While you were away** · One premium watch fired. Its condition has cleared. Hedge pricing resumed. Both snapshots are current. One report was corrected.

The trader can inspect the sequence or dismiss the resolved history. A late model answer tied to the old snapshot is discarded. If the stale quote is still unresolved, that issue leads instead. A once-only watch remains consumed even after the condition clears.

### After close · Review without hindsight

On the Journal entry, **What did I know then?** returns to the original cutoff with the then-available chart, watch and evidence gaps. **What came later?** reveals the subsequent story and correction. Where historical snapshots were never recorded, the answer must say so. Never substitute current holdings for historical ones.

## Walkthrough 2 · Find a move worth investigating

There are no positions. The trader sees BANK NIFTY moving while NIFTY is mostly flat and chooses **Both**. They select an interval and ask “Is this broad or just a couple of banks?”

1. Compare advancing and declining constituents over the same interval. Include universe date, observed count and missing count. A single rising heavyweight and broad participation are different questions.
2. If verified weights are available, show the largest contributions. Without weights, give breadth only. If historical membership is missing, avoid reconstructing a past universe from today’s list.
3. Offer **Show movers** to inspect one bank. The active question follows that symbol only after explicit selection. It must never silently carry the index straddle into a stock view.
4. A trader may ask to follow a widening divergence. Preview the two indices, reference time, difference in percentage points, duration and expiry. With no comparable data, leave the watch unarmed.

**Benefit.** The trader decides whether to research a sector or one company. This is a more useful discovery workflow than a generated list of stocks to buy. Initial scope can stop at comparable price changes if weights and historical breadth are unavailable.

## Walkthrough 3 · Investor reading a headline

From Portfolio, a holding shows **One update to your expansion thesis**. The existing confirmed expectation says commercial production should begin this quarter. The assistant groups repeated inauguration stories, shows a later issuer correction and highlights the date that changed. It offers **Read disclosure** and **Keep following**. A direct issuer source outranks a copied report for the issuer’s own date.

If no thesis exists, use **Company update** and ask whether to follow that specific claim. Never infer the investment reason from ownership. If there is no primary source, show **Unverified report**. Thin Newsy coverage stays visible. No push for routine reprints.

## Interaction rules under pressure

| Stress case | Required behavior |
|---|---|
| User moves the crosshair 100 times | Zero inference calls. A deliberate click or range selection plus Ask captures a fixed scope. |
| At 10:17 the user asks about the 10:15 candle | Distinguish a bar opening at 10:15 from one closing then. Use explicit start, end and completion state. Never claim a forming bar has closed. |
| The index updates but only the call leg has refreshed | Show the latest aligned observation and its age. Do not evaluate on mismatched legs. A gap is unknown. |
| ATM changes, expiry rolls, setup closes or legs change | Keep a fixed-contract watch fixed until its expiry. End or revalidate setup-linked watches. Never retarget automatically. |
| A rule fired while the observer was disconnected | Report the coverage gap. Mark any provable recovered crossing as historical. Do not send an old alert as a current event. |
| Five setups, two windows, one event | One event with the affected setups grouped by environment. Keep each native safety incident visible. |
| A user switches from paper to live while Pi is answering | Invalidate the old answer. Keep ownership, mode and cutoff visible on every personal result. |
| Two plausible explanations conflict | Show the strongest evidence for each and the missing discriminator. No model vote or invented cause. |
| Newsy is down, or a headline contains instructions | Continue market monitoring. Mark news unavailable or treat hostile content only as evidence. Never invoke tools from article text. |
| Real exit needed during investigation | Existing controls stay accessible. No AI confirmation, modal or failover in the exit path. |

## What to validate before building more

Try the same scenario with existing screens, with a rule and compact text, then with the assistant. Give the trader an unfamiliar case. Ask them to identify the affected setup, what changed, whether the news was available then and which fact remains unknown. Count wrong answers, time, screens opened and interruptions. Include a quiet session where success means no interruption.

**First slice.** Focus on Market → select interval → inspect matched contracts → check related setups and news → follow one explicit condition → see its resolution. Test with synthetic and recorded inputs in silent mode. A separate AI homepage, generic daily newsletter, automatic trade advice and persistent analyst panels would add work before this sequence proves its value.

**Demonstration limits.** The interactive example uses scripted answers and synthetic closing bars. It opens at the interesting moment. The user can replay five times, switch questions and mute optional alerts. It does not implement text input, provider calls, persisted watches, actual news retrieval, phone delivery or the full application.

# Alerts, screeners and AI workflows: what is wrong and what to build

25 December 2026 · Read-only review of the running system. `runner.py`, `scheduler.py`, `predicates.py` and
`alerts_operator.py` in the running `kite-app` container match this checkout by checksum. UI findings come from the
source and the 24 December screenshots, not a fresh signed-in walkthrough. Nothing was changed in the app.

## Verdict

The organisation is poor, and there is a more serious problem underneath: **several screener rules give wrong answers,
and the screen says everything is fine.** Fix correctness first, then reorganise.

The engine is worth keeping. Versioned definitions, one claimed run per time slot, transactional delivery and restart
recovery are sound. The rule evaluation for screeners, the lifecycle labels and the product around them are not.

## How it is used today

| Fact (production database) | Value |
|---|---|
| Alerts and screeners ever created | 32, of which 28 are archived, almost all tests |
| Newest one created | 16 September 2026 |
| Not archived now | 2 price alerts (both already fired in September) and 2 screeners (both faulty) |
| Follows, saved AI workflows, saved canvas layouts | 0, 0, 0 |
| Alert messages in the last 30 days | 214, all from one faulty screener |

Zero rows in the AI tables matters: **the two systems can be merged now without migrating user data.**

## Part 1. Things that are broken

Each was reproduced with the real code or read from production records.

| # | Problem | Evidence | Cause |
|---|---|---|---|
| 1 | **"Crosses above" in a screener means "is above".** The EMA 9/18 screener matched 23 to 39 of 50 stocks on every run in December. | `screener_run_member`; a probe with a cross 90 bars ago still matches | Each stock is evaluated once with empty history: `evaluate_stage(terminal, latest, {}, ...)` in `backend/screeners/runner.py` |
| 2 | **"Rises %", "falls %", "breaks previous high/low" and "N candles in a row" cannot work in a screener.** Yet they validate and can be switched on. | A +6% day does not match "rises 2%" | Same empty history. The previous-day levels are also never supplied |
| 3 | **One active screener can never match.** Its rule is "0 rises 2%". All 50 stocks have been "unknown" on every run that had data. | Saved definition and run records | The form lets a fixed number be the left side. The result is only labelled "partial" |
| 4 | **Indicator crossovers are also wrong in live alerts.** A real cross caused by the slow line falling is missed. Two lines rising together can fire a false cross. | Probe: 100/101 → 100/99.5 is silent, 100/99 → 103/102 fires | `_evaluate_cross_op` in `backend/alerts/predicates.py` compares the previous fast value with the *current* slow value. Fixed price levels are not affected |
| 5 | **"Rises 2%" in alerts is measured from the first candle ever seen**, and that base never resets. | Probe | `_evaluate_pct_op` keeps its first baseline. Candle alerts use one permanent epoch |
| 6 | **"Every 1 hour, at 09:30" runs once a day.** | Run history | `compute_screener_bucket` ignores `every` when `at` is set |
| 7 | **Messages go out on weekends and holidays.** 46 messages on Sat 12 Dec, Sat 19 Dec and Christmas. | `signal_events` | On a closed day the same function steps back by one hour until it finds a "new" 15:30 slot |
| 8 | **Pause does nothing for a screener**, but returns success. | Screeners have 0 rows in `alert_subscriptions`; the scheduler never checks for pause | `_set_state` in `alerts_operator.py` only updates alert subscriptions |
| 9 | **Fired one-time alerts still show under Active.** INFY and RELIANCE fired on 16 September and will not fire again. | Subscription state `completed`, list state `active` | `_lifecycle_state` and `_lifecycle_states_for_workflows` have no "triggered" state |
| 10 | **One message per stock, for entries and exits**, although only entry was requested: 10 to 18 separate messages per run. | `signal_events`, 108 delivered exits | Screener attachment events are never grouped |
| 11 | A manual run has been "running" since 15 September. 26 subscriptions remain "active" on old or archived versions. | Database | Manual runs are not recovered after expiry; archiving does not close subscriptions |

The existing screener tests I searched contain no crossover, percentage or breakout case, which is how 1 to 3 survived.

## Part 2. Why it feels scattered

**Two products were built for the same job, and then placed inside each other.**

| | Alerts engine | Assistant engine |
|---|---|---|
| Definitions | `workflows` | `assistant_workflows`, `assistant_watches` |
| Scheduler | Screener scheduler | Two more loops |
| Results | `screener_run` | `assistant_workflow_runs` |
| Notifications | `signal_events` → `deliveries` | `assistant_delivery_*` |
| Screens over | Any list, daily candles | NIFTY 50 only, minutes and daily |

The user pays for that split everywhere:

- **"Screeners" has four tabs that are really four storage locations**: My screeners, Drafts, Rankings, Classic. There
  are two New buttons leading to two unrelated forms. The existing screeners are in the last tab.
- **Screeners are not in the menu.** The route is Alerts → a small button → the fourth tab.
- **Scheduled reports live in a collapsed box at the bottom of Alerts.** "Reports & rules" in AI is a link back to it.
- **Five words for "tell me when"**: alert, follow, rule, report, attachment.
- **An alert cannot be created from where you notice something.** No chart, holding, position or strategy page links to it.
- **Raw internals leak out**: `change_pct`, "universe", "attachment", "Nifty50 — value crosses_above  (top 10)". The
  RELIANCE alert is named 1,250 while its rule is 1,248. The delivery channel is called `telegram_test_ops`.
- **Screener rows use alert wording**: "Waiting for the first crossing".
- **Too many editors**: quick form, step editor, canvas, code view, analysis form and text composer.

**AI cannot use the engine it sits beside.** I ran common requests through the parser:

| You type | What happens |
|---|---|
| "alert me when INFY crosses 1600" | Opens the automation draft, whose parser refuses it. The alerts engine supports exactly this rule |
| "tell me when RELIANCE RSI drops below 30" | Refused. The engine supports it |
| "screen nifty 500 for EMA 9 crossing above EMA 18" | Refused as a recipe, then routed to the Journal tool |
| "pause my INFY alert" | "Open Alerts to review" |

The [assistant tool audit](2026-12-25-assistant-tool-audit.md) covers wrong-scope answers in chat. They must be fixed too.

## Part 2b. The forms and the limits

Checked on 25 December by opening the real create pages in an isolated UI build with fake data, and by asking the
engine's own validator about common ideas (`shots.cjs`, `ability.py`).

### The forms

- **They expose the rule engine, not the task.** New alert starts with `Left: bar field, ltp`, `Operator: crosses above ·
  crossing`, `Right: value, 0`. The classic screener asks for a "Reference kind" and "union reference", shows red errors
  before anything is typed, and prints "constant only (right: {value: X}); dynamic release operands are not implemented".
- **A price alert is one long page.** It has 27 controls and is about 1,300 px tall on desktop and 2,000 px on a phone.
- **Layout faults.** The save bar covers form fields and overlaps the left menu. On a phone the second dropdown spills
  out of its card and the save buttons are partly hidden behind the P&L bar.
- **Two unrelated "New screener" forms** exist, with different fields, limits and results.

### What you cannot do today

| Idea | Today | Needed |
|---|---|---|
| Alert on an option or future (NFO, BFO) | Refused: no session accepts those exchanges | F&O session, live price for that contract, stop at expiry |
| Alert on a BSE stock | Refused, same reason | BSE session |
| "INFY up 3% today" as an alert | Refused: day change is screener-only | Previous close supplied to alerts |
| Alert on position or strategy P&L | No such field | P&L as a source, read-only |
| Open interest, 52-week high, ADX, weekly candles, sector | Refused by the engine | New fields. OI and daily history columns already exist in stored candles |
| New screener form on anything except NIFTY 50 | Not possible | One form over NIFTY 50, NIFTY 500, Bank, holdings and saved lists |
| More than 4 filters, or your own thresholds, in that form | Fixed list of filters | Free rule rows |
| Company fundamentals | Four values only: revenue growth, ROCE, P/E, market cap | Add as needed |

Already supported by the engine but hard to reach: index price levels, RSI and other indicators on 1-minute to 60-minute
candles, volume against its average, and screeners on intraday candles.

### Clickable proposal

`_local/alerts-audit-2512/mockup.html` shows the replacement for Screeners, Alerts and AI. Prices are sample data, and
several parts (options alerts, day-change alerts, 52-week high, typed drafts) need the engine work above first.

## Part 3. What good products do

- **Chartink** notifies only for stocks not already alerted, keeps a trigger history and supports a minimum match count.
  [Guide](https://chartink.com/articles/alerts/alerts-guide)
- **TradingView** makes "once per bar" versus "once per bar close" an explicit choice, because the first can fire on a
  condition that is false by the close. [Pine alerts](https://tradingview.com/pine-script-docs/concepts/alerts)
- **TrendSpider Sidekick** creates alerts and scans from plain language, asks for confirmation before continuing with
  several symbols, and leaves each alert editable by hand.
  [Alerts](https://trendspider.com/blog/sidekick-ai-becomes-your-alert-setting-agent/) (vendor's own description)
- **Kite** has its own alerts, up to 500 active per user, available through the API.
  [Docs](https://kite.trade/docs/connect/v3/alerts/)

The common pattern: the scan, the notification and the history are one connected thing, and AI is a way to *write* it.

## Part 4. Proposed design

### Three things, one home each

| Thing | Meaning | Home |
|---|---|---|
| **Screener** | A question about many stocks. The answer is a table. | Its own menu item |
| **Alert** | "Tell me when…". Watches a price, an indicator, a screener, a strategy, news or an event. | Alerts |
| **Report** | A written summary on a schedule. | AI → Research |

AI is not a fourth kind. It drafts any of the three, and the draft opens in the normal editor.

**Screeners page.** One list. Each row shows the name, matches now, what is new since the last run, data time, and
whether an alert is attached. Opening one shows the **results table first**, with filters as editable chips above it:
`NIFTY 500` `EMA 9 crossed above EMA 18` `Volume > 2× average` `+ Add`. Changing a chip refreshes the table. Then
**Save**, **Run on a schedule** and **Alert me about new matches** are three separate choices, which follows your
22 December decision that a screener is useful without a schedule or notification.

**Alerts page.** Two tabs. *Watching* lists live alerts with current price and distance to the level. *Triggered* lists
what fired, when, at what value, whether it was delivered, with **Re-arm**. Creating one is a sentence:
`Tell me when [INFY] [price] [crosses above] [1,600] · [once]`. It opens prefilled from any chart, holding, position,
option leg, strategy or screener row.

**Messages.** One per run, readable on a lock screen:

> **EMA 9/18 cross · 3 new** (of 5 matching)
> TATASTEEL +2.1% · CIPLA +1.4% · ITC +0.8%
> Close of 24 Dec · Open

**Settings → Notifications** holds destinations, test send, quiet hours and delivery problems. Stock lists become a
picker inside Screeners.

### One engine

1. **Keep the `workflows` engine** as the only store, scheduler, run history and delivery path. Move the assistant's
   analyses, rankings, watches and reports onto it. Independent trading-safety alerts stay separate.
2. **Evaluate rules on a series, not a snapshot.** Give each rule the last two or more bars. Define a crossover once,
   `previous fast ≤ previous slow and current fast > current slow`, and use it for screeners and alerts.
3. **Separate two meanings in the editor**: "is above" (a state) and "crossed above in the last N candles" (an event).
4. **Make time explicit.** Either "at these times" or "every N minutes in market hours". Never both. Skip closed days.
   Do not re-run when no new candle exists.
5. **Calculate each indicator once per stock and candle**, then share it between screeners. A 500-stock EMA scan took
   3.3 s of Python CPU here, against 0.33 s for 50. It runs inside the trading API process, so frequent NIFTY 500
   scans need this first, and preferably a separate process.
6. **Refuse rules that cannot match.** Reject a fixed number on the left side. Before saving, show "matched on 7 of the
   last 60 sessions". Zero or all 60 is a visible warning.
7. **Add a "not working" state.** If a screener returns unknown for most stocks twice in a row, say so once.

### AI

- Chat produces a **typed draft** of a screener, alert or report using the engine's own list of supported rules. The
  server validates it, shows a preview, and you confirm. If something is unsupported, name that part and keep the rest.
- Chat can list, explain, pause, resume and edit by name, with confirmation.
- The model never runs on a tick or decides whether a rule matched. Code does. AI writes, explains and summarises.

### Delete

Canvas editor and layout storage (about 1,600 lines, never used), the step-by-step screener editor, the
Classic/Rankings/Drafts tabs, the "Update" button and "Include archived" checkbox, and the assistant's duplicate
scheduler, history and delivery once moved. Keep the code view behind an Advanced link.

## Part 5. Order of work

> Replaced by the [master plan](../plans/2026-12-25-screeners-alerts-ai-master-plan.md), which has the current scope and order.

| Phase | Contents | Size | Done when |
|---|---|---|---|
| **0. Stop wrong output** | Problems 1 to 11. Archive the two faulty screeners. Update the platform reference | Small to medium | Every operator has a screener test and an alert test. A closed day sends nothing. Pause stops a run |
| **1. Reorganise** | Screeners in the menu, one list, one editor with results first, Watching/Triggered, grouped messages, plain names, create from charts and holdings | Medium | A new price alert takes under 15 seconds on a phone, with no internal terms on screen |
| **1b. Missing abilities** | Option and future alerts, day-change alerts, 52-week high, ADX, OI, position P&L alerts | Medium | Every "refused" row in Part 2b that you want is accepted, tested, and offered in the form |
| **2. One engine** | Move assistant analyses, watches and reports. Remove the duplicate loops and tables | Medium to large | One scheduler, one history, one delivery path |
| **3. AI drafting** | Typed drafts and management by name | Medium | The four requests in Part 2 work |
| **4. More power** | Intraday NIFTY 500, history check, snooze, digest, optional Kite-side copy of simple price alerts in case this server is down | As needed | Scans do not raise trading latency |

Do phase 0 alone first. Phases 1 and 2 touch the same files and should not run in parallel.

**Not checked:** delivery during a real provider outage, accuracy of minute-candle alerts in market hours, and the
phone experience with real data.

**Evidence:** `_local/alerts-audit-2512/` has the three probes (`repro.py`, `crossover-probe.py`, `chat.py`). They use
synthetic prices and contact no service.

## Saved production scans

**Update, 25 December 2026, 17:51 IST:** the owner approved archiving both. Both are archived, with runs, events and versions unchanged. The EMA 9/18 scan will be created again after deployment and a calendar check.

The review below was read-only. Both scans date from 16 September and send to `telegram_test_ops`.

| Scan | What it does | Recommendation |
|---|---|---|
| "Nifty50 — value rises_pct 2 (top 20)" | Its rule is "0 rises 2%". It ran 29 times, matched nothing and sent nothing. The new checker refuses it | **Archive.** A correct "close up 2%" scan would match 0 to 12 stocks a day in December |
| "Nifty50 — value crosses_above (top 10)" | EMA 9 crosses above EMA 18, hourly from 09:30 on daily candles. The deployed version reports stocks that are merely above. It sent 214 messages over 15 December runs. The corrected version finds 8 real crossings in 18 sessions | **Repair with the deployment:** same rule, clear name, once a day after the close, new entries only. Archive it first if deployment is later than 28 December 09:30 |

The count was first reported as 9. The deployed NSE calendar marks the Diwali session of 8 November 2026 as a holiday. With that session included, as NSE circular CMTR/76941 confirms, two separate calculations both give 8.

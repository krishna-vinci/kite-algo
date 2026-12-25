# Master plan: screeners, alerts and AI

**Date:** 25 December 2026
**Status:** Approved with changes for engineering on 25 December 2026. Stage 1 rule fixes and the Alerts pages from stage 3 are committed locally (`78b7344`). Market alerts (stage 3), position and combined-premium alerts (stage 4) and the full screener (stage 5) are committed locally (`5534310`). Live scanning and option rules (stage 6), quiet hours, daily message, snooze, strategy news and company dates (stage 7) and the daily check for the trial (stage 8) are built locally and not committed. Nothing is deployed. Both faulty saved scans are archived: see the [review](../research/2026-12-25-alerts-screeners-ai-review.md#saved-production-scans). The live-session checks for stages 3 to 7, the assistant half of stages 2 and 7, news about holdings, Kite copies, the five-session trial and the removal of old parts remain. IV and OI work reuses the existing five-minute NIFTY archive. See the decision below.
**Evidence:** [review of 25 December](../research/2026-12-25-alerts-screeners-ai-review.md)

## 1. Engineering decision

**Response to the proposer.** Approved with the conditions at the end. Keep the two everyday destinations. Screeners answers “which stocks match?” Alerts answers “what am I watching and what fired?” A report can use a saved screen without making another copy of the rule.

For the Alerts page, keep **Watching** and **Triggered**. Show the instrument, plain-language condition, last check and pause or resume on each watched rule. Show the observed values, time in IST and delivery outcome on a trigger. A repeating rule can have history and still be watching. A fired one-time rule belongs in Triggered. Make paused, expired and archived rules findable without extra tabs.

Use one short creation form from the page, chart, holdings and chat. Ask for the missing side of a crossing. Show the price or indicator unit, notification frequency and destination before saving. Put uncommon controls behind Advanced. Test the phone flow and verify that a paused rule stays paused through edits and membership refresh. Preserve the existing pages and history until the trial passes.

Rebuild screeners, alerts and the AI's saved work as one system, in eight stages. The stages define build order. Data-dependent features require verified inputs before release.

The engineering decision covers the following items.

1. One shared engine replaces the two that exist today.
2. The old screens and duplicate code listed in section 11 are removed at the end.
3. Work follows the stage order in section 12, and each stage must pass its check before the next begins.
4. The defaults in section 14, unless you change them.

It does **not** approve any broker order, production deployment, data deletion or paid data source. Each of those is
asked for separately.

## 2. Why

- **Results are wrong.** "Crosses above" in a screener matches every stock that is already above. One EMA screener
  matched 23 to 39 of the NIFTY 50 on every December run and sent all 214 alert messages of the last 30 days, 46 of
  them on days when the market was closed.
- **Some rules never match in a screener:** rises %, falls %, breaks previous high or low, and several candles in a row.
- **Controls mislead.** Pause does not stop a screener. Fired one-time alerts still show as active.
- **Forms expose engine terms.** A price alert has 27 controls on a page about 2,000 px tall on a phone.
- **Important alerts are impossible:** options, futures, BSE stocks, day change, and position P&L.
- **Two systems do one job.** The alerts engine and the AI assistant each have their own scheduler, history and messages.

## 3. Goals and limits

**Goals**

- A new price alert takes under 15 seconds on a phone.
- Every match can be explained and checked by hand.
- One message per run, containing only what is new.
- Screeners and alerts accept the same rules wherever the rule makes sense for both.

**Limits that never change**

- Screeners, alerts and AI never place, modify or cancel orders.
- Trading-safety alerts and actual stop-losses stay independent. A position alert is a warning, not protection.
- Code decides whether a rule matched. AI never does.
- Missing, old or mismatched data shows "no data" and never fires.

## 4. One engine

The existing `workflows` engine is kept and extended. It becomes the only rule library, scheduler, run history and
message queue.

| Area | Behaviour |
|---|---|
| **Rules** | Evaluated on a series of candles, not one snapshot. A cross means: previous fast ≤ previous slow, and current fast > current slow |
| **State or event** | "Is above" and "crossed above in the last N candles" are separate choices |
| **Schedule** | Either fixed times, or every N minutes in market hours. Closed days are skipped. No new candle means no new run |
| **Calculation** | Each indicator is calculated once per symbol and candle, then shared |
| **Process** | Scans run outside the trading process. A 500-stock EMA scan took 3.3 s of CPU in our test, against 0.33 s for 50 stocks |
| **Validation** | Rules that can never match are refused, with the reason |
| **Health** | If most symbols return "no data" twice in a row, the owner is told once |
| **Lifecycle** | Watching, Paused, Triggered, Expired, Not working. The state shown is always the state that is running |
| **Restart** | Recover interrupted runs and deduplicate events. Show uncertain sends separately when a provider cannot confirm receipt |

## 5. Screeners

**Stock lists:** NIFTY 50, NIFTY 500, NIFTY Bank, sectors, F&O stocks, holdings, and your own lists.

| Group | Rules |
|---|---|
| **Price** | Day, week, 1/3/6/12-month return; gap; distance from 52-week high and low |
| **Breakout** | Previous day, 20/50-day, weekly and 52-week levels; opening range |
| **Trend** | SMA, EMA, WMA, EMA stack, average slope, ADX, MACD, Supertrend, higher highs |
| **Momentum** | RSI, Stochastic, rate of change, divergence |
| **Volatility** | ATR, ATR %, Bollinger, squeeze, NR7, inside bar |
| **Volume** | Turnover, volume surge, VWAP, OBV, delivery % |
| **Candles** | Engulfing, hammer, doji, strong close |
| **Strength** | Rank against NIFTY and against the sector |
| **Fundamentals** | Revenue and profit growth, ROE, ROCE, P/E, debt, dividend yield, promoter/FII/DII holding and change |
| **Options** | IV, IV rank, OI buildup, short covering, PCR, straddle cost as % of spot |

**Combining rules:** all, any or none; within the last N candles; true for N candles; compare any two values; mix candle
sizes, such as a daily uptrend with a low 15-minute RSI; or score, such as at least 4 of 6.

**Results:** new, continuing and dropped stocks; days on the list; why each matched; small chart; chosen columns; sorting;
export; and one tap to chart, alert or list.

**Proof:** how often the rule matched in the past, and what those stocks did 1, 5 and 20 sessions later against NIFTY.
The page states that this is history, and that using today's index members makes past results look better than they were.

**Ready-made library:** breakout, trend, pullback, investing, my holdings, and options.

A schedule and messages are optional and off by default.

## 6. Alerts

| Type | Examples |
|---|---|
| **Price** | Level, % move today, gap, day high or low, falls 3% from its peak |
| **Technical** | Any suitable screener rule, on any supported candle size |
| **Option or future** | Premium, OI jump, IV, spot near a strike |
| **Combined premium** | Straddle, strangle, spread, condor or custom legs |
| **Position** | Near stop or target, P&L, profit given back, near breakeven, Greeks, one leg doubled, open position with no stop |
| **Strategy** | Started, stopped, failed, near its loss limit |
| **Market** | Index, India VIX, number of rising or falling stocks |
| **Shortlist** | A stock enters or leaves a screener |
| **Events** | Results date, dividend, expiry, material news on a holding |

**Controls:** once, once a day or every time; wait for candle close; cooldown; snooze; expiry date; active hours; quiet
hours; urgent or normal.

### Combined premium

- **Fixed strikes:** always the same contracts.
- **Rolling at-the-money:** the strike follows spot. A strike change restarts the comparison, so the jump between
  contracts never fires an alert.
- Conditions: level, % change since a chosen time, new day high or low, crosses its VWAP, falls from its peak.
- All legs need fresh prices taken close together. Otherwise there is no combined price and nothing fires.
- Quantities and buy/sell direction are part of the calculation for spreads and custom legs.

### Position alerts

- Distance can be in points, % or rupees. The form always says what it measures: spot, option premium, combined premium
  or P&L.
- Stop and target come from the running strategy. For a manual position they come from its stop order if one exists, or
  from a level you type.
- If the stop moves or the position is rolled, the alert follows. If the position closes, the alert ends.
- Partial exits recalculate the P&L and the remaining quantity.

### Expiry

Alerts on a contract end when it expires, with a notice. They never move to another contract unless rolling was chosen.

## 7. Pages

- **Screeners** (new menu item): library, results first, rules as editable chips above the results.
- **Alerts:** Watching and Triggered tabs, and one short form that reads as a sentence.
- **Create alert** is available from charts, holdings, positions, the option chain, strategies and screener rows, already
  filled in.
- **AI:** conversation, drafts to review, and scheduled reports.
- **Settings → Notifications:** destinations, test message, quiet hours, failed deliveries.

No page shows internal field names. Every page works on desktop and phone, in light and dark themes, and has clear
empty, loading, stale and error states. A clickable sample of the main pages is in
`_local/alerts-audit-2512/mockup.html`; it uses made-up prices.

## 8. AI

- Turns a sentence into an alert, screener or report draft, using only rules the engine supports.
- Shows the draft and a preview. Nothing starts until you confirm.
- If one part is unsupported, it names that part and keeps the rest.
- If the instrument, strike, expiry or list is unclear, it asks. It never substitutes a similar one.
- Finds, explains, edits, pauses and resumes saved items by name, with confirmation.
- Writes the morning and closing reports and explains why something triggered.

## 9. Messages

- Telegram, ntfy and in-app.
- One grouped message per run. It gives the name, what happened, current values, data time in IST, and a link.
- Urgent alerts go at once. Normal ones respect quiet hours and can go into a daily digest.
- Failed sends retry, then appear as failed in the app. The same event is not queued twice.
- Simple price alerts can also be copied to Kite as alert-only entries, as a backup if this server is down. Kite alerts
  that place orders are never used.

## 10. Data

| Data | Today | Plan |
|---|---|---|
| **Daily candles** | 543 symbols; 522 have at least 250 candles | Enough for most daily rules. Fill the gaps |
| **Fundamentals** | 530 records; ROE for 491, profit growth for 488, promoter holding for 509 | Expose stored values. Add debt |
| **Intraday candles** | Only 2 symbols have recent stored 5-minute candles | Build live candles for NIFTY 500 and instruments with active alerts |
| **IV, Greeks, PCR, max pain** | The existing five-minute NIFTY archive includes IV and selected Greeks, subject to quote availability | Check solved IV coverage. Full-chain PCR and max pain need separate complete inputs. IV rank needs months of comparable history |
| **Open interest** | The same archive samples OI around ATM and for tracked legs | Keep first valid intraday OI distinct from previous-close OI. Measure gaps before expanding coverage |
| **Stop, target and strategy P&L** | Exists for option strategies | Give alerts read-only access |
| **Results dates and dividends** | Partly stored | Confirm coverage, then choose a source |
| **Delivery %** | Not found in stored tables | Choose and test a source |

A rule appears in the app only when its data is reliable. A new paid source needs separate approval.

## 11. What is moved and removed

- The four screeners and alerts not yet archived are reviewed with you, then recreated correctly or archived.
- Old run and message history is kept, read-only.
- The assistant's saved watches, workflows, runs and notes had no rows on 25 December, so little or nothing should need
  moving. This is checked again before the change.
- Removed after the replacement is proven: canvas editor, duplicate screener forms, the Classic, Rankings and Drafts
  tabs, and the assistant's separate scheduler, history and delivery.
- Deleting any production table is a separate approval, after a backup.

## 12. Build order

| Stage | Work | Done when |
|---|---|---|
| **1. Correct results** | Fix the 11 known faults. Start recording IV and OI | Every rule has a screener test and an alert test where both apply. Closed days send nothing. Pause stops a run |
| **2. One engine** | Shared rules, schedule, history and messages in a separate process. Move the assistant's saved work | One scheduler and one history. A NIFTY 500 scan does not slow order handling |
| **3. New pages and market alerts** | Screeners, Alerts and Settings pages. Stock, BSE, index, option, future and day-change alerts | A phone price alert takes under 15 seconds. Contract expiry is handled |
| **4. Positions and combined premium** | Position, strategy, straddle and multi-leg alerts | Correct through stop changes, partial exits, rolls, strike changes and expiry |
| **5. Full screener** | All candle and fundamental rules, scoring, library, shortlist alerts, past results | Each rule matches hand-checked samples |
| **6. Live scanning and options** | Live NIFTY 500 candles, intraday and options screeners, delivery %, debt | A full market session runs without missing candles |
| **7. AI, reports and events** | Drafting, manage by name, reports, digest, event alerts, Kite copy | AI drafts the right instrument or asks |
| **8. Trial and clean-up** | Run for five market sessions before retiring old parts | No missed, false or duplicate alert in the trial |

IV rank ships in stage 6 but is labelled "building history" until enough data exists.

## 13. Testing, release and going back

- Each rule has fixed examples with known answers, including gaps, missing candles and equal values.
- Schedules are tested for weekends, holidays, special sessions, late starts and restarts.
- Old and new engines run side by side on the same data before the switch. Only one of them sends messages.
- Position alerts are first tested with Practice positions. Checking them needs no real order.
- Each page is checked on desktop and phone.
- Each stage is released separately, with approval, and can be switched back to the previous version. Old parts stay in
  place until stage 8.

## 14. Defaults to confirm

| Choice | Proposed default |
|---|---|
| Straddle | Fixed strikes; rolling is an option |
| "Near stop" distance | Points; % and rupees are options |
| Alert frequency | Once |
| Screener schedule | Only when opened; daily after close is the first scheduled choice |
| Message channel | In-app. Offer Telegram or ntfy only when configured and selected |
| Past-result periods | 1, 5 and 20 sessions |

## 15. Risks

| Risk | How it is handled |
|---|---|
| Scans slow down trading | Separate process, measured before release |
| Late or missing prices cause false alerts | Freshness checks; no data means no alert |
| Free sources for delivery % or results dates break | Test each source first; hide the rule when data is old |
| Past results look too good | State the index-member limit beside the numbers |
| Too many messages | Grouping, once by default, cooldown, digest |
| This server goes down | External watchdog, and optional Kite copies of simple price alerts |
| Size of the change | Eight separate releases, each with its own check and way back |

## 16. Not yet verified

- Minute-candle alerts during a live market session.
- Message delivery while Telegram or ntfy is down.
- Whether the current price feed can carry NIFTY 500 plus all active option legs.
- Sources for delivery %, debt and results dates.

These are checked in the stage that depends on them, before its build starts.

## Approval

| Decision | Name | Date |
|---|---|---|
| Approved with changes for engineering | Codex, delegated by Krishna | 25 Dec 2026 |

### Conditions of approval

1. Stage 1 includes the [AI verification findings](../research/2026-12-25-ai-verification.md). Distinguish observation, publication and retrieval times. Show the actual session in IST. Flag uncertain or revised closes. Do not invent historical membership, weights, corporate-action adjustments or missing candles.
2. Preserve existing fixed-price touch behavior for existing alerts. Explain strict indicator crosses separately. Compare both lines at both times. Use completed bars and show the percentage baseline. Never let a missing observation create a crossover. Document any behavior change to existing definitions before activation.
3. Keep the shared engine limited to research and notifications. Keep private notebooks, journal permissions, live protection and order recovery independent. Reuse existing worker infrastructure first. Measure latency, memory, subscription capacity and storage before increasing recording or adding services. IV and OI collection needs bounded retention and verified coverage.
4. The model may propose a draft using the same supported capabilities as the editor. Recheck ownership, version, scope and every rule on the server. For ambiguity or unsupported conditions, ask or explain the gap. Never activate a partial draft. Confirm any change explicitly. Never give the model broker-write access.
5. Make external delivery and broker-side copies opt-in. A preview must have no side effects. Gate data-dependent features by source quality, cost and a supported fallback. Production writes, broker changes, archiving, deployment and paid services still require separate authorization.
6. Recheck saved objects at migration time, retain history, reconcile overlapping runs and provide rollback. Run five sessions with one sender before removing any old path. Never infer that an empty table today grants permission to delete it later.

The agent review is accepted as a design input. Full chat declined the unsupported NIFTY 500 request in testing, although the isolated helper chose Journal. Neither path produced a usable screener. Stage 7 remains responsible for the full editor integration and named management.

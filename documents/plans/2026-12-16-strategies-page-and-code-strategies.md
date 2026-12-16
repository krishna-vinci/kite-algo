# Strategies page + code strategies: plan (16 Dec 2026)

Owner, 16 Dec: "strategies page is stupid, I can't even manage active strategies." Agreed order for code strategies:
CNC code strategy live → intraday loop → backtest + editor.

## What is wrong today (seen at 1440 px, 16 Dec)

1. **No way to act from the list.** Every row only opens the detail page. No pause, exit, approve or archive there.
2. **"Needs you" is noise.** 10 rows, all finished test trades, with raw text such as
   `{'rejection_reason': 'HOSTED_ATTEMPT_STOPPED', ...}` or `Run opt_run_… is entered`. Nothing in it needs the owner.
3. **No archive / delete.** 33 strategies, most of them dead tests, all on one long page.
4. **"Holds" is wrong for closed trades.** Flat strategies show `65 NIFTY26D2225800CE`; results say "Not known".
5. **One-off trades look like daily jobs.** The live condor says "Scheduled. Next run tomorrow, 10:00 am".
6. **Detail page hides what matters.** No exit rules, no distance to each trigger, no trailing state, no time-exit
   countdown, no way to edit a rule. Raw ids (`Run opt_run_3dc2…`). The only exit is the generic "Sell everything".
7. **Options trades and code strategies are mixed** with no type marker.

## The page we want

### A. List page (`/strategies`): a control room

- **Summary strip:** P&L today and total for strategies, money in use, open positions, approvals waiting
  (approve inline), anything broken.
- **Tabs:** `Active` (holding or running; default) · `Scheduled` · `Paused` · `Done` (closed one-off trades,
  finished) · `Archived`. Filters: Real / Practice, Options trade / Code.
- **Row:** name · type chip (Options trade / Code) · mode · plain state (Holding, Waiting for approval, Exiting,
  Running, Error) · P&L today and total · what it holds, in short form ("Iron condor 25500–26100, 1 lot") ·
  **nearest exit** ("Range break 31 pts away", "Target at ₹1,903, now ₹208") · last event in plain words.
- **Row actions, no page change:** Approve / Reject · Exit now (confirm) · Pause / Resume · Archive (only when
  flat) · ⋯ more. Bulk select: Archive, Pause.
- **"Needs you" only when there is a real action:** an approval, an exit that is stuck, an order with an unknown
  outcome, a position the app can't account for, a failed run *with an open position*. Everything else goes to
  `Done` with a readable outcome ("Closed by target, +₹331").
- Error text is always translated to a sentence; the raw code stays in a "details" fold.

### B. Detail page (`/strategies/[id]`)

- **Header:** name, state, P&L today and total, actions: Exit now · Pause/Resume · Edit exits · Run now (code) ·
  Archive.
- **Position panel (options):** legs with live price and P&L, a small payoff chart with spot marked, and an
  **exit rules card**: each rule with its level, the live value and the distance (range lower/upper, premium
  stop, target, max loss, trailing with best and stop level, time exit countdown). Edit in place, with a
  review before saving.
- **Timeline:** one feed of what happened (approved, orders sent, fills, rule fired, exit done, errors) in plain
  words; order ids folded away.
- **Code strategies:** Code tab (editor with highlighting, versions with diff, "Test on practice"), Parameters,
  Schedule, live log tail.
- **Money tab:** allocation, limits, P&L per day chart, charges.
- **Advanced:** authorization mode, grants, raw ids, reconciliation.
- One-off option trades show "Managed until 22 Dec expiry. Closes by its rules." instead of a daily next run.

### B2. P&L dock (bottom bar on every page)

Owner, 16 Dec: the dock lists legs; it must list strategies, with an edit button.

- **Collapsed bar:** P&L today (all) · number of active strategies · working orders · anything needing action.
- **Open dock:** one row per active strategy, not per leg: name, type chip, mode, P&L today and total, nearest
  exit and its distance, state. Legs only when a row is expanded.
- **Row buttons:** **Edit** (opens a side sheet: exit rules, time exit, max loss, pause/resume; review before
  saving) · **Exit now** (confirm) · open the strategy.
- Positions that belong to no strategy (manual trades in Kite) show in one "Not from a strategy" row.

### B3. Journal: fully automatic, one trade = one strategy run

Owner, 16 Dec: journaling is totally automated; build it with the strategies work, they are linked.

Seen on /journal, 16 Dec: trades are per LEG (the condor is 4 open "trades"); win rate shows "0.6%"; 12 "open"
trades include today's closed spreads and September test runs; /journal/episodes does not load.

- **Unit:** one journal trade per strategy run (an options structure is one trade; a code strategy's position
  episode is one trade). Legs inside it.
- **Written by the app, no typing needed:** entry time and why (strategy, params, approval), exit time and why
  (which rule fired, its level and the live value), P&L before and after charges, max gain and max drawdown during
  the trade, holding time, index move during the trade, slippage vs planned prices, incidents (refusals,
  retries, repairs). Owner notes stay optional.
- **Auto tags:** strategy type, exit reason (target / stop / trailing / range / time / owner / cap), mode, underlying.
- **Daily review written by the app** after 15:30: trades, P&L, exit reasons, mistakes the app saw (slow entry
  leg, refused orders, manual repairs), open positions carried overnight.
- **Same numbers everywhere:** the strategies page, the dock and the journal read one P&L source per run.
- **Open = actually open.** A run is closed when the broker and the run say flat; stale test runs are archived.
- Analytics by strategy and by exit reason; win rate and expectancy computed on strategy trades.

### B4. Journal backend work (from the audit, documents/research/journal-audit-2026-12-16.md)

1. (L) Audited fill reassignment is authoritative everywhere: option accounting, strategy books, journal replay
   (today's hand repair of run C only fixed the option ledger; the journal still books that fill to run B).
2. (L) Journal trade = one option run / one code position episode, flat-to-flat; reconcile with broker; cancelled
   or stale episodes are not "open"; archive old tests.
3. (L) One shared per-trade P&L (gross, charges, net, realized/unrealized) for Journal, Strategies and dock; persist
   the trigger evidence (rule, level, value) and trade extrema (max gain, drawdown, index at entry/exit).
4. (M) Day API `GET /api/journal/v3/day` (summary, trades, incidents, review); analytics by strategy and exit reason;
   fix analytics 500 (`source:live-projector` passed as UUID), win rate shown as 0.6% (fraction), episodes route 404
   and detail page reading async params as an object.
5. (M) Daily review job after 15:30 per environment, with late-fill refresh.
6. (P0, separate) Owner Exit must close the whole structure in one action (hedges waited 1m43s for a second POST).

### B5. Analytics are per strategy (owner, 16 Dec)

Everything is tracked per strategy, not as one global account view.
- Each strategy's detail page has a **Performance** tab: trades, win rate, expectancy, average win / loss, profit
  factor, max drawdown, equity curve (per trade and per day), results by exit reason, average holding time,
  slippage, charges, best / worst trade. Real money and practice are separate.
- The numbers come from the journal trades of that strategy (one trade = one run / position episode), the same
  P&L as the list and the dock.
- The Analytics page becomes a strategy comparison table (one row per strategy with the same metrics, sortable),
  plus filters (mode, type, date range). Account totals are only a footer row.
- Ready-made option trades launched from the builder are many one-off strategies today; group them by template
  ("NIFTY bull call spread", "NIFTY iron condor") so their stats add up. Code strategies group by strategy.

### C. Backend needed (Codex)

1. Archive / unarchive a strategy (refused while it holds anything or has a live job).
2. Overview API: per strategy `type`, `state`, `pnl_today`, `pnl_total`, flat-aware holdings, `nearest_exit`
   (rule, level, live value, distance), human `outcome` for finished runs, `needs_action` reason codes.
3. Edit exit rules of an open option run (validated, audited; same rules the builder uses).
4. "Exit now" for one strategy's option run from the list (existing owner exit route, wired).
5. Error message mapper: reason code → sentence, shared by API and UI.
6. Builder one-off trades: schedule label "manages until expiry" (keep the daily expiry management run).
7. Fix: flat runs showing holdings; run B `opt_run_c9456985…` stuck `entered` after the 16 Dec duplicate repair.

## Order of work

| Step | What | Who | When |
|---|---|---|---|
| 0 | Mock: strategies list, detail, P&L dock, journal day view (artifact) | Sonnet, Claude reviews | 16 Dec, now |
| 0b | Journal audit, read-only: per-leg vs per-run, open/closed truth, win rate, episodes page error | sol62 read-only | 16 Dec, now |
| 0c | Full suite once, 12 MIS phase-2a failures, tidy run B | Claude + sol62 | after 15:30 today |
| 1 | Backend: C1-C7 + journal per-run model, auto exit reasons, daily review | sol62 | 17-18 Dec |
| 2 | Build strategies page, dock, journal from the approved mock | Sonnet | 17-19 Dec |
| 3 | CNC code strategy: real round trip ALREADY proven by nifty-trend-live (8-10 Dec, real BUY/SELL NIFTYBEES, attribution + reconcile clean; documents/research/cnc-readiness-2026-12-16.md). Left: one approval-based run (approve within 120 s) and a ~₹5,000 size | sol62 + Claude live test | 19 Dec |
| 4 | Intraday loop for code strategies + one live run | sol62 | next week |
| 5 | Backtest on past candles + better editor | sol62 + Sonnet | after 4 |

Release after each step, on the owner's OK.

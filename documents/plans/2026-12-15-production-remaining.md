# What is left before production (15 Dec 2026)

Account XJJ446. Small real-money tests use 1 lot, out of the money (OTM) options. Every new real-money test needs the owner's OK.

## Proven with real money (15 Dec)

| Check | Result |
|---|---|
| Owner Exit (close the whole trade from the app) | pass, −₹117 |
| Index stop | fired in 926 ms, −₹510 |
| Kill switch | live side complete |
| Time exit | fired 13:28:00, legs closed in 2 s, −₹172 |
| Premium % stop after an app restart with the position open | fired 15:09:51 at −8.2%, order out in 0.15 s, −₹192 |
| Short legs never sent once their hedge is gone | fixed (b594399); old stuck steps cleared |
| Live P&L counts closed legs during a staged exit | fixed (exits v2) |

Evidence: `documents/research/live-test-evidence-2026-12-15.jsonl`.

## Still left

### A. Real-money exit tests (16 Dec morning, about 1 hour)
1. **Premium target.** Bull call spread, target 5–10% of max profit, time exit 30 min out. Pass: the target fires and closes the whole trade.
2. **Trailing stop.** Start at 5%, give back 3%. Pass: the trail arms, follows the best value, and closes on the give-back.
3. **Max loss ₹ cap.** Cap set to ₹150 with every other rule far away. Pass: the cap closes the trade.
4. **Neutral range (both sides).** Iron fly or iron condor, index range ±0.3%. Pass: whichever side breaks closes the trade, short legs first.

### B. Failure tests
5. **Network drop with a position open.** Block the app's route to Kite for 60 s with an iptables rule on the host, so other services are not touched. Pass: no duplicate orders; protection resumes and logs a gap; any trigger that came due fires after reconnect.
6. **Kite token expiry mid-session.** Check what the app does once the access token stops working. Pass: readiness turns red and an alert goes out; no silent failures.
7. **Rollback drill.** Re-tag the previous images, bring them up, check health, roll forward again. Record the timing.

### C. Ops alerts to the phone
8. Uptime Kuma (.228) monitors: kite-app health, `/api/platform/readiness` not green, market feed lag over 30 s, protection loop stalled (no metric observation for over 60 s while a run is open), Kite login missing at 09:10. Delivered through the owner's chosen channel (Telegram/ntfy).
9. Daily reconcile after 15:30 (`scripts/daily_reconcile.py`), run by cron. It alerts on any mismatch between the app and Kite.

### D. Code and tests
10. Run the full test suite once and fix real failures.
11. Fix the 12 failing intraday (MIS) phase-2a tests (`tests/integration/test_hosted_live_phase2a_routes_postgres.py`). They fail on the old code too.
12. Import the 2027 NSE holiday calendar. Readiness warns that the current calendar ends on 2026-12-31.
13. Scripts that watch a run must re-login every 15 min, because the app's sign-in token expires after 15 min. Option: a long-lived read-only token for watchers.

### E. First investing (CNC) strategy
14. One CNC strategy, small real orders: schedule → approve → fill → holdings show in the portfolio → daily reconcile clean.

## Order
A (16 Dec, 09:30–10:30) → C → B5–B7 → D → E. Release after each group, on the owner's OK.

## Frontend: charts (discussed this morning, not approved yet)

What exists now: the Market page chart panel shows NIFTY or BANKNIFTY candles. Clicking a stock on the treemap swaps that chart to the stock until you press Esc (`features/market/components/chart-panel.tsx`). The movers and leaders lists have no click.

Proposal:
1. **Click any ticker to open a floating chart.** Every ticker on the Market page (movers, leaders/laggards, treemap, index strip) opens a draggable, resizable chart window. It reuses `LiveCandleChart`, has interval buttons, and closes with Esc. Up to 3 windows at once. The main index chart stays where it is.
2. **NIFTY and BANKNIFTY charts side by side.** Owner, 15 Dec: both index charts show at once, each with its own interval and levels, instead of switching between them. Stacked on mobile.
   - Later idea, not requested: ATM CE / PE / straddle chart per index.
3. **No separate charts page for now.** The floating window covers it. A charts + screener page can come later if the floating windows feel cramped.

Open questions for the owner:
- Candle data: checked. `/api/market/candles?symbol=NFO:NIFTY26D2226000CE&interval=5m&from=..&to=..` returns intraday option candles, so the straddle line is CE close + PE close for each bar, plus the live tick on the last bar. No backend work needed.
- Should the floating windows be remembered across page loads?

### Backend follow-up found while building the straddle chart
- Kite historical candles have no shared rate limiter: each `/api/market/candles` request makes a fresh `CandleIngestion` and calls `kite.historical_data` directly (`backend/market/sources/kite_source.py:279-305`, `backend/broker_api/market/candle_ingestion.py:197-221`). Concurrent callers (Market page charts, screeners, worker passthrough) can exceed Kite's 3 req/s. Add one process-wide limiter for historical calls.
- Option chain returns 404 `OPTION_SESSION_NOT_FOUND` on the first call for an underlying with no session (BANKNIFTY), while it starts one in the background. Consider awaiting `ensure_option_session` in the chain route, as options-snapshot already does (`backend/market/deps.py:35-47`).

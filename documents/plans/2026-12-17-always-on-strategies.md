# Always-on code strategies: every second to every month, self-healing (plan for owner OK, 17 Dec 2026)

## Why
Today a code strategy runs once a day (or on run-now). Exits are already safe all the time (server protection), but a
strategy cannot DECIDE during the day: no automatic intraday entry (e.g. straddle on VIX>14 & RSI 40-60), no adjustments
(roll / shift / re-hedge), no re-entry after a stop, no ORB / VWAP / scalping, and nothing restarts a strategy that crashes.

## What the owner gets
A setup has one **Trigger**:

| Trigger | Example |
|---|---|
| Stream (every tick / second) | ORB breakout, scalping, intraday adjustments |
| Every N seconds / minutes | "check every 30 s" / "every 5 min" |
| Session (open+X to close-Y, NSE or MCX) | VWAP, straddle with adjustments and re-entry |
| At time: daily / weekly / monthly | nifty-trend 09:30, Monday rebalance, month-start SIP |
| On event (later round) | price alert, VIX spike, order filled |

Exits never depend on the strategy process: the server keeps enforcing them.

## Self-healing (must hold for every trigger)
| Failure | Behaviour |
|---|---|
| Strategy code crashes | restart (max 3, backoff), resume from saved state, phone alert after the 3rd |
| App / runner restart, host reboot | session workers come back and continue; no duplicate orders |
| Network / Kite drop | decisions pause, protection keeps running |
| Alive but silent | heartbeat; restart after missed beats; phone alert |
| Many strategies | concurrency and CPU limits set per trigger |
| Missed time after downtime | per-setup choice: skip, or run once to catch up |

## How (building blocks)
1. Supervisor: long-lived session worker per setup; restart policy; heartbeat; `ctx.state` saved in the database.
2. SDK: `every("5m")`, `on_tick(...)`, `ctx.state`; inside one session worker (no new process per slot).
3. UI: Trigger picker on the setup; live status "running since 09:20 · last decision 11:42 · last tick 1 s"; log tail.
4. Watchdog: alert when a session strategy goes silent.

## Proof
- Automated chaos tests in practice mode: 5 triggers x 6 failures (kill child, restart runner, restart app, drop
  network, expire Kite token, stall). Every cell: no duplicate order, state kept, alert sent, exits still enforced.
- Real money, 1 lot each: an intraday straddle with VIX/RSI entry + time exit; NIFTY ORB; (daily and positional
  already proven).

## Order and owners
1. This plan + test matrix (Claude) -> owner OK.
2. Supervisor + SDK (Codex when its quota is back 19 Dec; DeepSeek before that for well-scoped parts).
3. UI (GitHub Sonnet). 4. Chaos tests (DeepSeek). 5. Live proofs (Claude, with owner OK per trade).
Estimate: about a week.

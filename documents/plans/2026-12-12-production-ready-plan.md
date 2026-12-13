# kite-algo: plan to 100% production ready

Written Sat 12 Dec 2026. Owner: Krishna. Account: XJJ446 (single account).
Rule throughout: no real order without the owner's OK; every release needs the owner's yes.

## What "100% production ready" means

All of these must be true, each with evidence (a test, a real-money run, or a drill), not a claim.

1. **Entries are safe.** Margin is checked against Kite before approval or sending. Option shorts are
   never sent before their hedges fill. A refused or half-sent entry never blocks the strategy.
2. **Every exit path works with real money:**
   - Owner Exit;
   - the automatic stop-loss (protection);
   - expiry close;
   - account close;
   - kill switch;
   - restart recovery.
3. **Protection survives the app being down.** Real money takes hedged structures only (enforced by
   `live_refusal`), so the wings cap the worst loss even if the app dies. Naked shorts stay blocked
   until the broker-side backup (Kite ATO alert or resting stop) is proven.
4. **Books always match Kite.**
   - Positions, orders, fills and P&L reconcile with Kite every day.
   - No order stays "unknown" without an alert.
   - Charges match the contract note.
5. **The owner hears about problems:**
   - failed or unknown orders;
   - protection exits;
   - stuck jobs;
   - expired login;
   - a stale price feed;
   - the app being down.
6. **Ops are boring:**
   - a one-command release with backup and rollback;
   - automatic daily Kite login;
   - a tested database restore;
   - a written runbook for incidents.
7. **Supervised live run passes.** 3 trading days, with the investing strategy and 1-lot options both
   live, and zero unexplained mismatches.

## Where we are (13 Dec, Sunday evening)

Building is about 90% done; proof with real money is not. Overall about 75%.

| # | Criterion | Status |
| --- | --- | --- |
| 1 | Entries are safe | Done. Margin checked against Kite; hedge first; proven 11 Dec. |
| 2 | Every exit path works with real money | Built and tested. Automatic stop-loss and strategy exits check Kite positions before every close (133aeca, ba622d6). Real-money proof Mon 14 Dec. |
| 3 | Protection survives the app being down | Kite ATO disaster stop built (one alert per short leg at 3x entry price). OFF until a live alert probe (fire once, overnight, latency) with the owner's OK. |
| 4 | Books match Kite | Daily read-only reconciliation (`scripts/daily_reconcile.py`): PASS 13 Dec. |
| 5 | Owner hears about problems | Most alerts exist. Missing: stale price feed alert; check that each alert reaches ntfy once. |
| 6 | Ops are boring | Done: release script, daily 08:00 login, nightly backup, restore drill (31-50 s), runbook. Missing: Uptime Kuma checks. |
| 7 | Supervised live run | Not started. Tue 15 to Thu 17 Dec. |

Released 13 Dec: dead-job fix (hsj_17d5 closed), idle CPU fix, Kite position cap on protection and
strategy exits, ATO disaster stop (off). Known small gap: a manual Kite close within about a second of
an app close can still double the close; close with the app's Exit or the kill switch.

### Remaining, in order

1. Mon 14: the three real-money tests (Owner Exit, Rs 300 stop, kill switch) using
   `documents/plans/2026-12-14-real-money-test-guide.md`; Claude watches read-only.
2. Mon 14 after 15:30: fix anything found; live ATO alert probe with the owner's OK; turn the backup
   stop on if it behaves.
3. Tue 15 to Thu 17: supervised run (Phase 3); build the stale-feed alert, the alert coverage check
   and Uptime Kuma checks alongside.
4. Fri 18: production ready for the investing strategy plus hedged 1-lot options.

## Phase 0: this weekend (no real money)

Each item: read-only investigation first, then a small fix, then the targeted tests, then a release
after the owner's yes.

| # | Item | Done when |
| --- | --- | --- |
| 0.1 | Re-check the old open gaps from Sept (order updates over WebSocket, "uncertain" step, SDK fill wait); refresh the gap list in `AGENT_MEMORY.md` | Each gap is marked fixed, open (with evidence), or obsolete |
| 0.3 | kite-app idle CPU (13 to 28% on a closed Saturday): find the loop, sleep when the market is closed | Idle CPU under 2% on a weekend |
| 0.4 | market-runtime memory (67 MB after the Dec fix, 110 MB now): leak or normal level | 48 h memory trend recorded; fixed if it grows |
| 0.5 | Kill switch cleanup: paper flatten no longer waits behind live; owner "mark job finished" for a dead job; clear the 4 stale `recovery_required` jobs | Tests plus a read-only check in prod |
| 0.6 | Restart-recovery test that goes all the way to the sent closing orders and the owner alert | New PostgreSQL integration test passes |
| 0.7 | Fix the 3 tests that already fail (`test_owner_flatten_cnc_delivery[partial, lost_reply]`, kill-switch `[True]` in a full-file run) | Green in a full-file run |
| 0.8 | Design: backup stop via Kite ATO alerts (see Phase 2) | Written design; owner decides |
| 0.9 | Release script (see Efficiencies E1) | Used for the next release |

## Phase 1: Monday 14 Dec, real-money tests (owner clicks, Claude watches)

Run the three tests back to back from 09:30, aiming to finish by about 11:30, so fixes ship after 15:30
the same day.

Guide: `documents/plans/2026-12-14-real-money-test-guide.md`.

1. Iron condor entry, then Owner Exit.
2. Tight ₹300 stop to prove the automatic stop-loss exit.
3. Kill switch.

Also on Monday, with the owner's OK: one harmless **simple** Kite alert (no order attached) to learn
what the docs do not say:
- whether an alert fires once;
- whether it survives overnight;
- how fast it triggers.

**Exit:** all three tests pass, evidence is saved under `documents/research/`, and every bug found is
fixed and released.

## Phase 2: Tue 15 to Thu 17 Dec, backup protection and alerts (in parallel with Phase 3)

Not on the critical path: real money is hedged-only, so the backup stop is required only before
naked shorts are allowed. It is built during the supervised run and released after market hours.

1. **Backup stop for option shorts (Kite ATO alert).**
   - After entry, create one ATO alert on the NIFTY index level, wider than the app's own stop.
   - Its basket buys back the shorts only.
   - Every app exit deletes the alert first and confirms it is gone; if it already fired, the exit
     closes only what is left.
   - The alert's fills are attributed to the same run.
   - Paper gets the same flow, simulated.
   - Proven with one real-money test.
   - Fallback if ATO is unsuitable: an SL-limit order resting at Kite. Kite blocks SL-M on options.
2. **Alert coverage check.** Each alert in "What 100% means" item 5 has a test, and the owner receives
   each one once on ntfy.
3. **Feed staleness alert.** No ticks for an open position for more than 60 s in market hours alerts
   the owner.

**Exit:** the backup stop is live on real money, and every alert type has been seen once by the owner.

## Phase 3: supervised live run (Tue 15 to Thu 17 Dec, 3 trading days)

- The investing strategy keeps running.
- One 1-lot option strategy runs with protection and the backup stop.
- Every day at 15:45, Claude runs a read-only reconciliation report:
  - our orders, fills, positions and P&L against Kite's order book, positions and contract note;
  - stuck jobs;
  - unknown orders;
  - alert log.
- Any mismatch is a bug: fix, release, and restart the 3-day count.

**Exit:** 3 consecutive clean days.

## Phase 4: ops hardening (this weekend, no money needed)

1. **Restore drill.** Restore last night's backup into the test PostgreSQL (port 15433) and run the
   reconciliation report on it. Write down how long it takes.
2. **Automatic daily Kite login** after 06:00 IST (the token expires at 06:00), plus after every
   finance-app restart. Alert if it fails.
3. **Uptime Kuma checks:**
   - kite-app health;
   - market-runtime feed freshness;
   - Kite login valid;
   - disk space on the Docker host.
4. **Runbook** (`documents/runbook.md`): what to do when
   - the app is down with open shorts;
   - the Kite login fails;
   - the IP changes;
   - an order is unknown;
   - the kill switch hangs;
   - a rollback is needed.

**Exit:** the drill was done once; all checks are visible in Uptime Kuma; the runbook has been read by
the owner.

## Phase 5: after production basics

1. **Strategy SDK overhaul** (`sdk/python`, 11k lines):
   - simple calls (`buy`, `sell`, `close`, `wait_for_fill`, `position`);
   - one client instead of separate sync and async ones;
   - strategies around 30 lines.
   Design first, owner approves, then build. Existing strategies are migrated and re-proven on paper.
2. Widen gradually: more lots and more strategies, one step at a time, each step a supervised day.

## Efficiencies (proposed)

| # | Efficiency | Why | Effort |
| --- | --- | --- | --- |
| E1 | **One release script** (`scripts/release.sh`): market-clock check, live-state check, database dump plus image tags, fast-forward merge, build, ordered start with health wait, Kite login, smoke checks, push, worktree cleanup | Done by hand twice on 12 Dec; a shell quoting slip skipped a deploy once. Removes errors and about 10 minutes per release | Small |
| E2 | **Market-closed sleep** for every polling loop (order runtime, evaluation, screener, delivery) | kite-app uses 13 to 28% CPU on a closed Saturday | Small |
| E3 | **Dropped (12 Dec).** Tried a 5-minute off-hours order-book poll; it delays seeing an after-hours fill (failed `test_single_order_restarts_and_go_updates`). Saving one Kite call every 15 s off-hours is not worth it. Original idea: **Slower REST order polling.** Now that WebSocket order updates work again (timezone fix), poll `kite.orders()` every 15 to 30 s, and only while we have open orders, instead of every second | Less load on Kite's rate limit and our CPU | Small |
| E4 | **Owner test watcher** script: during a real-money test, it records orders, claims, runs and Kite positions to an evidence file automatically | Monday's tests need no manual evidence gathering | Small |
| E5 | **Daily reconciliation report** (Phase 3) as a scheduled job, not a manual run | Catches mismatches the same day | Medium |
| E6 | **Clean up old worktrees**: 57 under `~/kite-algo-worktrees`, most already merged. Remove the merged ones; list the unmerged ones for the owner | Less disk use and confusion | Small; owner approves the list |
| E7 | **Faster PostgreSQL tests**: build the schema once as a template database and clone it per test file, instead of running migrations each time | The release test run took about 40 minutes | Medium |
| E8 | **Stop `kite-test-postgres` when no tests run** (about 210 MB idle) | Memory | Trivial |
| E9 | **Refresh `AGENT_MEMORY.md`**: compress the Log, rewrite the stale "Open gaps" and "Live test status" sections | Faster, correct start for every agent session | Small |
| E10 | **No Go migration.** The whole stack is under 1 GB on a 15 GB host; moving Python trading logic to Go would duplicate it in two languages for about 200 MB saved | Keep it simple | None |

## Order of work

1. **Sat 12 to Sun 13:** Phase 0 (0.1, 0.3 with E2, E3, E1, 0.5, 0.6, 0.7, E4, E9), Phase 4 (auto-login,
   Uptime Kuma checks, restore drill, runbook), and the 0.8 ATO design.
2. **Mon 14:** Phase 1, with the three tests back to back in the morning. Fixes are released after 15:30.
3. **Tue 15 to Thu 17:** Phase 3, the 3-day supervised run. Phase 2 (ATO backup stop, alert coverage, feed
   staleness) is built alongside and released after hours. The ATO backup is proven on one real run.
4. **Fri 18:** production ready for the investing strategy plus hedged 1-lot options.
5. **After that:** Phase 5 (SDK overhaul), naked shorts (only after the backup stop is proven), more lots.

Risk to the date: a bug found on Monday or during the run restarts the 3-day count, which adds about 1 to 2 days.

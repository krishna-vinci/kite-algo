# Real-money test guide, Monday 14 Dec 2026

You run the tests in the app at http://127.0.0.1:13000. Claude watches read-only (database SELECTs and
Kite positions) and records the evidence. Run one test at a time. Start no new entry after 14:45.

Each test uses one lot of a NIFTY iron condor. The approval screen shows the Kite margin before you
approve: expect roughly ₹35,000 to ₹50,000. Each round trip costs about ₹150 to ₹300 in charges plus the
bid-ask spread.

## Before 09:30

1. Tell Claude "starting". Claude runs `python3 scripts/live_test_watch.py precheck` (read-only). Every
   line must say PASS, except "Options lane open" and "Market data ticking" before the market opens.
2. Open **Settings → Real money** (`/settings?tab=live-trading`). Under "What may trade with real money"
   turn on **Options**. Keep **Delivery** on (your investing strategy needs it).
3. Open the Kite app on your phone as a backup. If the app ever looks stuck for more than 2 minutes,
   tell Claude first. Close in the Kite app only if Claude cannot see progress.
4. Open **Safety** (`/safety`). It should say "Nothing is running".

While the tests run, Claude records evidence every 10 s with `python3 scripts/live_test_watch.py watch`
into `documents/research/live-test-evidence-2026-12-14.jsonl`.

## Test 1: entry and Owner Exit (around 09:45)

1. Open **Options → Ready-made** (`/options/ready-made`).
2. Choose: NIFTY, Iron condor, 1 lot, Expiry **Next week** (22 Dec; not Nearest, which is 15 Dec: the strategy refuses an expiry within 1 trading day, and stale 11 Dec runs used 15 Dec strikes), wing width 2, distance 4 strikes,
   "Closes at a loss of" ₹1,500. Choose **Real money**, then **Confirm, real money**.
3. Open **Strategies → Approvals** (`/strategies/approvals`). Check the margin line against Kite's
   margin. Approve.
4. Open the strategy page. The two hedges (BUY) fill first, then the two shorts (SELL). Wait until it
   shows all 4 legs filled. Check that the Kite app shows the same 4 positions.
5. Wait 5 minutes. On the strategy page, use **Close this options position** and confirm.
6. Expected: the shorts close first, then the hedges. The run shows **Exited**. Kite shows those 4
   symbols at quantity 0.
7. Tell Claude "test 1 done".

This proves: the Kite margin on the approval, hedges before shorts, and Owner Exit (it failed on 11 Dec
with `INSTRUMENT_METADATA_MISSING`; that is now fixed).

## Test 2: automatic stop-loss exit (around 11:00)

1. Same as test 1, steps 1 to 4, but set "Closes at a loss of" to **₹300**. The bid-ask spread alone
   often costs about that, so the stop should fire within minutes.
2. Do not touch it. Watch the strategy page.
3. Expected: the app's protection closes the shorts first, then the hedges, and you get an alert. The
   run shows **Exited**.
4. If nothing fires within 30 minutes, close it with **Close this options position** and tell Claude.
   That is a finding, not a failure to hide.
5. Tell Claude "test 2 done".

This proves: the app's own stop-loss sends real exit orders.

## Test 3: kill switch (around 13:30)

1. Same as test 1, steps 1 to 4 (stop ₹1,500), so there is a real position to close.
2. Open **Safety** (`/safety`). Enter a reason, type `FLATTEN ALL`, confirm.
3. Expected within about a minute:
   - live lanes closed;
   - every running job stopped, including the dead job from 11 Dec (it no longer blocks);
   - the condor closed, shorts first;
   - Kite shows quantity 0.
   Holdings (CNC shares) are not sold: the kill switch closes positions only.
4. The kill switch turns off every real-money lane, including **Delivery**. Afterwards open
   **Settings → Real money** and turn **Delivery** back on, or your investing strategy will not trade
   tomorrow. Leave Options off unless you plan more option trades.
5. Tell Claude "test 3 done".

This proves: the kill switch finishes instead of waiting forever on a dead job.

## If something goes wrong

- Order rejected, or a leg stuck as pending: stop, do not retry, tell Claude. Claude reads the order
  and the claim, then tells you the exact next click.
- Hedge filled but no short after 2 minutes: tell Claude. The new recovery should close the hedge by
  itself; Claude confirms.
- Any doubt about an open position: close it in the Kite app and tell Claude afterwards.

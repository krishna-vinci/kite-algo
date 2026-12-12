# kite-algo runbook

What to do when something goes wrong with real money. Keep it short: act, then tell Claude.
App: http://127.0.0.1:13000. Kite app on the phone is always the last resort.

## First look (any problem)

```bash
python3 scripts/live_test_watch.py precheck
```

This prints PASS/WARN/FAIL lines, plus open option runs, orders in flight and Kite positions.
It is read-only and safe at any time.

## An option position is open and the app is down or stuck

1. The worst loss is capped: real money takes hedged structures only.
2. If the app does not come back within 2 minutes, close in the **Kite app**: buy back the short legs
   first, then sell the hedges.
3. **Before the app comes back, turn on the kill switch or tell Claude.** Until the protection broker cap is
   released (task protcap), the app's automatic stop-loss sizes from its own records: it could send the close again,
   and selling a hedge you already closed would leave a NAKED SHORT. Do not repeat the close in the app.

## An exit or close looks stuck (no progress for 2 minutes)

1. Open **Safety**: it shows orders in flight and orders whose result is unknown.
2. Do not press Exit again and do not place the order yourself while an order is in flight. A second
   order can double the close.
3. Ask Claude to read the order and its claim. If an order's result is unknown, check it in Kite first.

## The kill switch does not finish

- Since 12 Dec, a dead job no longer blocks it (the job counts as stopped once its lease is long
  expired and no order is in flight).
- If it still waits, Safety lists what it waits on. Close the listed positions in Kite and tell Claude.

## Kite login failed (alert "Broker login failing")

- The app logs in by itself at 08:00 IST and retries every 30 s. Trading fails until it works.
- Check your Kite password and TOTP have not changed, then tell Claude. Do not trade until the alert stops.

## The public IP changed

- Kite accepts orders only from the whitelisted static IP; prices still flow, orders are rejected.
- Update the IP in the Kite developer console (allowed once a week) and tell Claude.

## Roll back a release

- Every release keeps a copy in `~/.local/state/codex-orchestrate/kite-algo/rollback-<time>/`, and
  `scripts/release.sh` prints the exact rollback commands at the end.
- Roll back only with no orders in flight, and log in again afterwards: `python3 ~/.kite-login.py`.

## After the kill switch

- It turns off every real-money lane. Turn **Delivery** back on in **Settings → Real money** before the
  next market day, or the investing strategy will not trade.

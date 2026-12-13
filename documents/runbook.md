# kite-algo runbook

What to do when something goes wrong with real money. Keep it short: act, then tell Claude.
App: http://127.0.0.1:13000. Kite app on the phone is always the last resort.

## First look (any problem)

```bash
python3 scripts/live_test_watch.py precheck
```

This prints PASS/WARN/FAIL lines, plus open option runs, orders in flight and Kite positions.
It is read-only and safe at any time.

## Daily reconciliation

Run after the last fills have reached the app, on the same IST day.

```bash
python3 scripts/daily_reconcile.py
```

`--date YYYY-MM-DD` explicitly selects today's IST date. Kite and the app supply current
snapshots, so run it before midnight IST and keep the resulting
`documents/research/reconcile-<date>.json` for review.

- **PASS** (exit 0) means orders, fills and net quantities agree, with no unfinished option
  runs, open claims, unaccounted claim fills or expired leases in active job statuses.
- **MISMATCH** (exit 1) means the JSON has differences, outstanding work or a snapshot error.
  Start with the nonzero counts. Look up the order IDs, trade IDs or claim IDs in Kite and
  the app. An active option run can be expected, so check its environment and status.
- In `positions`, `delta` is the strategy books plus the manual book minus Kite net quantity.
  The manual book comes from recorded unlinked fills and audited adjustments. Settled CNC
  holdings can produce a delta because Kite reports them separately from net positions.

## An option position is open and the app is down or stuck

1. The worst loss is capped: real money takes hedged structures only.
2. If the app does not come back within 2 minutes, close in the **Kite app**: buy back the short legs
   first, then sell the hedges.
3. The app's automatic stop-loss checks Kite positions before every close (released 13 Dec, 133aeca), so it
   sends nothing for a leg you already closed. One small gap remains: if you close in Kite within about a second
   of the app sending its own close, both can go out. So while the app is running, close with the app's Exit
   button or the kill switch, not in the Kite app. Do not repeat the close in the app.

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

## Database restore drill

`kite-db-backup` writes custom-format dumps at 02:30 IST to `/home/krishna/kite-algo-backups/`
with 14-day retention configured. It checks the archive size and table of contents before publishing
the dump and updating `LAST_SUCCESS`. The last successful nightly dump at the 12 Dec 2026 drill
was `kite-20261212-0230.dump`, completed at 02:30:13 IST and about 17 h 56 min old.

Run from the repo root with Alembic installed and the local `postgres:16-alpine` image available.

```bash
# Newest release rollback archive by modification time
scripts/restore_drill.sh

# Latest successful nightly archive
backup_dir="$HOME/kite-algo-backups"
scripts/restore_drill.sh --dump "$backup_dir/$(awk '{print $2}' "$backup_dir/LAST_SUCCESS")"
```

In a worktree, set `RESTORE_DRILL_PYTHON=/home/krishna/kite-algo/.venv/bin/python` if needed.
The script creates `restore_drill_YYYYMMDD` on `127.0.0.1:15433` and drops it on exit.
An existing database with that name makes the drill stop. The client reads the archive from a
read-only mount and skips ownership and privilege replay. Production access is a single read-only
count query. The count check uses production rows timestamped since the archive as an upper bound
on count growth and fails when a table has fewer production rows than restored rows. The monitoring
check runs the four SQL queries from `live_test_watch.py` against scratch.

Measured on 12 Dec 2026. The rollback archive came from `rollback-20261212-201916/prod.dump`.

| Step | Release rollback | Nightly |
| --- | ---: | ---: |
| Read archive metadata | 0.428 s | 0.414 s |
| Create scratch database | 0.641 s | 0.692 s |
| Restore with `pg_restore` | **31.534 s** | **50.435 s** |
| Verify Alembic | 1.361 s | 1.814 s |
| Count scratch rows | 0.531 s | 1.274 s |
| Count production rows | 0.150 s | 0.141 s |
| Compare counts | 0.004 s | 0.004 s |
| Run monitoring queries | 0.609 s | 2.213 s |
| Drop scratch database | 0.876 s | 3.651 s |

Both archives restored at repo head `20261210_000071`. Both matched all five production counts
exactly at 20:25 and 20:26 IST respectively.

| Table | Rows in each restore and production |
| --- | ---: |
| `strategy_jobs` | 97 |
| `option_run_states` | 5 |
| `kite_write_claims` | 27 |
| `order_trade_fills` | 105 |
| `strategy_position_projection` | 2 |

All four monitoring queries ran successfully on both restores, and both scratch databases were dropped.

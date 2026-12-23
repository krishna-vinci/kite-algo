# Strategy Ideas API

An idea is an owner-named strategy. Its setups retain their existing hosted strategy IDs and labels. An option run or code position episode is one trade. Existing setup, job, run, and journal endpoints retain their IDs.

All routes use the signed-in owner. Writes require the same-origin checks used by the hosted strategy API. Monetary amounts are INR. Win rates are fractions from 0 to 1. Null denotes unavailable data. Dates and timestamps use ISO 8601. Entry clock times use IST.

## List ideas

`GET /api/strategy-ideas?status=active`

Status accepts `active` (default), `archived`, or `all`. `structure` optionally filters by builder structure key. Results are ordered by most recent launch first, with name as a tie breaker. Each setup contributes its configured execution mode.

```json
{
  "items": [
    {
      "id": "si_01",
      "name": "Bull Call Spread",
      "kind": "options",
      "structure": "bull_call_spread",
      "notes": null,
      "status": "active",
      "created_at": "2026-12-17T04:00:00Z",
      "updated_at": "2026-12-17T04:00:00Z",
      "setup_count": 2,
      "open_run_count": 1,
      "books": [
        {"mode":"paper","setup_count":2,"open_run_count":1,"state":"open","pnl_today":412.5,
         "pnl_at_start":1337.75,"pnl_total":1750.25,"as_of":"2026-12-17T04:01:00Z"}
      ],
      "pnl_today": 412.5,
      "pnl_total": 1750.25,
      "win_rate": 0.6,
      "state": "open"
    }
  ]
}
```

States are `open`, `waiting`, `paused`, `idle`, and `archived`. The two P&L rollups use journal-backed gross P&L, including marked open runs when available. Win rate uses finalized trades with known net P&L.

Use `books` on the list and detail pages. Each entry contains only setups in that execution mode. `pnl_at_start` is cumulative gross P&L at the start of the IST day. Adding `pnl_today` gives `pnl_total`. Unknown inputs propagate as null. For open trades, `as_of` is the oldest contributing mark and is null if one is missing.

An idea with mixed or unclassified setups has null top-level P&L, win rate and detail `performance`. Group its `compare` rows by matching each `setup_id` to its setup mode. A strategy without setups has an empty `books` list and no monetary rollup. Each detail setup reports gross `pnl_today`, `pnl_total` and `as_of` alongside its closed-trade net results.

## Create, rename, archive, and merge

`POST /api/strategy-ideas` returns 201 and an idea row.

```json
{"name":"Bull Call Spread","kind":"options","structure":"bull_call_spread","notes":null}
```

Code ideas use `"kind":"code"` and omit `structure`. Names are unique within an owner. A duplicate returns 409.

`PATCH /api/strategy-ideas/{idea_id}` returns the updated idea row. Fields are optional, with explicit null permitted for `notes` only.

```json
{"name":"Directional Call Spread","status":"archived","notes":"Review after December expiry"}
```

Use `"status":"active"` to restore an idea. Archiving changes idea visibility and blocks builder launches under that idea. Existing schedules and open-run protection continue. Pause a setup through its schedule endpoint.

`POST /api/strategy-ideas/{target_idea_id}/merge` moves the source's setups to an active target of the same kind and compatible structure. The source is archived and retains its ID. The returned idea row is the target.

```json
{"source_idea_id":"si_02"}
```

Unknown or other-owner IDs return 404. Incompatible ideas and an archived target return 409.

## Idea detail and comparison

`GET /api/strategy-ideas/{idea_id}` returns the same idea row, a setup list, a performance strip, and comparison rows. `performance` uses the journal v3 performance metrics shape for finalized trades, including equity and exit breakdowns. `compare` uses the same metrics per setup. Unknown setup fields are null. `open_run` is the most recent open trade when a setup has multiple open trades.

```json
{
  "idea": {
    "id":"si_01","name":"Bull Call Spread","kind":"options","structure":"bull_call_spread",
    "notes":null,"status":"active","created_at":"2026-12-17T04:00:00Z","updated_at":"2026-12-17T04:00:00Z",
    "books":[{"mode":"paper","setup_count":1,"open_run_count":1,"state":"open","pnl_today":412.5,
              "pnl_at_start":1337.75,"pnl_total":1750.25,"as_of":"2026-12-17T04:01:00Z"}],
    "setup_count":1,"open_run_count":1,"pnl_today":412.5,"pnl_total":1750.25,"win_rate":1.0,"state":"open"
  },
  "setups": [
    {
      "id":"hs_01","label":"NIFTY · 09:20 · time exit 15:10","underlying":"NIFTY",
      "entry":{"kind":"time","at":"09:20"},"exits":{"time_exit":"15:10"},"lots":1,"mode":"paper",
      "pnl_today":412.5,"pnl_total":1750.25,"as_of":"2026-12-17T04:01:00Z",
      "trades":1,"win_rate":1.0,"net":120.0,"state":"open",
      "open_run":{"id":"jt_02","option_run_id":"or_02","opened_at":"2026-12-17T03:50:00Z","net":36.5},
      "next_run_at":null
    }
  ],
  "performance": {
    "trades":1,"wins":1,"win_rate":1.0,"gross":135.0,"charges":15.0,"net":120.0,"expectancy":120.0,
    "avg_win":120.0,"avg_loss":null,"profit_factor":null,"max_drawdown":0.0,"avg_holding_seconds":3600,
    "slippage":null,"by_exit_reason":{"time":{"trades":1,"wins":1,"net":120.0}},
    "best_trade":{"trade_id":"jt_01","net":120.0},"worst_trade":{"trade_id":"jt_01","net":120.0},
    "equity_curve":{
      "per_trade":[{"trade_id":"jt_01","at":"2026-12-16T04:50:00Z","net":120.0,"equity":120.0}],
      "per_day":[{"date":"2026-12-16","net":120.0,"equity":120.0}]
    }
  },
  "compare": [
    {
      "setup_id":"hs_01","trades":1,"wins":1,"win_rate":1.0,"net":120.0,"expectancy":120.0,"max_drawdown":0.0,
      "equity_curve":{
        "per_trade":[{"trade_id":"jt_01","at":"2026-12-16T04:50:00Z","net":120.0,"equity":120.0}],
        "per_day":[{"date":"2026-12-16","net":120.0,"equity":120.0}]
      }
    }
  ]
}
```

Mode is `paper` or `live` for builder setups. Entry is `{"kind":"one_off"}`, `{"kind":"time","at":"09:20"}`, or a schedule description for automated code setups. Use the setup ID with existing overview, schedule, and option-run endpoints. Use the journal trade ID for the run drawer.

## Builder setup match

Continue previewing via `POST /api/options/ready-made/preview`. After selecting an existing idea, call `POST /api/strategy-ideas/{idea_id}/setup-match` with the intended entry, account, mode, and ready-made trade params.

```json
{
  "execution_mode":"paper","account_scope":"kite:paper","entry":{"kind":"one_off"},
  "params":{
    "structure":"bull_call_spread","underlying":"NIFTY","expiry":"2026-12-29","lots":1,
    "legs":[
      {"option_type":"CE","side":"BUY","strike":25900,"lots":1,"expiry":"2026-12-29"},
      {"option_type":"CE","side":"SELL","strike":26000,"lots":1,"expiry":"2026-12-29"}
    ],
    "exits":{"time_exit":"15:10"},"tag":"plan"
  }
}
```

```json
{"setup":{"id":"hs_01","label":"NIFTY · time exit 15:10"},"suggested_label":"NIFTY · time exit 15:10"}
```

If there's no match, `setup` is null and `suggested_label` describes the differences. A match uses setup configuration, including structure, underlying, entry, exits, size, mode, and account. Strikes, explicit expiry dates, and journal tags belong to the run. Existing legacy setups may be ineligible for reuse.

## Builder launch

`POST /api/strategy-ideas/launch` returns 201. Pass the same `execution_mode`, `account_scope`, `entry`, and `params` used for setup matching. Pass exactly one of `idea_id` or `new_idea_name`. Supply a positive `allocation_inr` and generate an `idempotency_key` of 1–100 characters per confirmed launch.

Frontend sequence:

1. Call `POST /api/options/ready-made/preview` with `params` to preview the trade and risk policy.
2. When an existing idea is selected, call `POST /api/strategy-ideas/{idea_id}/setup-match` with `execution_mode`, `account_scope`, `entry`, and `params`. Show `setup` as Reuse and `suggested_label` as the New setup name.
3. Call `POST /api/strategy-ideas/launch`. If the user selects Reuse, send `setup_id` from the match and omit `setup_label`. If the user selects New setup, omit `setup_id` and optionally send `setup_label` (default: the generated label that describes what differs). Set practice cash through the existing practice funds flow.
4. On 201, a one-off launch returns `job_id` (poll `GET /api/strategies/{setup_id}/jobs/{job_id}`); a daily time launch returns `job_id:null` and `next_run_at`. After a timeout, retry with the identical body and `idempotency_key`.

The launch endpoint owns hosted creation, versioning, authorization, allocation, scheduling, and queueing. A reused `setup_id` queues a new job/run on the same hosted strategy and setup ID, never a new hosted strategy. A `setup_id` not in `idea_id` returns 404; one that no longer matches the preview profile or is blocked returns 409. A new setup is created only when `setup_id` is omitted.

Reuse an existing setup:

```json
{
  "idea_id":"si_01","setup_id":"hs_01","idempotency_key":"launch-85b36a","allocation_inr":15000,
  "execution_mode":"paper","account_scope":"kite:paper","entry":{"kind":"one_off"},
  "params":{
    "structure":"bull_call_spread","underlying":"NIFTY","expiry":"2026-12-29","lots":1,
    "legs":[
      {"option_type":"CE","side":"BUY","strike":25900,"lots":1,"expiry":"2026-12-29"},
      {"option_type":"CE","side":"SELL","strike":26000,"lots":1,"expiry":"2026-12-29"}
    ],
    "exits":{"time_exit":"15:10"},"tag":"plan"
  }
}
```

Create a new idea and setup (use `idea_id` instead of `new_idea_name` to add a setup to an existing idea):

```json
{
  "new_idea_name":"Directional Call Spread","idempotency_key":"launch-464c0b","allocation_inr":15000,
  "execution_mode":"paper","account_scope":"kite:paper","entry":{"kind":"one_off"},
  "params":{
    "structure":"bull_call_spread","underlying":"NIFTY","expiry":"2026-12-29","lots":1,
    "exits":{"time_exit":"14:30"},"tag":"plan"
  }
}
```

Omit `setup_label` to use the generated label. Pass `{"kind":"time","at":"09:20"}` for a scheduled builder setup. Its launch saves the daily schedule and returns the next occurrence with `job_id:null`. Indicator evaluation belongs to hosted code and continues using its configured schedule.

One-off launches queue one entry job and create no schedule. Reusing a flat legacy setup disables its old 10:00 management schedule while retaining its ID and history. For open one-off runs with `exit_before_cutoff`, protection starts the staged exit at 10:00 IST on the last verified trading day before expiry, or during the verified session on expiry day if needed. It waits for proof that the short legs are closed before releasing hedges. The exit reason is `expiry`.

```json
{"idea_id":"si_01","setup_id":"hs_01","setup_label":"NIFTY · time exit 15:10","job_id":"hsj_01","next_run_at":null,"idempotent":false}
```

Use `setup_id` to open the setup, and `GET /api/strategies/{setup_id}/jobs/{job_id}` to show the queued evaluation. The run record becomes available after the evaluation submits an admitted entry. Live entry still requires owner approval. Reuse requires a known, flat book and matching setup configuration. A later confirmed entry on the same setup uses a fresh idempotency key.

Keep the body and `idempotency_key` for retries after a timeout. An identical retry returns the same setup and job or schedule decision with `idempotent:true`. A changed payload with the same key, mismatched setup, or blocked setup returns 409. Invalid parameters return 422.

## Journal, performance, and analytics

`GET /api/journal/v3/day?date=2026-12-17&environment=paper` adds these fields to every trade. Group day trades in the UI by `idea_id`, falling back to the setup ID for unlinked setups.

```json
{"id":"jt_02","strategy_id":"hs_01","idea_id":"si_01","idea_name":"Bull Call Spread","setup_label":"NIFTY · time exit 15:10"}
```

`GET /api/strategies/si_01/performance?environment=paper&from=2026-12-01&to=2026-12-17` supports an idea ID and aggregates its setups in the requested environment. It returns the existing performance shape shown below in abbreviated form. Setup-ID requests keep their existing behavior.

```json
{"strategy_id":"si_01","environment":"paper","from":"2026-12-01","to":"2026-12-17","metrics":{"trades":1,"net":120.0}}
```

`GET /api/analytics/strategies?environment=paper&from=2026-12-01&to=2026-12-17&group=idea` groups the same finalized trades by idea. Unlinked setups retain their own row. The response below abbreviates each metrics object.

```json
{
  "group":"idea","environment":"paper","from":"2026-12-01","to":"2026-12-17",
  "rows":[{"key":"si_01","name":"Bull Call Spread","strategy_type":"options","strategy_ids":["hs_01"],"metrics":{"trades":1,"net":120.0}}],
  "account_total":{"trades":1,"net":120.0}
}
```

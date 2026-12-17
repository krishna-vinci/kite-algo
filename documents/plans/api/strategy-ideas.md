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
      "pnl_today": 412.5,
      "pnl_total": 1750.25,
      "win_rate": 0.6,
      "state": "open"
    }
  ]
}
```

States are `open`, `waiting`, `paused`, `idle`, and `archived`. The two P&L rollups use journal-backed gross P&L, including marked open runs when available. Win rate uses finalized trades with known net P&L.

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
    "setup_count":1,"open_run_count":1,"pnl_today":412.5,"pnl_total":1750.25,"win_rate":1.0,"state":"open"
  },
  "setups": [
    {
      "id":"hs_01","label":"NIFTY · 09:20 · time exit 15:10","underlying":"NIFTY",
      "entry":{"kind":"time","at":"09:20"},"exits":{"time_exit":"15:10"},"lots":1,"mode":"paper",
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
  "execution_mode":"paper","account_scope":"paper:default","entry":{"kind":"one_off"},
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

`POST /api/strategy-ideas/launch` accepts the match request fields plus an idea selection, an optional setup selection or new setup label, the admission allocation, and a client idempotency key. Set practice account funds using the existing practice funds flow before launching. The backend queues one finite evaluation for a one-off and owns approval and execution. Live entry still requires owner approval.

Reuse an existing setup:

```json
{
  "idea_id":"si_01","setup_id":"hs_01","idempotency_key":"launch-85b36a","allocation_inr":15000,
  "execution_mode":"paper","account_scope":"paper:default","entry":{"kind":"one_off"},
  "params":{
    "structure":"bull_call_spread","underlying":"NIFTY","expiry":"2026-12-29","lots":1,
    "exits":{"time_exit":"15:10"},"tag":"plan"
  }
}
```

Create a new idea and setup (use `idea_id` instead of `new_idea_name` to add a setup to an existing idea):

```json
{
  "new_idea_name":"Directional Call Spread","idempotency_key":"launch-464c0b","allocation_inr":15000,
  "execution_mode":"paper","account_scope":"paper:default","entry":{"kind":"one_off"},
  "params":{
    "structure":"bull_call_spread","underlying":"NIFTY","expiry":"2026-12-29","lots":1,
    "exits":{"time_exit":"14:30"},"tag":"plan"
  }
}
```

Omit `setup_label` to use the generated label. Pass `{"kind":"time","at":"09:20"}` for a scheduled builder setup. Its launch saves the schedule and returns the next occurrence with `job_id:null`. Indicator evaluation belongs to hosted code and continues using its configured schedule. One-off setup launches create no schedule. Their open option runs use protection's staged expiry exit with reason `expiry`. Reuse requires matching configuration and a setup eligible for a new entry.

```json
{"idea_id":"si_01","setup_id":"hs_01","setup_label":"NIFTY · time exit 15:10","job_id":"hsj_01","next_run_at":null,"idempotent":false}
```

The run record becomes available after the evaluation submits an admitted entry. A retry with the same key and payload returns the same setup and queued job. A changed payload with the same key, mismatched setup, or blocked setup returns 409. Invalid parameters return 422.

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

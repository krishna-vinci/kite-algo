# Strategies v2 API

These owner routes use the existing app session and same-origin checks on writes. Amounts are gross INR. Timestamps are ISO 8601. Execution modes are `live`, `paper` and `dry_run`; the mock's Real money and Practice filters map to `live` and the two practice modes. The existing `GET /api/platform/strategies` and `GET /api/strategies` retain their response shapes.

## GET /api/strategies/overview

No body or query parameters. The response contains every hosted strategy owned by the caller, including archived rows.

```json
{
  "strategies": [
    {
      "strategy_id": "hs_123",
      "name": "NIFTY iron condor 25500/25600/26000/26100",
      "type": "options_trade",
      "template_key": "nifty_iron_condor",
      "mode": "live",
      "tab": "active",
      "state": "holding",
      "state_text": "The strategy is holding open positions.",
      "needs_action": null,
      "holds_text": "Iron condor 25500–26100, 1 lot",
      "holdings": [
        {"symbol": "NIFTY26D2225500PE", "exchange": "NFO", "product": "NRML", "quantity": 65, "average_price": 14.3, "live_price": 13.8, "pnl": -32.5, "run_id": "opt_run_123", "strike": 25500, "option_type": "PE", "expiry": "2026-12-22", "lot_size": 65}
      ],
      "pnl": {"today": 208, "total": 208, "realized": 0, "unrealized": 208, "as_of": "2026-12-16T06:01:00Z"},
      "nearest_exit": {"rule": "index_lower_boundary", "label": "Range lower", "level": 25733, "live_value": 25778, "distance": 45, "distance_text": "45 pts away", "unit": "index", "operator": "lte", "activation": null, "giveback": null, "best": null, "armed": null},
      "next_run_text": "Managed until 22 Dec expiry. Closes by its rules.",
      "outcome_text": null,
      "last_event_text": "The option trade entered. All legs are filled.",
      "raw_error": null,
      "pending_approval": null,
      "schedule_enabled": true,
      "archived_at": null,
      "option_run_id": "opt_run_123",
      "has_active_job": false,
      "option_spot": 25778
    }
  ]
}
```

| Mock element | Fields |
| --- | --- |
| Tabs and both filters | `tab`, `mode`, `type`. Tabs are `active`, `scheduled`, `paused`, `done`, `archived`. |
| Strategy name, detail link, type and mode chips | `strategy_id`, `name`, `type` (`options_trade` or `code`), `mode`. `template_key` groups builder templates for performance views and is null for code. |
| State and last event | `state`, `state_text`, `last_event_text`, `next_run_text`. States are `holding`, `entering`, `exiting`, `waiting_approval`, `running`, `scheduled`, `paused`, `done`, `error`. |
| Done row and technical-details fold | `outcome_text`, `raw_error`. |
| Needs action and inline approval | `needs_action` is null or e.g. `{"code":"APPROVAL_WAITING","text":"This trade is waiting for your approval."}`. Other codes are `EXIT_STUCK`, `ORDER_OUTCOME_UNKNOWN`, `POSITION_UNACCOUNTED`, `FAILED_WITH_OPEN_POSITION`. `pending_approval` is null or e.g. `{"request_id":"req_123","summary":"NIFTY bull call spread","max_loss_inr":3120}`. Maximum loss may be null. |
| P&L cells, detail header and strip | `pnl.today` and `pnl.total`. Components may be null when accounting or marks are unavailable. Sum the relevant mode's known rows for the strip. Count rows with holdings, pending approvals and action flags for the other badges. |
| Truth rules (flat runs) | A run is flat when its status is exited/settled, or (live) a fresh broker reconciliation shows its contract not open and the ledger is residue. Flat rows: `tab` and `state` `done`, `holdings` `[]`, `nearest_exit` null, `needs_action` null. A ledger leftover with a flat broker adds `incident` `{"code":"LEDGER_RESIDUE","text":...}` for the journal, never an error. `needs_action` is only for broker exposure the app cannot attribute, a waiting approval, a stuck or unknown exit, or a failed run that still holds something. A stored `exiting` run that is flat reads done. "Run missed" notes are dropped for one-off builder trades. An overdue clock exit is never the nearest exit. `outcome_text` is short, e.g. `Target +₹331`. |
| Holds line, dock expansion and detail position table | `holds_text` (empty when flat), `holdings` (empty when flat). Quantity is signed. Prices and P&L may be null. Option leg `run_id` identifies its run. Code holdings have null `run_id`. The payoff chart uses the option leg's `strike`, `option_type`, `expiry`, `quantity`, `average_price` and the row's `option_spot`. Contract metadata may be null on older runs. |
| Nearest exit cell in the list and dock | `nearest_exit.label`, `level`, `live_value`, `distance_text`. Null when no rule has a current observed value. Exit distances use the persisted protection snapshot, which is refreshed by the protection loop. |
| Pause, archive, Exit now and Edit exits buttons | `schedule_enabled` (null with no schedule), `archived_at`, `has_active_job`, `holdings`, `option_run_id`. Use the run ID in existing owner-exit and edit-exits routes. |

The dock uses active rows, filtered by mode as needed. Use the existing `GET /api/platform/portfolio` for money in use (`funds.used`), working orders (`orders[].status`), and the “Not from a strategy” row. For each holding or position, its manual quantity is `quantity` minus the sum of `strategies[].quantity`. Use `day_change` for holding day P&L, `day_pnl` for position day P&L, and `pnl` for total P&L, apportioned by quantity for split ownership. Use existing approval, owner exit, code/job, and journal routes for those actions and detail tabs.

## POST /api/strategies/{strategy_id}/archive and /unarchive

No request body. Both require a flat strategy with no active job. Archive disables its schedule in the same transaction. Unarchive reactivates the hosted definition and leaves the schedule disabled. Repeating an action is safe.

Archive response:

```json
{"strategy_id":"hs_123","archived_at":"2026-12-16T06:01:00Z","schedule_enabled":false}
```

Unarchive response:

```json
{"strategy_id":"hs_123","archived_at":null,"schedule_enabled":false}
```

The list and detail archive controls use the response to refresh row placement. `schedule_enabled` is null when there is no schedule. A 409 returns `STRATEGY_HOLDS_POSITIONS` or `STRATEGY_JOB_ACTIVE`.

## POST /api/strategies/bulk

The list's bulk toolbar sends:

```json
{"action":"archive","strategy_ids":["hs_123","hs_456"]}
```

`action` is `archive`, `pause` or `resume`. A request accepts up to 100 IDs. A valid request returns 200 with an independent result for each distinct input ID, in first-occurrence order. A failure does not roll back successful rows.

```json
{
  "results": [
    {"strategy_id":"hs_123","ok":true,"status":200,"code":null,"message":null,"archived_at":"2026-12-16T06:01:00Z","schedule_enabled":false},
    {"strategy_id":"hs_456","ok":false,"status":409,"code":"STRATEGY_HOLDS_POSITIONS","message":"The strategy still holds positions.","archived_at":null,"schedule_enabled":null}
  ]
}
```

Single-row Pause and Resume use the existing `POST /api/strategies/{strategy_id}/schedule/enabled` with `{"enabled":false}` or `{"enabled":true}`. Bulk uses the same schedule rules. Pause disables future scheduled launches. Protection continues running for open positions. Resume re-enables a configured schedule, subject to the existing account, version and deployment checks. A missing schedule is 404. Archived strategies must be unarchived before enabling their schedules. The existing schedule-enabled route still returns the full hosted schedule. Its `enabled` field drives the button label and `next_occurrence_at` is the schedule's next calculated date.

```json
{"enabled":false}
```

Relevant response fields are `{"strategy_id":"hs_123","enabled":false,"manually_paused":false}`. On an archived strategy, an enable request returns 409 with `STRATEGY_ARCHIVED`. The existing `PATCH /api/strategies/{strategy_id}` likewise returns that 409 when asked to write `{"status":"active"}` while archived. Existing route error shapes otherwise remain unchanged.

## GET and PUT /api/strategies/{strategy_id}/option-runs/{run_id}/exits

GET has no request body. It supports an open, fully entered option run. The exit card and dock sheet share the response. PUT replaces the builder-editable fields. Send back the fields that should stay enabled. Null and omitted fields switch off the corresponding rules. Any other existing policy rules are preserved.

PUT request:

```json
{
  "evidence_digest":"8bfde8854ab90e18e2a5bed972f3ab9bea9268efa678acfe9cf68306a49aa6964",
  "exits":{
    "index_lower":25733,"index_upper":25836,"premium_stop_pct":100,"premium_target_pct":80,
    "trailing_pct":{"activate_pct":80,"giveback_pct":30},"time_exit":"12:30","max_loss_inr":3000
  }
}
```

GET and successful PUT use the same response shape. The following example is a range-only policy.

```json
{
  "strategy_id":"hs_123",
  "run_id":"opt_run_123",
  "evidence_digest":"8bfde8854ab90e18e2a5bed972f3ab9bea9268efa678acfe9cf68306a49aa6964",
  "exits":{
    "index_lower":25733,"index_upper":null,"premium_stop_pct":null,"premium_target_pct":null,
    "trailing_pct":null,"time_exit":null,"max_loss_inr":null
  },
  "rules":[
    {"rule":"index_lower_boundary","label":"Range lower","level":25733,"live_value":25778,"distance":45,"distance_text":"45 pts away","unit":"index","operator":"lte","activation":null,"giveback":null,"best":null,"armed":null}
  ]
}
```

The sheet uses `exits` as its form and holds the digest until confirmation. Use `rules` for labels, threshold, live value, distance and trailing progress. A positive distance is remaining room, zero is at the threshold and negative means it has been crossed. Units are `index` or `points`, `pct` (percentage points), `inr` or `time` (minutes). Time-rule level and live value use IST `HH:MM`. Trailing rules also include `activation`, `giveback`, `best` and `armed`, with the distance measured to activation until armed. Missing prices or rules without an available metric have null distances.

The limits must straddle the spot when supplied. Time exits use IST and must be later today, during the supported NSE exit window. PUT audits owner, time, and the old and new policy. A trailing peak resets only when its own parameters change.

## Error responses

New application errors use `{"detail":{"code":"OPTION_EXITS_STALE","message":"The exit rules changed. Reload them before saving."}}`. The UI shows `message` and can handle `code` programmatically. Bulk never fails the whole request for one bad ID: it returns each failure as an item with `ok:false`, the HTTP status in `status`, and `code` / `message` in the item. Bulk normalizes the existing schedule route's string details into that shape (`"Strategy not found"` becomes `STRATEGY_NOT_FOUND`, `"Schedule not found"` becomes `SCHEDULE_NOT_FOUND`, an uppercase string such as `STRATEGY_DISABLED` passes through, and other strings become `SCHEDULE_CHANGE_REFUSED`).

The existing single-strategy `POST /api/strategies/{strategy_id}/schedule/enabled` keeps its existing error shapes: `404` with the string detail `"Schedule not found"`, `409` with `"STRATEGY_DISABLED"`, `422` with a string for an invalid mode or scope, `422` with `{"rejection_reason":"SCHEDULE_VERSION_MISSING","message":"..."}` when the pinned version is gone, and `403` with a string when the account scope is not authorized. Its archived and live-disabled refusals use the detail objects `{"code":"STRATEGY_ARCHIVED","message":"..."}` and `{"code":"LIVE_DISABLED","message":"..."}`.

| HTTP | Code or response | When |
| --- | --- | --- |
| 401, 403 | Existing authentication or origin error | A session, owner permission or same origin is required. |
| 404 | `STRATEGY_NOT_FOUND`, `OPTION_RUN_NOT_FOUND` | The requested strategy or linked run is unavailable to this owner. |
| 404 | `SCHEDULE_NOT_FOUND` (bulk); single schedule route string detail | A selected strategy has no schedule to pause or resume. |
| 409 | `STRATEGY_HOLDS_POSITIONS`, `STRATEGY_JOB_ACTIVE`, `STRATEGY_ARCHIVED`, `STRATEGY_DISABLED` | Lifecycle or scheduling conflict. |
| 409 | `OPTION_RUN_NOT_OPEN`, `OPTION_EXITS_STALE` | The run can no longer be edited, or newer evidence superseded the form. |
| 422 | `READY_MADE_EXIT_INVALID` | A range or time exit fails validation. |
| 422 | Standard FastAPI validation details | The request shape or builder-field bounds fail validation. |
| 503 | `OPTION_EXIT_SPOT_UNAVAILABLE` | A range edit needs a fresh spot. |
| 409 | `LIVE_DISABLED` | Resume would enable a live schedule while hosted live execution is disabled. |
| 422 | `SCHEDULE_VERSION_MISSING`, `SCHEDULE_CHANGE_REFUSED` (bulk); single schedule route keeps the shapes above | Resume requires an authorized mode and a valid pinned version. |

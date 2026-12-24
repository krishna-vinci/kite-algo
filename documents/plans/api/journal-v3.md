# Journal v3 API

All endpoints require an authenticated owner app session. Pass `environment=live` for real money or `environment=paper` for practice. Dates and date ranges use Asia/Kolkata trading dates. Ranges include both endpoints. Timestamps use ISO 8601 with an offset. Money is INR and quantities are units. Fields with unavailable evidence are null.

## GET /api/journal/v3/day?environment=live&date=2026-12-16

An option structure has one trade ID per option run. Code strategies have one position episode per continuous period of exposure, including across jobs and evaluations. A fill that reverses a position closes its previous episode at zero and starts the next. Trade IDs are UUID strings. Existing notes are exposed with the episode ID used to edit them through the v2 notes route.

```json
{
  "environment": "live",
  "date": "2026-12-16",
  "as_of": "2026-12-16T10:08:00Z",
  "summary": {
    "trades": 1, "closed": 1, "open": 0, "wins": 1, "win_rate": 1.0,
    "expectancy": 201.65, "gross": 331.5, "charges": 129.85, "net": 201.65,
    "by_strategy": {"hs_example": {"trades": 1, "wins": 1, "net": 201.65}},
    "by_exit_reason": {"target": {"trades": 1, "wins": 1, "net": 201.65}}
  },
  "trades": [{
    "id": "39d116c2-2515-4bf1-b585-0ba9619bdd56",
    "strategy_id": "hs_example", "strategy_name": "NIFTY bull call spread",
    "idea_id": "si_example", "idea_name": "Bull Call Spread", "setup_label": "NIFTY bull call spread",
    "strategy_type": "options", "template_key": "NIFTY:bull_call_spread",
    "option_run_id": "opt_run_example", "position_episode_id": null,
    "environment": "live", "environment_id": "live:example",
    "status": "closed", "reconciliation_reason": "fills_flat",
    "opened_at": "2026-12-16T04:36:00Z", "closed_at": "2026-12-16T05:18:00Z",
    "entry": {"reason": "owner_approved", "parameters": {"lots": 1}, "approval": {"actor": "owner"}},
    "exit": {"reason": "target", "rule": "target", "level": 5, "value": 6.53, "unit": "percent", "triggered_at": "2026-12-16T05:17:58Z"},
    "holding_seconds": 2520,
    "pnl": {
      "gross": 331.5, "charges": 129.85, "net": 201.65,
      "realized": 331.5, "unrealized": 0, "as_of": "2026-12-16T05:18:00Z",
      "freshness": "final",
      "day": {"gross": 331.5, "charges": 129.85, "net": 201.65, "realized": 331.5, "unrealized": 0}
    },
    "max_gain": 331.5, "max_drawdown": 46,
    "index": {"symbol": "NIFTY", "entry": 25712, "exit": 25746, "move": 34},
    "slippage": -26,
    "legs": [{
      "symbol": "NIFTY26DEC26000CE", "exchange": "NFO", "product": "NRML", "open_quantity": 0,
      "fills": [{"trade_id": "broker-trade-1", "order_id": "broker-order-1", "side": "BUY", "quantity": 65,
                 "price": 41.2, "reference_price": 40.8, "charges": 31.57, "at": "2026-12-16T04:36:00Z"}]
    }],
    "tags": ["options", "live", "NIFTY", "target"], "incidents": [],
    "notes": [{"episode_id": "39d116c2-2515-4bf1-b585-0ba9619bdd56", "text": "Optional owner note"}]
  }],
  "incidents": [{"kind": "stage_refusal", "reason": "price_outside_band", "count": 3,
                 "strategy_id": "hs_example", "option_run_id": "opt_run_example",
                 "first_at": "2026-12-16T04:34:00Z", "last_at": "2026-12-16T04:35:00Z"}],
  "review": {"status": "final", "as_of": "2026-12-16T10:08:00Z",
             "text": "1 closed trade, ₹201.65 net. Exit reasons: target 1. 1 incident group. 0 positions carried."}
}
```

- Day trade statuses are `open`, `closed`, `cancelled`, and `unreconciled`; archived trades are hidden from the day view. An open trade has evidence of nonzero reconciled exposure. An unreconciled trade needs position evidence. The day includes positions carried through the selected date.
- `pnl` is the trade lifetime outcome through the requested date. `realized` and `unrealized` are gross components. `net` subtracts charges from `gross`. `day` uses realized closes and charges booked on the date and the open mark where one is available. `freshness` is `final`, `marked`, `stale`, or `unavailable`. A null mark propagates to gross/net for that valuation. `as_of` is the timestamp of the valuation evidence.
- `slippage` is favorability vs frozen planned prices in INR. A higher buy price or lower sell price produces a negative value. `max_drawdown` is a nonnegative peak-to-trough amount. Index move is in points.
- In the summary, P&L aggregates closed trade outcomes on their close dates. `win_rate` is a **fraction from 0 to 1**. The UI formats 0.6 as 60%. The rate and expectancy are null with zero eligible trades.
- `review` contains `status`, `as_of` and plain `text`. Status is `preview` before the review job writes that date, then `final`. Late evidence can update a final review.

## GET /api/strategies/{id}/performance?environment=live&from=2026-12-01&to=2026-12-16

```json
{
  "environment": "live", "from": "2026-12-01", "to": "2026-12-16",
  "as_of": "2026-12-16T10:08:00Z", "strategy_id": "hs_example",
  "metrics": {
    "trades": 1, "wins": 1, "win_rate": 1.0, "gross": 331.5, "charges": 129.85, "net": 201.65,
    "expectancy": 201.65, "avg_win": 201.65, "avg_loss": null, "profit_factor": null,
    "max_drawdown": 0, "avg_holding_seconds": 2520, "slippage": -26,
    "by_exit_reason": {"target": {"trades": 1, "wins": 1, "net": 201.65}},
    "best_trade": {"trade_id": "39d116c2-2515-4bf1-b585-0ba9619bdd56", "net": 201.65},
    "worst_trade": {"trade_id": "39d116c2-2515-4bf1-b585-0ba9619bdd56", "net": 201.65},
    "equity_curve": {
      "per_trade": [{"trade_id": "39d116c2-2515-4bf1-b585-0ba9619bdd56", "at": "2026-12-16T05:18:00Z", "net": 201.65, "equity": 201.65}],
      "per_day": [{"date": "2026-12-16", "net": 201.65, "equity": 201.65}]
    }
  }
}
```

Performance uses closed strategy trades in the selected environment and close-date range. Wins have strictly positive net, losses have strictly negative net, and breakeven trades count in the denominator. Expectancy is average net across all qualifying trades. Average loss is signed. Profit factor is summed wins divided by absolute summed losses, or null when the denominator is zero. Curves start from zero at the range boundary. Drawdown is the largest decline from a previous peak on the per-trade curve. Days without closes are omitted. Best/worst trade and averages are null without qualifying data. Slippage sums trades with reference evidence.

## GET /api/analytics/strategies?environment=live&from=2026-12-01&to=2026-12-16&group=template

The default group is `strategy`. Template grouping combines builder trades with the same underlying and ready-made family. Code trades remain keyed by hosted strategy ID in that grouping. `group=idea` combines setups linked to the same idea and uses the setup ID for unlinked trades. The Performance endpoint accepts the idea ID for the same rollup. Every row and the account total use the complete `metrics` object from Performance. The account total recomputes metrics from all qualifying trades.

```json
{
  "environment": "live", "from": "2026-12-01", "to": "2026-12-16",
  "as_of": "2026-12-16T10:08:00Z", "group": "template",
  "rows": [], "account_total": {
    "trades": 0, "wins": 0, "win_rate": null, "gross": 0, "charges": 0, "net": 0,
    "expectancy": null, "avg_win": null, "avg_loss": null, "profit_factor": null,
    "max_drawdown": 0, "avg_holding_seconds": null, "slippage": null,
    "by_exit_reason": {}, "best_trade": null, "worst_trade": null,
    "equity_curve": {"per_trade": [], "per_day": []}
  }
}
```

A populated row contains `key`, `name`, `strategy_type`, `strategy_ids`, and `metrics`.

## POST /api/journal/fills/{trade_id}/reassign

Owner-only live correction. Identify the original broker order and its current option run, the intended receiving run and leg, and the audit reason. `dry_run` defaults to true. An applied request returns its audit ID. The broker order and original provenance stay in the record.

```json
{
  "order_id": "broker-order-1",
  "from_option_run_id": "opt_run_source",
  "to_option_run_id": "opt_run_target",
  "to_leg_id": "hedge",
  "reason": "Duplicate exit filled against the target run's open lot",
  "dry_run": true
}
```

```json
{
  "trade_id": "broker-trade-1", "order_id": "broker-order-1",
  "from_option_run_id": "opt_run_source", "to_option_run_id": "opt_run_target",
  "to_leg_id": "hedge", "quantity": 65, "actor": "owner",
  "reason": "Duplicate exit filled against the target run's open lot",
  "dry_run": true, "reassignment_id": null
}
```

## Episode index and notes

`GET /api/journal/episodes` also serves the existing `/api/journal/v2/episodes` index with the same environment, filter and pagination parameters, and the same `{"items": [], "count": 0}` envelope. Edit an existing note with `PATCH /api/journal/v2/episodes/{episode_id}?environment_id=...` and `{"notes":"Entry was delayed"}`.

## POST /api/journal/v3/trades/{trade_id}/archive?environment=live|paper

Hide one prior-day closed or cancelled journal trade (for example an old test run) from day, summary, performance and comparison views. The archive is retained with its actor and reason.

```json
{"reason": "September test run"}
```

```json
{"trade_id": "39d116c2-2515-4bf1-b585-0ba9619bdd56", "status": "archived"}
```

Only closed or cancelled trades whose close date is before today may be archived; a missing trade is 404 and a same-day or still-open trade is 409.

## Errors

| Status | Meaning |
|---|---|
| 401 | Missing or expired app session |
| 403 | Owner authorization required |
| 404 | Unknown strategy, episode, fill, trade or option run |
| 409 | Reassignment conflicts with current ownership or is incompatible with the target leg and position |
| 409 | Archive refused for a same-day, open or unreconciled trade |
| 422 | Invalid filter, reversed date range, invalid reassignment or missing archive reason |

Domain errors return an HTTP status and a JSON message such as `{"detail":"from must be on or before to"}`. Request validation errors use FastAPI's array of field errors.

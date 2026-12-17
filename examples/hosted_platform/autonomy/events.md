# Hosted session events

Use one event producer per claimed session. In the hosted worker, poll the owned book from your existing session loop. Keep the callback free of side effects.

```python
from kite_algo_worker.cadence import Cadence, Trigger
from kite_algo_worker.events import EventSource

def record_fill(inputs):
    total = inputs["state"].get("fills_seen", 0)
    return {"next_state": {"fills_seen": total + 1}, "proposal": None}

def fill_source(ctx):
    spec = Trigger(1, "event", "NSE", event_kind="fill", freshness_ms=30000)
    return EventSource(Cadence(ctx, spec, day=str(ctx.session.date)))

# Once per poll within the claimed session
# results = source.poll_owned(record_fill)
```

Create the source once with `source = fill_source(ctx)`. Each callback receives immutable decision inputs, including `inputs["event"]` for the derived change and `inputs["snapshot"]["input"]` for the source observation. Return JSON state and an explicit proposal or `None`. The decision ledger reserves `_event_source` in state for the baseline and cursor. Fill and position feedback must return `None` for the proposal. These helpers never request execution.

| Event kind | Call on the matching source | Callback condition |
|---|---|---|
| fill | `poll_owned(callback)` | Each new attributed fill with signed quantity, product and instrument token |
| position | `poll_owned(callback)` | Net quantity changes since the previous observed book, including removal |
| price | `price(callback, instrument_token=7, threshold=100, price=quote, revision=sequence, occurred_at=stamp)` | Crosses up to at least 100 or down below 100 |
| indicator | `indicator(callback, name="sma20-1m", instrument_token=7, value=sma, closed_at=stamp, is_complete=True)` | One observation per completed bar |
| screener | `screener(callback, name="rank-v1", members=tokens, revision=revision, occurred_at=stamp)` | Tokens entered or left the set |

Use timezone-aware source timestamps and stable, increasing producer revisions that survive reconnects. Include indicator settings and interval in its name. Supply only ready indicator outputs from closed bars. The first price, membership or position observation seeds a baseline. Unchanged inputs at later revisions commit a no-op. Recreating the source reads the same session's checkpoint. A different producer, reordered input, changed data at the same revision or unresolved decision requires investigation before continuing.

## Recovery boundaries

Poll inside the freshness interval, including after a restart. The optional `get_owned_work(run_id, include_recent_fills=True)` page includes the previous 60 seconds of attributed trades across this setup's bound attempts in the same account and environment. It includes fresh fills predating worker startup. Cadence also checks the session window and configured freshness (default 5 seconds). Older rows return skipped results. A page over 128 fills, a lower configured backlog exceeded, or unknown book coverage blocks consumption. Reconcile the owned book and journal before resuming after overflow, downtime beyond freshness or a late out-of-order fill.

Position events compare published revisions. Multiple fills between observations can net to zero. A freshly verified opening balance is a baseline even if the paper projection was last changed on an earlier day. Polling supplies current feedback and cannot reconstruct intermediate revisions or historical fills outside the window.

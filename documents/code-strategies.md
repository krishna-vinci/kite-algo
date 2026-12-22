# Create a Python strategy in Kite Algo

Start with a single price check. You can save it, find it in **Strategies** and read its output without installing Python or giving it trading permission. You need a configured Practice account and a working market data connection to see a current price.

## Work on your PC

Follow the [SDK 0.15 guide](../sdk/python/README.md#write-a-strategy-on-your-pc) to copy one paper starter, inspect its permissions and export a local review file. In a compatible app, choose **Strategies → New code strategy → Import from your computer**. A successful import shows a new Practice version and leaves it idle. The saved source hash and the complete review document hash cover different inputs. Keep your existing setup and its protection intact. Reconcile outstanding work before considering a separate version change.

## Get your first result

1. Open **Strategies → New code strategy**. Name it **Nifty price check**.
2. Choose **Insert starter**. This replaces the editor contents and settings. It selects a one-time run with only **Read market data** enabled. Keep **Practice** selected.
3. Wait for **Code check passed**. The server checks the Python structure, entry point and imports. It hasn't executed the file yet.
4. Click **Save without running**. You can close the page here. Find the strategy again under **Strategies** and choose **Edit code** to see the saved version.
5. When you want a quote, open the setup, choose **Run now**, check the version and confirm **Run on practice**. Open the run and look under **Log**. With a fresh quote, expect a line like `NSE:NIFTY 50 last price 24850.25`. The number here is illustrative.

**Start** acts on the selected run or schedule immediately. **Save without running** stores the Practice setup, Python version, settings schema and version permissions. Enter run inputs, money limits and approvals separately. Saving creates no job, schedule or trading grant. **Download .py** keeps just the current source on your device, even if it's unfinished.

## Understand the starter

The hosted runner calls `main(ctx)`. Return zero on success. Use `print` for the log and `ctx.progress` to tell the runner your code is still working. Keep credentials out of both the file and its output.

```python
"""Strategy starter.

This one file is your strategy. It defines main(ctx). It has no access to
your Kite login or to the app's database. With the "Read market data"
permission it can read quotes, candles, indices and indicators, and it can
report progress to the run.

This example reads an index ticker and reports its last price.
"""

INDEX_SYMBOL = "NSE:NIFTY 50"

def main(ctx):
    # Optional parameter: the ticker to read. Without it the default is used.
    symbol = str((ctx.params or {}).get("symbol") or INDEX_SYMBOL)

    ctx.progress("reading " + symbol)
    quotes = ctx.client.get_quotes([symbol]) or {}
    rows = quotes.get("quotes") or []
    if not rows:
        ctx.progress("no quote came back for " + symbol)
        print("No quote for " + symbol)
        return 1

    quote = rows[0] or {}
    last_price = quote.get("ltp", quote.get("last_price"))
    if last_price is None or quote.get("is_stale"):
        print("Missing or stale price for " + symbol)
        return 1
    message = symbol + " last price " + str(last_price)
    ctx.progress(message)
    print(message)
    return 0
```

The optional `symbol` setting lets you reuse the same code for another instrument. In **Settings**, add a text field named `symbol`. Try `NSE:RELIANCE` as the run input. Without a value the example reads NIFTY 50. To paste the equivalent schema, select **Describe the settings in JSON instead**.

```json
{
  "type": "object",
  "properties": {
    "symbol": { "type": "string", "description": "Exchange and trading symbol" }
  },
  "additionalProperties": false
}
```

A schema describes which inputs the code accepts. The run or schedule supplies the actual values. A saved version keeps its own source, schema and permissions. To change any of them, open **Edit code** or the setup's **Advanced** tab and save a new version. Select that version explicitly in **Run now** or the schedule. Recheck permissions before enabling autonomous execution on a new version.

## Choose how it runs

| Goal | Choose | Write your code to |
| --- | --- | --- |
| Read one quote or evaluate once | Run now | Read the inputs, print the result and return |
| Repeat a short evaluation every few minutes | On a schedule | Finish each run and read current state again next time |
| React during a market session | All day | Handle session events with `ctx.cadence(trigger)` and record progress |

A schedule starts the worker. A trigger decides when a running session evaluates. For example, the [monthly ETF example](../examples/hosted_platform/autonomy/monthly_etf.py) needs a paper NSE market session and [its settings schema](../examples/hosted_platform/autonomy/monthly_etf.schema.json). It checks the first trading session of the month inside the worker.

## Add one capability at a time

| Need | Python |
| --- | --- |
| Read settings | `ctx.params.get("symbol")` |
| Read quotes | `ctx.quotes([symbol])` wraps the starter's `ctx.client.get_quotes` |
| Request 50 five-minute candles | `ctx.candles(symbol, "5minute", 50)` |
| Read an index option chain | `ctx.option_chain("NIFTY")` |
| Check this setup's positions and pending work | `ctx.ready_book()` |

For a signal, print the inputs and decision first. Check for missing prices, stale data and incomplete lookbacks before acting. Keep **Place trades** off until your Practice logs show the intended decisions.

For a trading strategy, stop the evaluation if `ctx.ready_book()` returns `None`. Ownership is uncertain or a request is pending. Use the [hosted SDK examples](../sdk/python/README.md#hosted-strategies-start-here) to propose a target through the platform. A request or approval alone cannot confirm a fill. Check the strategy book and execution record before acting again.

**NIFTY 500 Momentum & Mean Reversion** is an example of one setup coordinating two signals. Its [Python source](../examples/hosted_platform/nifty500_dual_engine.py) combines monthly momentum and daily pullbacks into one delivery portfolio. The 10% sizing cap applies to the active momentum allocation. Its [schema](../examples/hosted_platform/nifty500_dual_engine.schema.json) requires `budget_inr` matching the setup allocation and `universe` naming the owner's NIFTY 500 universe. If you already have this strategy, open it in Strategies to inspect the version. Avoid creating a second copy for the same portfolio.

For this portfolio, choose **All day** with an NSE session. A plain Run now job cannot supply the session date. Keep the schedule disabled until you intend it to recur. The setup needs a saved Practice allocation equal to `budget_inr` before the server can validate its target weights.

The optional `sizing_quote_age_s` setting accepts whole seconds from 1 to 180 and defaults to 180. It controls the maximum age for sizing in this strategy only. A stale feed flag still blocks the quote. If a batch is incomplete or stale, the strategy requests the batch again up to twice, two seconds apart. Before requesting any increase, it rechecks the planned quantities against the budget and momentum cap using quotes at most 15 seconds old, or your tighter limit. Check the run log for the affected symbols if a batch fails.

## Explain a decision on the Overview tab

Call `ctx.report()` after the decision is saved and any execution request is sent. Keep it outside the pure decision callback. If an exit is due, handle it first. Ignore the return value. The report is optional and must never trigger a retry of the decision or order.

For example, a trading strategy can show a completed candle and its signal. Here the inputs come from that strategy's own calculation and `result` is the committed session decision.

```python
ctx.report(
    "Moving average signal",
    decision_id=result["evaluation_id"],
    summary="Fast average above slow" if fast > slow else "Fast average at or below slow",
    metrics={"Candle closed": candle_time.isoformat(), "Fast": fast, "Slow": slow},
    series={"Completed closes": closes[-20:]},
)
```

Use a stable title for each panel. Repeating the same title and decision ID in a run preserves the first report. Use plain text and JSON values, including finite numbers. Keep the report within 16 KiB, with at most 12 metrics, 25 rows sharing the same 8 or fewer columns, and 3 numeric series of up to 60 points each. Only include owner-visible facts. Leave secrets and private checkpoints out.

The [investing example](../examples/hosted_platform/nifty500_dual_engine.py) uses the same call for a table of holdings at decision time, targets, differences and sizing skips. Unused allocation is an estimate at sizing prices before fees. The platform's book and execution records show actual fills and pending quantities. The new example needs a separately reviewed version. The existing v3 setup keeps its original explanation and holdings.

## When something goes wrong

| Symptom | Next step |
| --- | --- |
| Code check fails | Follow the indicated line or import. Download the Python file before replacing it with the starter. |
| The name already exists | Open the existing setup to edit it, or choose a distinct name for an independent strategy. |
| Setup saved but version failed | Retry on the same page. If you already left, open the setup under Advanced and inspect its versions before adding one. |
| No quote or missing or stale price | Check the exact exchange and symbol, market session and data connection. The starter stops without using the price. |
| No log output | Check that a job actually started and that logs were collected. A heartbeat updates progress without writing a log line. |
| The old code still runs | Check which version the schedule or one-time run selected. |

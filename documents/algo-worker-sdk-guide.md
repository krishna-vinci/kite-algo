# Build a Python strategy

[Documentation](README.md) / Python SDK · [Method reference](../sdk/python/README.md)

Start with a decision you can check by hand. For example, “If the ETF closes above its average and I hold none, how many whole units fit my budget?” A small function can answer that question before you need a broker, a server or a schedule.

## Choose a starter

| Goal | First example | What to check |
| --- | --- | --- |
| See a price in the app | [Read-only price check](code-strategies.md#get-your-first-result) | A quote and timestamp in the run log. No trade permission needed. |
| Learn how a target works | [`etf`](../sdk/python/kite_algo_worker/templates/etf.py) | 50 closes, enough cash and an empty holding. Repeat with units already held. |
| Rank a fixed universe monthly | [`portfolio`](../sdk/python/kite_algo_worker/templates/portfolio.py) | Save the same five names in the app. Check the monthly selection, lookback and available budget. |
| Review a finite options run | [`spread`](../sdk/python/kite_algo_worker/templates/spread.py) | Check expiry, prices, the version risk policy and server exit before starting a fresh Practice run. |

The three generated projects enforce Practice mode. **Hosted** means the server runs your Python file. An **external worker** is a separate program you operate. Use hosted execution for these starters.

## Make a project

Use an empty directory and an activated Python environment. See [first-time setup](../README.md#quick-start) for the shell commands.

```sh
python -m pip install kite-algo-worker==0.15.1
kite-algo init etf --skills
kite-algo status --target hosted --json
kite-algo validate strategy.py --target hosted
kite-algo upload strategy.py --schema schema.json --trade
```

Replace `etf` with one starter name per new folder. For the spread, include `--risk-policy risk.json` on the export command. To try a calculation, follow [the 94-unit example](../sdk/python/README.md#try-a-decision).

| File | What you own |
| --- | --- |
| `strategy.py` | Read the decision logic first. In the ETF project, `targets` returns absolute holdings, `decide` builds the proposal and `main(ctx)` sets the schedule callback. |
| `schema.json` | Limits and types for the settings the app accepts. Keep defaults consistent with the code. |
| `params.json` | Local sample values. Enter the desired values separately in the app. |
| `risk.json` | Spread starter only. Review the allowed structure and expiry conditions. |
| `strategy.kite.json` | The local review file created by `upload`. Regenerate it after edits. Inspect the source and requested permissions before importing. |
| `.agents/skills/` | Optional instructions for coding assistants covering strategy design, dashboard reports, research and release. No AI service is required. |

Static validation has limits. It cannot check tomorrow's data, every dependency or the authority of a particular setup. Never put credentials in the source or export. The app checks what the installed runner supports.

## Follow one decision in Practice

1. **Import.** Open **Strategies → New code strategy → Import from your computer**. Review the file, version and permission requests. Save it in Practice. Saving leaves the setup idle.
2. **Configure.** Set the inputs and simulated allocation. For the ETF use an NSE market-session schedule starting at the open. For a spread use a finite run before its exit time. Check approval settings. A recurring schedule can act on later sessions too.
3. **Observe.** Check the latest scheduled evaluation and log. A missed trigger, missing history and a decision to hold are different outcomes. [Cadence examples](../sdk/python/README.md#four-hosted-triggers) cover ticks, timers, calendars and events.
4. **Trace.** A proposal describes desired exposure. A plan shows the changes required. An execution request may wait for approval. Only fills change the recorded book. For example, a target of 94 and an owned position of 90 would require four additional units if no work is pending. The ETF starter itself skips resizing.
5. **Review.** Compare the recorded inputs, target and resulting fills on Overview and in the journal. Check outstanding protection before stopping a worker. Disabling a schedule alone does not close existing positions.

Use [a dashboard report](code-strategies.md#explain-a-decision-on-the-overview-tab) to explain the decision with the values used at that instant. Include the observation time, threshold, selected names or count, target and reason for holding. Keep actual quantities and P&L in the platform's accounting views. Never let a report become an execution instruction.

## Test a change on your computer

Use a separate environment for [optional daily research](../sdk/python/README.md#optional-daily-research-on-a-separate-machine). The lightweight package is enough for authoring and export. Install the research extra where you keep your CSV or Parquet dataset. Keep that dataset, optional libraries and model training off the app server.

Compare the same sessions, universe as known at the time, adjusted prices, capital, costs and order timing. Start with the first different decision. A fixed modern universe can exclude past failures. The daily runner models cash equities and cannot establish option fills, intraday timing or protection quality.

## When you need an external worker

Use this path for a persistent process or dependencies you operate separately. Your machine must be available when the logic needs to run. Use [worker authentication](../sdk/python/README.md#connection-and-authentication) and the platform API. Keep broker credentials and database access out of your program.

- **Start.** Choose Practice and [create or attach to a run](../sdk/python/README.md#run-lifecycle). Use the managed lifecycle for a long-running process. A raw client must handle session claim, heartbeat and release itself.
- **Operate.** Read [run funds and state](../sdk/python/README.md#funds-and-run-state). Account holdings can include other strategies. Check [protection](../sdk/python/README.md#safety-and-protection) and use the order helpers only within the worker's permissions.
- **Recover.** If a response is lost, inspect the existing run, request, fills and open work. Follow [exits and recovery](../sdk/python/README.md#exits-and-recovery) before retrying. Releasing a session and closing a position are separate actions.

For backend changes, see the [ownership map](codebase-map.md) and [developer setup](development.md). For a live rollout, begin with the [qualification requirements](operations/autonomy-qualification.md).

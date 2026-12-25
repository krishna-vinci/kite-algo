# Kite Algo Worker Python SDK

Build a Python strategy on your computer, check its decisions and export it for review in a self-hosted Kite Algo app. The app connects to Zerodha Kite. You can complete the first example with Python alone.

| I want to… | Start here |
| --- | --- |
| Try a first strategy without a server | [Create a local project](#write-a-strategy-on-your-pc) · [Try a decision](#try-a-decision) |
| Run Python inside the app | [Hosted strategies](#hosted-strategies) · [Triggers](#four-hosted-triggers) · [Durable decisions](#durable-session-decisions) |
| Compare ideas on my own computer | [Daily research](#optional-daily-research-on-a-separate-machine) · [Compare versions](#compare-two-versions-offline) |
| Connect a process I operate | [External workers](#external-workers) · [Authentication](#connection-and-authentication) · [Run lifecycle](#run-lifecycle) |
| Look up a method | [Quick reference](#quick-reference) · [Market data](#market-data) · [Options](#options-workflows) · [Recovery](#exits-and-recovery) |

Your strategy decides what to hold. Kite Algo checks requests, manages execution and records which strategy owns each fill. Start in **Practice**, the simulated environment. A successful local check says nothing about live permissions.

## Write a strategy on your PC

Python 3.9+ with the base package supports authoring, static checks and exporting a file for review. It needs no broker login. Start in an empty directory.

```sh
python -m pip install kite-algo-worker==0.15.1
kite-algo status --target hosted --json
kite-algo init etf --skills
kite-algo validate strategy.py --target hosted
kite-algo upload strategy.py --schema schema.json --trade
```

- **Choose a starter.** Use `etf` for a 50-session moving average, `portfolio` for monthly ranking of five stocks or `spread` for a finite NIFTY bull call spread. All three refuse live operation. Read the file and change the example settings before use. For the spread, also review `risk.json` and pass `--risk-policy risk.json` to upload. The portfolio needs a saved universe matching its names. On each monthly check it resolves that universe and verifies the revision.
- **Understand the checks.** `status` reports the local SDK, operation signatures, report bounds and optional packages. Without fresh evidence, deployment support and grants remain unknown. Both status and validate accept `--profile profile.json` with target, target_id, checked_at (ISO timestamp), operations, permissions and packages. Use the app to confirm. Static checks cannot prove arbitrary Python safe or predict every runtime import. They do not execute the strategy.
- **Review the file.** Despite its name, `upload` writes only `strategy.kite.json` locally. It includes the source, schema, permissions and version risk policy. It excludes local params and datasets. Check for credentials yourself even when the scanner passes. The SHA-256 digest detects changes and provides no proof of authorship. The trade flag requests a version capability. It does not grant execution authority.
- **Save separately.** In a compatible app, open Strategies → New code strategy → Import from your computer. Check the source, settings and digest. Save to a new Practice setup and keep the version receipt. Nothing runs on save. A name conflict requires owner review. If a response is lost, look up the saved setup and version before retrying. Never duplicate a run to recover a receipt. Older apps can use their existing Python editor once their runner supports the imported helpers.
- **Operate separately.** Copy the intended parameter values into the app. The ETF and portfolio use an NSE market session. Run the spread once on a fresh Practice setup. An external worker needs its own available machine. A hosted file needs only the dependencies already on the runner.
- **Use a coding assistant if useful.** `--skills` copies four guides to this project's `.agents/skills`. No agent software or credentials are installed. Existing files are preserved. For new projects omit the flag when no copy is needed. The CLI also exposes Python functions in `kite_algo_worker.cli`.

### Try a decision

After creating the ETF project, run this in Python from that directory. Import only the starter you just created or code you trust. Importing Python executes its top-level code.

```python
from strategy import targets

data = {"params": {"budget_inr": 10000}, "cash": 10000,
        "holdings": {}, "closes": {"NSE:NIFTYBEES": [100] * 49 + [101]}}
inputs = {"snapshot": {"input": data}}
print(targets(inputs))                 # {'NSE:NIFTYBEES': 94}
data["holdings"]["NSE:NIFTYBEES"] = 94
print(targets(inputs))                 # None
```

The last price is above the average. The example allocates 95% of ₹10,000, enough for 94 whole units at ₹101. On the second call the ETF is already held, so the starter leaves it alone. A target of zero would request an exit. Neither call contacts a broker.

### Troubleshooting

| Symptom | Check |
| --- | --- |
| Command missing | Activate the environment where you installed the package. Check `python -m pip show kite-algo-worker`. |
| No setup appeared after export | Open the local `strategy.kite.json` in the app's import panel. Save after review. |
| The app cannot import a helper | Compare the package installed on the runner with your local version. Local extras do not travel with a strategy file. |
| The example holds or waits | Check the run mode, next due session, available history and owned holdings. Inspect pending work before retrying. |
| Uncertain execution response | Read the original request and current fills. Do not start a replacement run to find out what happened. |

### Optional daily research on a separate machine

```sh
python -m pip install "kite-algo-worker[research]==0.15.1"
kite-algo validate strategy.py --data bars.csv
kite-algo backtest strategy.py --data bars.csv --params params.json --capital 10000 --output result.json
```

Only backtest executes your Python file. Run trusted code in an isolated environment without credentials. The SDK does not sandbox arbitrary Python. A CSV needs `session,symbol,open,close` and optionally volume. Use ISO session dates and exact symbols such as `NSE:NIFTYBEES`. Pass `--mapping columns.json` with a reviewed source-to-field map such as `{"date":"session","tradingsymbol":"symbol"}`. Parquet reads use PyArrow. A Quant ML India root uses `raw/cash_prices.parquet` and strips the NSE prefix for lookup. Use a bounded `--start` and `--end` and include enough warm-up history. The NIFTY 500 cash roster may lack the ETF.

The daily runner calls the same `targets(inputs)` as the starter. It reads confirmed closes and attempts whole units at the next observed open. The monthly example uses the first observed close of each month. Missing prices, a changing roster, corporate actions and publication times need separate verification. Prices need consistent adjustments. Gross-only is the default. Supply a reviewed `--fees fees.json` object with buy_bps, sell_bps, buy_fixed and sell_fixed as appropriate. The Python runner also accepts dated schedules. Sale proceeds normally become available after the fill session. Simulated outcomes cannot qualify Practice, prove live fills or establish options execution.

Use `research.data.load_data` with a path or reader, `point_in_time` with dated effective and known-at evidence, `research.results.first_divergence` to explain changed results, and `research.experiments.walk_forward` for bounded comparisons. Each is under `kite_algo_worker`. Inspect the daily timeline, data fingerprint, trial count and limitations before comparing returns.

## Hosted strategies

[Create a strategy in the app](https://github.com/krishna-vinci/kite-algo/blob/5a235e8dc14408aceda47e51cf9ff9c1a0944dcb/documents/code-strategies.md) to check a price, save your Python file and try it in Practice. No local SDK installation is needed for that walkthrough.

A hosted strategy is one Python file with `def main(ctx)`. It reads market
data and proposes targets. The platform checks the proposal, governs execution
and tracks fills and protection. Enable the version's data and trade
capabilities for the two paper examples below.
Confirm the installed SDK and the hosted runner both provide the required helpers.

```sh
python -c 'from kite_algo_worker.hosted import ChildContext; from kite_algo_worker.practice import compare_replay; print(ChildContext.ready_book, compare_replay)'
```

| Need | Call |
| --- | --- |
| Parameters | `ctx.params` |
| Market data | `ctx.quotes([...])`, `ctx.candles(instrument, interval, lookback)`, `ctx.option_chain("NIFTY")` |
| One finite evaluation | `ctx.propose_and_execute_once(target_kind, payload)` builds the proposal from your hosted binding and requests execution of the frozen plan |
| Running market session | `ctx.cadence(trigger)` drives durable callbacks. `ctx.request_decision_execution(decision)` requests a validated plan. |
| Check execution | `ctx.wait_for_execution(request_id)` polls the request with a timeout. `ctx.owned_work()` reads the verified strategy book. |
| Explain | `ctx.log_decision(decision_type="note", action="observe", summary="...")`, `ctx.progress("...")` |

- **One paper options spread.** Use [`h1_paper_spread.py`](https://github.com/krishna-vinci/kite-algo/blob/5a235e8dc14408aceda47e51cf9ff9c1a0944dcb/examples/hosted_platform/autonomy/h1_paper_spread.py) and its [parameter schema](https://github.com/krishna-vinci/kite-algo/blob/5a235e8dc14408aceda47e51cf9ff9c1a0944dcb/examples/hosted_platform/autonomy/h1_paper_spread.schema.json) in a fresh paper setup. Use **Run now** with a finite job during the verified session and before its time exit. Set `enter_above` to your NIFTY entry level and optionally set `lots` (default 1) and `expiry` (default `next_week`). The version needs an options risk policy with `allowed_structure_families: ["vertical_spread"]`, `expiry_policy: ["exit_before_cutoff"]` and `naked_permitted: false`. The ready-made preview selects and prices a bull call spread. The server keeps its exits, including the example's 20% premium stop and time exit, after the worker finishes.
- **One monthly paper ETF purchase.** Use [`monthly_etf.py`](https://github.com/krishna-vinci/kite-algo/blob/5a235e8dc14408aceda47e51cf9ff9c1a0944dcb/examples/hosted_platform/autonomy/monthly_etf.py) and its [parameter schema](https://github.com/krishna-vinci/kite-algo/blob/5a235e8dc14408aceda47e51cf9ff9c1a0944dcb/examples/hosted_platform/autonomy/monthly_etf.schema.json) in a paper NSE market-session schedule with **finite** jobs starting at the open. Set `units_per_month` to the number of NIFTYBEES units to add. It uses the first verified NSE session on or after the first of each month. The decision is due five minutes after the open with a 15-minute catch-up window. It requires a fresh quote and a known strategy book without pending work. The callback proposes the current owned CNC units plus the new units as an absolute target. A skipped purchase is logged. The example does not try again later in the month.

Paper requests require owner approval by default. Set the spread's job duration
to at least two minutes. Approve only while the child is waiting and before
the time exit. Reject late approvals. The examples stop starting polls after
90 seconds or sooner for the spread near its exit. In-flight HTTP calls retain
their own timeout. A timeout does not cancel the request. Check the strategy
book or option run for fills before retrying. Use the hosted paper runtime.
Local replay does not cover the options preview or the ETF's custom clock reader.

Raw order, bracket, GTT and exit calls on the client are restricted to external
worker runs. The hosted API refuses them with `HOSTED_RAW_MUTATION_FORBIDDEN`.

### Compare two versions offline

From the checkout, use trusted strategy files only. Replay imports Python into
your process. This example uses synthetic quotes and a temporary recording.
It advances on recorded timestamps without waiting for the market clock.

```sh
export PYTHONPATH=sdk/python:.
demo=$(mktemp -d)
src=examples/hosted_platform/autonomy/recipes.py
.venv/bin/python -m examples.hosted_platform.autonomy.demo opening_range --record "$demo/opening.ndjson"
.venv/bin/python -m kite_algo_worker.practice "$src" "$demo/opening.ndjson" --compare "$src" --slippage-bps 5
.venv/bin/python -m kite_algo_worker.practice "$src" "$demo/opening.ndjson" --fault worker --at 2
```

Replace the second `"$src"` with a new version to compare its decisions. Read
`first_divergence`, `candidate.pending` and `candidate.blockers` first. The last
command deliberately returns 1 because the worker stops at evaluation two.
`network` and `reject` simulate an unavailable response and a refusal at the
selected request. The original must pass integrity and coverage checks.
Historical paper decisions bind their state and proposals. A changed version
stops when the original observations can no longer support it. Simulated
prices, costs and fills do not establish broker execution quality.

### Rotate a small paper portfolio monthly

1. Under the same owner, resolve a fixed NSE equity universe named `rotation-pool`.
   Save [the scan](https://github.com/krishna-vinci/kite-algo/blob/5a235e8dc14408aceda47e51cf9ff9c1a0944dcb/examples/hosted_platform/autonomy/monthly_rotation.scan.json)
   as `quality-momentum`. Note its **workflow revision ID**.
2. Create a screener universe named `rotation-ranked` with
   `{"workflow":"quality-momentum"}` and no top-N cap. Enable the daily close
   scan. Wait for a complete run and its resolved dependent universe.
3. Use [the strategy](https://github.com/krishna-vinci/kite-algo/blob/5a235e8dc14408aceda47e51cf9ff9c1a0944dcb/examples/hosted_platform/autonomy/monthly_rotation.py)
   and [its parameter schema](https://github.com/krishna-vinci/kite-algo/blob/5a235e8dc14408aceda47e51cf9ff9c1a0944dcb/examples/hosted_platform/autonomy/monthly_rotation.schema.json)
   in a paper NSE market session with data and trading enabled and an existing
   CNC allocation. Supply `workflow_revision_id`. Start at the open.

On the first NSE session of the month the example targets 50% each in the
two highest weekly returns among members with ROCE above 15%. The return
uses the two preceding completed weeks. All other pool members get explicit
zero targets, so inspect the proposed exits. Change the sample rules in code
and the saved scan as needed and pin the new revision. A failed or unverified
fundamentals check, changed pool, stale quote, missing exchange timestamp,
unknown ownership or fewer than two qualifiers should leave the setup idle.
Use a small pool with liquid stocks. The receipt shows request progress.
Check actual fills in the run before assuming that the portfolio changed.

### Four hosted triggers

Use a bound paper market session with data and trade capabilities. Pick one
`main` below and include this shared callback and imports in the same file.
The callback records a count in session state without proposing trades.

```python
from kite_algo_worker.cadence import Lookback, Trigger

symbol = "NSE:NIFTYBEES"

def observe(inputs):
    count = inputs["state"].get("count", 0) + 1
    return {"next_state": {"count": count}, "proposal": None}
```

**Tick.** Observe ordered live ticks until the session cutoff. A feed gap
without a reconstruction callback stops this example.

```python
def main(ctx):
    ticks = ctx.cadence(Trigger(1, "received_tick", "NSE", instruments=(symbol,)))
    for decision in ticks.stream(observe):
        print(decision["status"])
```

**Timed.** Check a fresh quote every five minutes. The lookback loads
completed bars and waits for a ready 20-bar moving average. A signal can
read the indicator from `inputs["snapshot"]["series"][0]["indicator"]`.

```python
def main(ctx):
    average = Lookback(symbol, "5minute", 20, indicator={"name": "sma", "period": 20})
    timer = Trigger(1, "minutes", "NSE", every=5, source="latest_quote", instruments=(symbol,))
    for decision in ctx.cadence(timer, lookbacks=[average]).run_clock(observe):
        print(decision["status"])
```

**Calendar.** Count the first eligible session of each month. See the
monthly ETF above for a quote-based target and an explicit catch-up window.

```python
def main(ctx):
    monthly = Trigger(1, "monthly", "NSE", holiday="next", open_offset_seconds=300)
    for decision in ctx.cadence(monthly).run_clock(observe):
        print(decision["status"])
```

**Event.** Dispatch one fresh price event supplied in `ctx.params["event"]`.
The producer supplies `kind` (`price`), a stable `producer` and `event_id`,
and a timezone-aware `occurred_at`. This example needs an existing event
source. It does not subscribe to a feed.

```python
def main(ctx):
    events = ctx.cadence(Trigger(1, "event", "NSE", event_kind="price"))
    print(events.dispatch(observe, data=ctx.params["event"])["status"])
```

Cadence derives trigger keys and filters duplicates. Keep callbacks pure
so a retry can use the frozen snapshot and state. See the recovery steps
below for an interrupted decision.

### Entry and request checks

- `ctx.positive_int("lots", default=1)` and `ctx.positive_number("enter_above")`
  validate setup values. Both reject booleans.
- `ctx.entry_deadline("NFO", exit_by="15:10", close_buffer_seconds=300)`
  returns the earlier verified cutoff or chosen IST time during the entry
  window. Otherwise it prints the reason and returns `None`.
- `ctx.ready_book()` returns the book only for known ownership without
  pending work. Pass `require_fresh=True` to exclude positions with open
  quantities, unresolved rows and any option run, including a prior exit.
- `ctx.owned_cnc_quote(symbol)` returns an EQ quote with verified long
  units, including zero on a known flat book. A failed check returns
  `None`. Use a latest-quote cadence for freshness. `cnc_target(quote, quantity)`
  builds an absolute proposal from the frozen input.
- `ctx.report_execution(request, exit_at=deadline)` prints request status,
  waits up to 90 seconds or the optional earlier deadline and returns a
  child exit code. Zero means the request reached `executed`. Verify actual
  fills separately in the strategy book or option run.
  A polling timeout raises `TimeoutError`. Inspect that same request with
  `ctx.run.execution_request(request_id)` before considering another action.

### Durable session decisions

For a hosted market session with the trade capability, choose one proposal
path for the whole session. The decision ledger assigns evaluation IDs.
Mixing it with direct `ctx.propose` calls in that session is refused.

```python
from kite_algo_worker.decisions import checkpoint, decide, request_decision_execution

def process_slot(ctx, slot, frozen_input):
    def compute(observation):
        count = observation["state"].get("count", 0)
        # A target has target_kind and payload. A missing target records a no-op.
        return {"next_state": {"count": count + 1},
                "proposal": observation["snapshot"].get("target")}

    return decide(ctx, trigger_key=f"slot:{slot}", snapshot=frozen_input,
                  watermark={"slot": slot}, callback=compute)

def request_if_validated(ctx, decision):
    if (decision.get("proposal_result") or {}).get("status") == "validated":
        return request_decision_execution(ctx, decision)
```

Keep `compute` side-effect free. It can run again after a crash. The server
retains the original inputs, decision time and state revision. Version 1
accepts JSON objects up to 64 KiB for state, 256 KiB each for input and
proposal, and 8 KiB for the watermark. Use stable trigger keys of 1–256
printable ASCII characters without spaces. Never include credentials.

On restart, inspect `checkpoint(ctx)`. A pending trigger blocks new decisions.
Retry `decide` with the original trigger, snapshot and watermark only while
the input and hosted authority remain valid. An incompatible version or
changed attempt requires reconciliation. The backend never mints another
run to deliver pending work.

Request execution separately when the strategy intends it. If the response
is lost, repeating `request_decision_execution(ctx, decision)` uses the
same evaluation and plan key. A request may await approval. Check
`ctx.owned_work()` for confirmed fills.

## External workers

A process you run yourself (`create_run` / `attach_run`, then the order
helpers below). Everything after this point documents the full client.

## Package status and install

```bash
python3 -m pip install kite-algo-worker==0.15.1
```

Extras:

```bash
python3 -m pip install "kite-algo-worker[dataframe]==0.15.1"
python3 -m pip install "kite-algo-worker[indicators]==0.15.1"
```

- base SDK: HTTP/WebSocket clients, typed models, order helpers
- `dataframe` extra: adds `pandas` + `numpy` for `candles_to_df(...)` and `ohlcv_arrays(...)`
- `indicators` extra: adds dataframe dependencies plus the indicator stack and optional `numba`

Pin to an immutable version in production.

### Hosted runner profile

Code pasted into the hosted strategy runner does not pick its own dependencies. It
runs under exactly one documented profile, `hosted-python-dataframe-indicators`
(Python 3.14, `python:3.14-slim`), which has the base SDK plus the `dataframe` and
`indicators` extras installed at image build time — that is, `pandas`, `numpy` and
`numba` are importable, and `kite_algo_worker.indicators` works. There is no
runtime `pip install`.

The same profile is what `POST /api/strategies/readiness` reports: a `main(ctx)`
compatibility check plus a static import check against that package list, with
guarded optional imports and dynamic imports reported as `unknown` rather than as
a pass. Server-side indicators (`POST /worker/indicators`) need no local
numerical stack at all.

### Governed execution (hosted strategies)

A hosted strategy's proposal is inert until execution is requested, and the
strategy's **authorization mode** decides what happens next:

```python
plan = ctx.propose(payload)["plan"]                        # frozen, places nothing
request = ctx.request_execution(plan["plan_id"],           # durable + idempotent
                                idempotency_key="eval-42-attempt-1")
if request["status"] == "awaiting_approval":
    ...  # the account owner reviews it in the app; nothing executes meanwhile
```

- `request_execution(plan_id, idempotency_key=...)` records one durable request
  per `(plan, key)`. Repeating the same call returns the same request; reusing
  the key for different content is refused.
- `approval_based` (the default) waits for the owner's decision.
  `autonomous` queues immediately **only** under a current owner-issued grant
  bound to this strategy's version, source, account, environment and recorded
  policy. The child cannot create or widen that grant.
- `list_execution_requests(...)` / `get_execution_request(...)` report the
  durable state (`awaiting_approval`, `queued`, `dispatching`, `executed`,
  `refused`, `rejected`, `dispatch_unresolved`) with a named refusal reason.
- `get_owned_work(...)` returns the strategy's own filled book plus its pending
  execution work with coverage/freshness; use it before sending an adjustment
  again. An unpublished book is reported as unknown, never as flat.
- On the hosted raw surface (`place_order`, `place_basket`, brackets, order
  cancel/modify, `exit_run`) a hosted child is refused with
  `HOSTED_RAW_MUTATION_FORBIDDEN`: those are governed actions now. External
  worker runs keep the existing contract unchanged.

## Quick reference

| Family | Primary calls |
| --- | --- |
| Connection + liveness | `AlgoWorkerConfig`, `KiteAlgoWorkerClient`, `health()`, `heartbeat(...)` |
| Run lifecycle | `create_run(...)`, `get_run(...)`, `RunConfig`, `client.run(...)`, `ManagedRun`, `claim_session(...)`, `release_session(...)`, `run_heartbeat(...)` |
| Funds + run state | `get_funds(...)`, `get_run_funds(...)`, `get_run_health_snapshot(...)` |
| Market data | `resolve_ticker(...)`, `search_tickers(...)`, `get_quotes(...)`, `stream_ticks(...)`, `get_candles(...)`, `stream_candles(...)`, `get_historical_candles(...)` |
| Order types | equity/option market, limit, SL, SL-M across regular, AMO, CO, iceberg, auction varieties |
| Order placement | `preview_order(...)`, `preview_order_snapshot(...)`, `place_order(...)`, `cancel_order(...)`, `modify_order(...)`, order builders |
| Basket execution | `preview_basket(...)`, `preview_basket_snapshot(...)`, `place_basket(...)` |
| Investment data (read-only) | `get_market_calendar(...)`, `get_market_calendar_status(...)`, `get_index_constituents(...)`, `get_index_constituent_status(...)`, `get_account_portfolio(...)` and their `*_snapshot(...)` typed variants |
| Fundamentals (0.8.0) | `get_fundamentals_features(...)`, `get_fundamentals_status(...)`, `get_fundamentals_statements(...)`, `refresh_fundamentals(...)`, `export_fundamentals_csv(...)` |
| Execution recovery | `get_order_history(...)`, `list_baskets(...)`, `get_basket(...)`, `list_execution_events(...)`, `stream_execution_events(...)` |
| Bracket lifecycle | `create_bracket(...)`, `list_brackets(...)`, `get_bracket(...)`, `cancel_bracket(...)` |
| Async parity | `AsyncKiteAlgoWorkerClient` supports the same worker HTTP operations as `KiteAlgoWorkerClient`; async streams use `async for` |
| Safety + protection | `safety_check(...)`, `BackendProtection`, `update_backend_protection(...)`, `patch_risk(...)` |
| Grouped P&L + monitoring | `get_run_pnl(...)`, `stream_run_pnl(...)`, `list_timeline(...)`, `log_decision_event(...)`, `stream_timeline(...)` |
| Options namespace | `client.options.*`, resolver helpers, options run lifecycle |
| GTT helpers | `place_gtt(...)`, `list_gtts()`, `get_gtt(...)`, `modify_gtt(...)`, `delete_gtt(...)` |
| Exits + recovery | `exit_run(...)`, `wait_for_history(...)`, `warmup_history(...)`, polling helpers |
| Governed execution | `submit_proposal(...)`, `request_execution(...)`, `list_execution_requests(...)`, `get_execution_request(...)`, `get_owned_work(...)` |

## Connection and authentication

### AlgoWorkerConfig

The connection settings for the Kite Algo worker API.

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `base_url` | `str` | yes | Backend URL, e.g. `http://localhost:18777` |
| `token` | `str` | yes | Worker token, sent as `Authorization: Bearer <token>` |
| `timeout` | `float` | no | HTTP timeout in seconds (default `10.0`) |
| `api_prefix` | `str` | no | API prefix (default `/api/algo-workers`) |

### Client initialization

```python
from kite_algo_worker import AlgoWorkerConfig, KiteAlgoWorkerClient

client = KiteAlgoWorkerClient(AlgoWorkerConfig(
    base_url="http://localhost:18777",
    token="kwa_...",
))
```

### Environment variables

| Variable | Purpose | Default |
| --- | --- | --- |
| `KITE_ALGO_API_BASE` | Backend base URL | `http://localhost:18777` |
| `KITE_ALGO_WORKER_TOKEN` | Worker token | required |
| `KITE_ALGO_ACCOUNT_SCOPE` | Account scope, e.g. `kite:paper-a` or `kite:<broker_id>` | `kite:paper-a` |
| `KITE_ALGO_EXECUTION_MODE` | `dry_run`, `paper`, or `live` | `dry_run` |
| `KITE_ALGO_ENABLE_LIVE` | Live-mode acknowledgement | unset (refuses live without it) |
| `KITE_ALGO_TIMEOUT` | HTTP timeout seconds | `10` |

**Live-mode gate:** The worker refuses live execution unless `KITE_ALGO_ENABLE_LIVE=1` is set. This is an intentional safety guard.

### Health check

```python
client.health()
# Returns: {"status": "healthy"}
```

## Run lifecycle

Every worker strategy operates under one stable `strategy_run_id` per lifecycle. The backend owns run identity, execution mode, attribution, and exit state.

### Two lifecycle styles

| Style | When to use | Session handling |
| --- | --- | --- |
| **Raw client** | Simple scripts, one-shot tasks, full manual control | You manage everything explicitly |
| **Managed lifecycle** | Long-running workers, session-aware flows | `client.run(...)` manages claim/heartbeat/release |

Both styles are valid and fully supported. The managed lifecycle is recommended for longer-lived workers because it handles session plumbing, but it never hides trading decisions.

---

### Raw-client lifecycle

```python
from kite_algo_worker import AlgoWorkerConfig, KiteAlgoWorkerClient, equity_market_order

client = KiteAlgoWorkerClient(AlgoWorkerConfig(
    base_url="http://localhost:18777",
    token="kwa_...",
))

# 1. Verify connectivity
client.health()

# 2. Create or recover the run
run = client.create_run(
    strategy_run_id="run_basic_equity_001",
    template_id="basic-equity",
    account_scope="kite:paper-a",
    execution_mode="paper",
    metadata={"strategy_family": "indicator_strategy", "strategy_name": "Basic Equity"},
)

# 3. Place an order
order = equity_market_order("INFY", "BUY", 1)
result = client.place_order(
    run["strategy_run_id"], order,
    idempotency_key="run_basic_equity_001:entry:001",
)

# 4. Read grouped P&L
pnl = client.get_run_pnl("run_basic_equity_001")
print(pnl["totals"]["net_pnl"])

# 5. Exit when done
client.exit_run("run_basic_equity_001", reason="strategy complete", idempotency_key="run_basic_equity_001:exit:001")
```

### create_run(...)

Creates a strategy run or recovers an existing one by `strategy_run_id`.

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `template_id` | `str` | yes | Strategy template identifier |
| `account_scope` | `str` | yes | Account scope, e.g. `kite:paper-a` |
| `execution_mode` | `str` | yes | `dry_run`, `paper`, or `live` |
| `strategy_run_id` | `str` | no | Stable run ID; generated if omitted |
| `summary_fields` | `list[dict]` | no | Display fields for the frontend run card |
| `risk_schema` | `list[dict]` | no | Editable risk controls shown in the frontend |
| `allowed_actions` | `list[str]` | no | Allowed worker actions (default: `["edit_risk", "exit_strategy"]`) |
| `runtime_state` | `dict` | no | Initial runtime state, e.g. `{"risk": {...}}` |
| `metadata` | `dict` | no | Strategy metadata; live runs must include `strategy_family`, `strategy_name`, `entry_surface` |
| `backend_protection` | `BackendProtection` | no | Optional backend-owned protection object |

**Response shape:**

```json
{
  "strategy_run_id": "run_basic_equity_001",
  "status": "open",
  "execution_mode": "paper",
  "account_scope": "kite:paper-a",
  "runtime_state": {"risk": {...}},
  "metadata": {"strategy_family": "...", "strategy_name": "..."}
}
```

### get_run(...)

Recover the backend-owned run state after restarts.

```python
run = client.get_run("run_basic_equity_001")
```

Returns the full run payload including `status`, `execution_mode`, `runtime_state`, `metadata`, and health fields.

### Managed lifecycle

For longer-lived workers, use `RunConfig`, `client.run(...)`, and `ManagedRun`.

```python
from kite_algo_worker import AlgoWorkerConfig, KiteAlgoWorkerClient, RunConfig, equity_market_order

client = KiteAlgoWorkerClient(AlgoWorkerConfig(
    base_url="http://localhost:18777",
    token="kwa_...",
))

config = RunConfig(
    strategy_run_id="run_managed_001",
    template_id="managed-demo",
    account_scope="kite:paper-a",
    execution_mode="paper",
)

with client.run(config) as run:
    safety = run.safety_check()
    if not safety.can_trade:
        raise SystemExit(f"Blocked: {', '.join(safety.blocking_reasons) or safety.run_status}")

    run.place_order(
        equity_market_order("INFY", "BUY", 1),
        idempotency_key=f"{run.run_id}:entry:001",
        safety_token=safety.safety_token,
    )

    run.heartbeat(metrics={"last_signal": "entry-001"})
```

**What `client.run(...)` does:**
- claims the worker session (if `claim_session=True`)
- optionally sends an initial heartbeat (if `heartbeat_on_enter=True`)
- yields a `ManagedRun` bound to the session
- releases the session on exit (if `release_on_exit=True`)

**What `ManagedRun` does NOT do:**
- it does NOT auto-exit your strategy
- it does NOT auto-call `safety_check()`
- it does NOT make trading decisions

### Session management (raw client)

If you prefer full control, manage sessions explicitly:

```python
claim = client.claim_session("run_basic_equity_001")
nonce = claim["worker_session_nonce"]

client.run_heartbeat("run_basic_equity_001", session_nonce=nonce)

client.release_session("run_basic_equity_001", session_nonce=nonce)
```

## Funds and run state

### get_funds(...)

Account-level funds for the token's account scope. For paper runs this comes from the paper runtime account. For live runs this comes from broker margins through the backend-controlled live Kite session.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `mode` | `str` | no | `"paper"` (default) or `"live"` |
| `account_scope` | `str` | no | Override the token's default account scope |

**Response shape:**

```json
{
  "available": {"cash": 100000.0, "collateral": 0.0, "intraday_payin": 0.0},
  "utilized": {"debits": 0.0, "exposure": 0.0, "m2m": 0.0, "option_premium": 0.0, "span": 0.0, "holding_sales": 0.0, "turnover": 0.0},
  "net": 100000.0
}
```

```python
funds = client.get_funds(mode="paper")
print(funds["net"])
```

### get_run_funds(strategy_run_id)

Run-level usage derived from backend-owned grouped P&L legs plus optional allocation caps.

```python
run_funds = client.get_run_funds("run_basic_equity_001")
remaining = run_funds.get("strategy", {}).get("allocation", {}).get("remaining")
```

**Response shape:**

```json
{
  "strategy": {
    "allocation": {
      "cap": null,
      "cap_inr": null,
      "usage_gross_exposure": 0.0,
      "remaining": null
    }
  }
}
```

If run metadata includes `allocation_cap` or `allocation_cap_inr`, remaining is computed using current gross exposure as the usage basis.

### get_run_health_snapshot(strategy_run_id)

Operational health for a specific run.

```python
snapshot = client.get_run_health_snapshot("run_basic_equity_001")
print(snapshot.health_status, snapshot.session_status, snapshot.recovery_action_required)
```

**Response fields:** `strategy_run_id`, `status`, `execution_mode`, `account_scope`, `heartbeat_age_sec`, `health_status`, `session_status`, `recovery_status`, `recovery_action_required`, `worker_session_claimed_at`, `last_heartbeat_at`.

## Market data

All market data is backend-owned. Workers never open their own broker websocket connections.

### resolve_ticker(...) / search_tickers(...)

```python
instrument = client.resolve_ticker("NSE:INFY")
results = client.search_tickers("NIFTY", exchange="NFO", limit=20)
```

### get_quotes(...)

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `instruments` | `list[str\|int]` | yes | Instrument tokens or `EXCH:SYMBOL` strings |
| `mode` | `str` | no | `"quote"` (full), `"ltp"` (last price only), `"full"` (all fields) |

**Response:** a `quotes` dict keyed by instrument identifier, each containing last_price, ohlc, depth, volume, etc.

```python
quotes = client.get_quotes(["NSE:INFY", "NSE:RELIANCE"], mode="quote")
print(quotes["quotes"]["NSE:INFY"]["last_price"])
```

### get_candles(...)

Reads the worker's recent live/cache candle surface. It is not the full
historical-data API; daily warmups such as `interval="day", lookback=366` may be
empty/stale when no live daily cache exists. Use `get_historical_candles(...)`
for historical daily/intraday ranges.

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `symbol_or_token` | `str\|int` | yes | Instrument symbol or token |
| `interval` | `str` | no | Candle interval (default `"5minute"`) |
| `lookback` | `int` | no | Number of recent candles (default `50`) |

**Response:** `candles` list, optional `current` in-progress candle, `is_stale` flag.

```python
candles = client.get_candles("NSE:INFY", interval="5minute", lookback=20)
for c in candles["candles"]:
    print(c["open"], c["high"], c["low"], c["close"])
```

### get_historical_candles(...)

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `symbol_or_token` | `str\|int` | yes | Instrument |
| `timeframe` | `str` | no | `"day"`, `"5minute"`, etc. |
| `from_date` | `str` | no | ISO 8601 start |
| `to_date` | `str` | no | ISO 8601 end |
| `lookback_days` | `int` | no | Convenience range in days when `from_date` is omitted |
| `ingest` | `bool` | no | Trigger background ingestion for missing DB ranges |
| `passthrough` | `bool` | no | Fetch directly from Kite via the controlled system session |

**Response:** `candles`, `source` (e.g. `"db"`, `"kite_passthrough"`), `ingestion` metadata.

```python
history = client.get_historical_candles(
    "NSE:INFY", timeframe="day",
    lookback_days=366,
    passthrough=True,
)
```

### Streaming

```python
# Real-time tick stream (SSE)
for event in client.stream_ticks(["NSE:INFY"], mode="quote"):
    for tick in event.get("ticks", []):
        print(tick["last_price"])

# Real-time candle stream (SSE)
for event in client.stream_candles("NSE:INFY", interval="5minute"):
    candle = event.get("current") or event
    if candle:
        print(candle["close"], candle["is_complete"])
```

## Order types

### Order type reference

| order_type | Required fields | Optional fields | Notes |
| --- | --- | --- | --- |
| `MARKET` | exchange, tradingsymbol, transaction_type, product, quantity | disclosed_quantity, market_protection | Default variety is `regular` |
| `LIMIT` | ...plus `price` | disclosed_quantity | |
| `SL` | ...plus `price`, `trigger_price` | disclosed_quantity | |
| `SL-M` | ...plus `trigger_price` | disclosed_quantity, market_protection | `price` is `0` or omitted |

### Variety reference

| variety | Behavior | Extra fields |
| --- | --- | --- |
| `regular` | Standard day order | — |
| `amo` | After-market order, placed outside market hours | — |
| `co` | Cover order with mandatory stoploss | `squareoff`, `stoploss`, `trailing_stoploss` |
| `iceberg` | Sliced large order | `iceberg_legs` (2–10), `iceberg_quantity` |
| `auction` | Auction participation | `auction_number` |

### Product guide

| product | Applicable to |
| --- | --- |
| `CNC` | Equity delivery |
| `MIS` | Intraday equity and F&O |
| `NRML` | F&O carry-forward |
| `MTF` | Margin trading facility (equity) |

### Validity guide

| validity | Meaning | Extra field |
| --- | --- | --- |
| `DAY` | Valid for the day (default) | — |
| `IOC` | Immediate or cancel | — |
| `TTL` | Time-to-live in minutes | `validity_ttl` (1–365) |

### Field constraints

- `quantity` must be a positive integer
- `price` is required for `LIMIT` and `SL`; omit or `0` for `MARKET` and `SL-M`
- `trigger_price` is required for `SL` and `SL-M`
- `disclosed_quantity` cannot exceed `quantity`
- `market_protection` allowed only for `MARKET` and `SL-M`; values: `-1` or `0..100`
- `iceberg_legs`: `2..10`
- AMO cannot be combined with iceberg
- CO orders require `squareoff` and `stoploss`; `trailing_stoploss` is optional

**Never send `tag`, `tags`, or `attribution`.** The backend injects attribution metadata.

## Order placement

### preview_order(...)

Dry-run order validation without placing.

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| strategy_run_id | `str` | yes | Run identifier |
| order | `dict` | yes | Order payload dict |
| metadata | `dict` | no | Signal/context metadata |

```python
preview = client.preview_order(
    "run_basic_equity_001",
    {"exchange": "NSE", "tradingsymbol": "INFY", "transaction_type": "BUY",
     "variety": "regular", "product": "CNC", "order_type": "MARKET", "quantity": 1},
)
```

**Response:** margin estimate, charges breakdown, validation warnings.

### preview_order_snapshot(...) / preview_basket_snapshot(...)

Typed variants of the preview endpoints. They call the same raw preview methods, validate the response into an `OrderPreview` model, and **never submit orders** — the backend preview endpoints are dry-run only.

`paper` remains the durable simulated execution mode: it keeps isolated orders, trades, positions, funds, grouped run P&L, and journal-visible strategy attribution under the selected paper account scope without calling broker write APIs.

```python
from kite_algo_worker import AlgoWorkerConfig, KiteAlgoWorkerClient

client = KiteAlgoWorkerClient(AlgoWorkerConfig(base_url="http://localhost:18777", token="kwa_..."))

preview = client.preview_order_snapshot(
    "run_basic_equity_001",
    {"exchange": "NSE", "tradingsymbol": "INFY", "transaction_type": "BUY",
     "variety": "regular", "product": "CNC", "order_type": "MARKET", "quantity": 1},
)
contract = preview.preview.cost_contract
print(contract.margin_required, contract.total_charges)

basket_preview = client.preview_basket_snapshot(
    "run_basic_equity_001",
    [{"exchange": "NSE", "tradingsymbol": "INFY", "transaction_type": "BUY",
      "variety": "regular", "product": "CNC", "order_type": "MARKET", "quantity": 1}],
    all_or_none=True,
)

# Async client mirrors the same helpers:
# preview = await async_client.preview_order_snapshot("run_basic_equity_001", order)
# preview = await async_client.preview_basket_snapshot("run_basic_equity_001", orders)
```

Raw `preview_order(...)` / `preview_basket(...)` still return plain dictionaries for backward compatibility.

**Itemized costs (`CostContract.itemized`)**: an `ItemizedCharges` model with optional float components — `brokerage`, `exchange_transaction_charge`, `stt`, `stamp_duty`, `sebi_charge`, `gst`. Unknown future charge keys returned by the server are preserved in `raw` and round-trip through `model_dump()`. Absent components stay `None` and are never reported as zero.

**DP charge availability**: `dp_charge` is a float only when the backend could compute the depository charge. An absent or unavailable DP charge stays `None` (never `0.0`) and `dp_charge_status` explains why — e.g. `"unavailable"` or `"estimated"`. Treat `dp_charge is None` as "no DP charge information", not "no DP charge".

### place_order(...)

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| strategy_run_id | `str` | yes | Run identifier |
| order | `dict` | yes | Order payload |
| idempotency_key | `str` | yes | Deterministic key to prevent duplicates |
| metadata | `dict` | no | Signal/context metadata |
| safety_token | `str` | no | Token from `safety_check()` (managed lifecycle) |
| session_nonce | `str` | no | From `claim_session()` (raw-client managed session) |

```python
result = client.place_order(
    "run_basic_equity_001",
    {"exchange": "NSE", "tradingsymbol": "INFY", "transaction_type": "BUY",
     "variety": "regular", "product": "CNC", "order_type": "MARKET", "quantity": 1},
    idempotency_key="run_basic_equity_001:entry:001",
)
```

**Response:** order acceptance payload including `order_id` and `status`.

**Idempotency:** Use deterministic keys per intent (e.g. `"run_id:entry:symbol:bar_index"`). Replaying the same key returns the original result without placing a duplicate order.

### cancel_order(...) / modify_order(...) / inspection

```python
client.cancel_order("run_basic_equity_001", "250508000001")
client.modify_order("run_basic_equity_001", "250508000001", {"quantity": 2})
orders = client.list_orders("run_basic_equity_001")
trades = client.list_trades("run_basic_equity_001")
```

## Basket execution

Place multiple orders as a single basket.

### preview_basket(...)

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| strategy_run_id | `str` | yes | Run identifier |
| orders | `list[dict]` | yes | List of order payloads |
| metadata | `dict` | no | Context metadata |
| all_or_none | `bool` | no | If `True`, all legs must be valid (default `False`) |

### place_basket(...)

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| strategy_run_id | `str` | yes | Run identifier |
| orders | `list[dict]` | yes | List of order payloads |
| idempotency_key | `str` | yes | Deterministic basket key |
| metadata | `dict` | no | Context metadata |
| all_or_none | `bool` | no | Require all legs to succeed |
| dry_run | `bool` | no | Preview only, do not place |
| safety_token | `str` | no | From `safety_check()` |
| session_nonce | `str` | no | From `claim_session()` |

```python
from kite_algo_worker import equity_market_order

basket = client.place_basket(
    "run_basic_equity_001",
    [
        equity_market_order("INFY", "BUY", 1),
        equity_market_order("RELIANCE", "BUY", 1),
    ],
    idempotency_key="run_basic_equity_001:basket:001",
    all_or_none=True,
)
```

**Response:** basket acceptance with per-leg results.

**Guardrails:**
- `all_or_none=True` means the entire basket is rejected if any leg fails validation
- `dry_run=True` previews the basket without placing any orders — useful for live operations
- Basket keys should be as deterministic as single-order keys

### Execution recovery and brackets

The acceptance response is not durable execution truth. After a restart,
recover backend-owned state from order history, basket/bracket snapshots, and
cursor-based execution events:

```python
baskets = client.list_baskets_snapshot("run_basic_equity_001")
events = client.list_execution_events_snapshot("run_basic_equity_001", after_cursor=0)

for basket in baskets.baskets:
    print(basket.basket_execution_id, basket.status)

for event in events.events:
    print(event.cursor, event.event_type)
```

Bracket lifecycle helpers are `create_bracket(...)`, `list_brackets(...)`,
`get_bracket(...)`, and `cancel_bracket(...)`. Use `get_order_history(...)` to
inspect broker transitions rather than inferring fills from an intent response.
The equivalent async stream uses `async for`:

```python
async for event in async_client.stream_execution_events(
    "run_basic_equity_001", after_cursor=events.last_cursor
):
    print(event["event_type"])
```

`export_fundamentals_csv(...)` returns the server-generated CSV text; callers
choose whether and where to write it.

## Safety and protection

### safety_check(strategy_run_id)

Gatekeeper for guarded trade actions. Must be called before placing orders in managed-lifecycle or session-aware flows.

**Response fields:**

| Field | Type | Description |
| --- | --- | --- |
| `can_trade` | `bool` | Whether the run is allowed to trade |
| `safety_token` | `str\|null` | Opaque token; pass to the guarded action if present |
| `token_expires_at` | `str\|null` | ISO 8601 expiry of the safety token |
| `blocking_reasons` | `list[str]` | Human-readable reasons why trading is blocked |
| `run_status` | `str` | Current run status |
| `generic_protection` | `dict` | Backend protection state |
| `options_protection` | `dict` | Options-specific protection state |
| `evaluated_at` | `str` | ISO 8601 timestamp |

### Safety flow

```python
# Raw-client flow
claim = client.claim_session("run_managed_001")
safety = client.safety_check("run_managed_001")

if not safety.can_trade:
    raise SystemExit(f"Blocked: {safety.blocking_reasons}")

client.place_order(
    "run_managed_001",
    equity_market_order("INFY", "BUY", 1),
    idempotency_key="run_managed_001:entry:001",
    safety_token=safety.safety_token,
    session_nonce=claim["worker_session_nonce"],
)
```

**Token expiry:** If a `safety_token` is rejected (expired), reacquire it via a new `safety_check()` call. Do not retry with the stale token.

### BackendProtection objects

```python
from kite_algo_worker import BackendProtection, BasketProtection, OperationalProtection, ProtectedPosition

protection = BackendProtection(
    positions=[
        ProtectedPosition(
            symbol="NSE:INFY", product="CNC", side="BUY",
            quantity=1, entry_price=1500.0, stoploss_pct=2.0,
        )
    ],
    basket=BasketProtection(stoploss_pct=4.0),
    operations=OperationalProtection(exit_on_worker_stale=True, worker_stale_sec=300),
)
```

**Protection constraints:**
- `product`: `CNC`, `MIS`, or `NRML`
- `side`: `BUY` or `SELL`
- quantities and prices must be positive
- stale-worker limit: `30..86400` seconds
- MIS squareoff buffer: `0..3600` seconds

### update_backend_protection(...) / patch_risk(...)

```python
client.update_backend_protection("run_managed_001", protection, reason="rebalance")
client.patch_risk("run_managed_001", {"stop_loss_pct": 1.0}, reason="volatility adjustment")
```

## Grouped P&L and monitoring

### get_run_pnl(strategy_run_id)

Backend-owned grouped run P&L snapshot.

```python
pnl = client.get_run_pnl("run_managed_001")
print(pnl["totals"]["net_pnl"])
```

**Response fields:**

| Field | Description |
| --- | --- |
| `totals` | `net_pnl`, `gross_pnl`, `charges`, `brokerage`, `taxes` |
| `legs` | Per-leg breakdown (empty for dry_run) |
| `is_stale` | `True` if the backend cannot fully confirm live marks |

`dry_run` returns zero totals and no legs. `paper` returns grouped paper run P&L. `live` returns grouped attributed live P&L with charges and live-leg breakdown.

### stream_run_pnl(strategy_run_id, interval_seconds=1.0)

SSE stream of grouped run-level P&L updates.

```python
for update in client.stream_run_pnl("run_managed_001", interval_seconds=1.0):
    print(update["totals"]["net_pnl"])
```

### list_timeline(strategy_run_id, **params)

Worker-visible run event history.

| Parameter | Type | Description |
| --- | --- | --- |
| `after_cursor` | `int` | Paginate after this cursor |
| `limit` | `int` | Max events to return |
| `event_kind` | `str` | Filter: `"execution"`, `"decision"`, `"protection"` |

```python
timeline = client.list_timeline_snapshot("run_managed_001", limit=20)
for event in timeline.events:
    print(event.event_type, event.summary)
```

### log_decision_event(strategy_run_id, **payload)

Record a worker decision to the backend-owned timeline.

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `event_type` | `str` | yes | e.g. `"signal.generated"`, `"risk.updated"` |
| `summary` | `str` | yes | One-line description |
| `details` | `dict` | no | Structured context |
| `related_resource_type` | `str` | no | Linked resource type |
| `related_resource_id` | `str` | no | Linked resource ID |

```python
client.log_decision_event(
    "run_managed_001",
    event_type="signal.generated",
    summary="EMA crossover detected on INFY 5min",
    details={"symbol": "INFY", "fast_ema": 1450.1, "slow_ema": 1448.3},
)
```

### stream_timeline(strategy_run_id, **params)

SSE stream of timeline events.

```python
for event in client.stream_timeline("run_managed_001"):
    print(event["event_type"], event.get("summary"))
```

## Investment data (read-only)

`get_market_calendar(...)`, `get_market_calendar_status(...)`, `get_index_constituents(...)`, `get_index_constituent_status(...)`, and `get_account_portfolio(...)` are **read-only observation endpoints**. They expose official reference data and coherent account snapshots; calling them never enables live execution, never places orders, and never mutates backend state. Live trading still requires the explicit `KITE_ALGO_ENABLE_LIVE=1` gate and a `live` execution-mode run.

Every method has a typed `*_snapshot(...)` variant built on `RawModelMixin`: known fields are typed, unknown additive server fields are preserved in `raw` and round-trip through `model_dump()`.

### Market calendar and status

```python
calendar = client.get_market_calendar_snapshot("2026-09-01", "2026-12-31", exchange="NSE", segment="CM")
for session in calendar.sessions:
    print(session.session_date, session.session_type, session.opens_at, session.closes_at)

status = client.get_market_calendar_status_snapshot(exchange="NSE", segment="CM")
print(status.active_calendar_version, status.coverage_start, status.coverage_end, status.complete)
```

- Coverage comes exclusively from the active immutable calendar version. If a requested range is uncovered, the backend returns `503 CALENDAR_RANGE_UNCOVERED` and the SDK raises `CalendarRangeUncoveredError` — an uncovered date is never inferred to be a holiday.
- `get_market_calendar_status_snapshot(...)` reports `complete` and `expiry_warning` (true when coverage ends within 45 days) plus refresh-state fields, so workers can distinguish "backend can serve this range" from "coverage is about to expire".

### Index constituents and status

```python
snapshot = client.get_index_constituents_snapshot("Nifty500")
for member in snapshot.members:
    print(member.tradingsymbol, member.instrument_token, member.exchange)

index_status = client.get_index_constituent_status_snapshot("Nifty500")
print(index_status.complete, index_status.actual_member_count, index_status.next_attempt_at)
```

Status is per source list: success for `Nifty500` implies nothing about `Nifty50` or `NiftyBank`.

### Account portfolio

```python
portfolio = client.get_account_portfolio_snapshot()  # or account_scope="kite:paper-a"
print(portfolio.coherent, portfolio.coherence_skew_ms, len(portfolio.holdings), len(portfolio.net_positions))
funds = portfolio.mutual_funds  # holdings, sips, orders
if funds.get("available"):
    print(sum(row["value"] for row in funds["holdings"]))
```

Mutual fund data is view-only and up to five minutes old. `available: False` means Kite did not answer, not that there are no funds.

A portfolio snapshot is evidence about the broker account at a point in time. It is not strategy ownership, not durable P&L history, and not an execution capability.

### Data-unavailable errors

Read surfaces fail closed with typed errors instead of fabricating data:

| Error | Raised when |
| --- | --- |
| `WorkerDataUnavailableError` | A 503 response with `CALENDAR_UNAVAILABLE` or `PORTFOLIO_SNAPSHOT_UNAVAILABLE` |
| `CalendarRangeUncoveredError` | A 503 response with `CALENDAR_RANGE_UNCOVERED` (subclass of `WorkerDataUnavailableError`) |
| `UnsupportedSchemaVersionError` | A 422 response with `UNSUPPORTED_SCHEMA_VERSION` (subclass of `BrokerValidationError`) |
| `AuthError` / `PermissionDeniedError` | 401 / 403 responses (unchanged) |

Every `KiteAlgoWorkerError` exposes `status_code`, `response_body`, and a normalized `rejection_reason` taken from `response_body["rejection_reason"]` or `response_body["detail"]["rejection_reason"]`.

```python
from kite_algo_worker import CalendarRangeUncoveredError, KiteAlgoWorkerClient

try:
    calendar = client.get_market_calendar_snapshot("2024-01-01", "2024-03-31")
except CalendarRangeUncoveredError as exc:
    print(exc.status_code, exc.rejection_reason)  # 503 CALENDAR_RANGE_UNCOVERED
```

## Fundamentals (0.8.0)

Screener.in-sourced company fundamentals, acquired, stored, and refreshed by the Kite Algo server. Consumers never scrape; they call the SDK. Responses are typed models carrying `schema_version`, `source: "screener"`, and `retrieved_at`.

```python
from datetime import datetime, timezone

from kite_algo_worker import KiteAlgoWorkerClient, AlgoWorkerConfig

client = KiteAlgoWorkerClient(AlgoWorkerConfig(base_url="http://localhost:18777", token="kwa_..."))

# A single stock or an explicit list
features = client.get_fundamentals_features(symbols=["RELIANCE", "TCS"])
row = features.for_symbol("RELIANCE")   # case-insensitive lookup
print(row.ttm_revenue, row.quarterly_revenue_yoy_pct, row.promoter_holding_pct)

# A whole index universe (currently Nifty50 and Nifty500)
features = client.get_fundamentals_features(index="Nifty500")
print(len(features.features), features.missing_symbols)

# Freshness and completeness inspection before use
status = client.get_fundamentals_status(index="Nifty50")
if not status.fresh_within("RELIANCE", hours=24.0, now=datetime.now(timezone.utc)):
    run = client.refresh_fundamentals(symbols=["RELIANCE"], mode="incremental")
    print(run.symbols_changed, run.symbols_failed)

# Raw statement rows for one symbol
statements = client.get_fundamentals_statements("RELIANCE", dataset="quarterly")
for r in statements.rows:
    print(r["period_end"], r["metric_name"], r["numeric_value"])

# The async client mirrors every method:
# features = await async_client.get_fundamentals_features(index="Nifty50")
```

**Scope rule:** scoped methods take exactly one of `symbols` (one or many) or `index` (currently `Nifty50` and `Nifty500`). Passing both or neither raises `ValueError` before any network call. Reads support either index. On-demand refresh is capped after scope resolution at 50 symbols, so `Nifty50` can be refreshed explicitly while `Nifty500` is refreshed by the nightly scheduler.

**Models:** `FundamentalFeatures` (list of `FundamentalFeatureRow` plus `missing_symbols`), `FundamentalsStatus` (per-symbol `last_checked_at`/`last_success_at`/`last_error` plus `recent_runs`), `FundamentalsStatements`, and `FundamentalsSyncRun` (the only mutating response). Unknown additive server fields are preserved in `raw` and round-trip through `model_dump()`.

**Freshness is your policy:** the server stores derived features per symbol and reports `last_success_at` per symbol; apply your own staleness thresholds with `status.fresh_within(...)` before trusting data in time-sensitive strategies.

**Refresh economics and guardrails:** `refresh_fundamentals` is the only mutating fundamentals method and requires a worker token with `market:read`. The server sends HTTP conditional headers when the source provides validators and always uses a content fingerprint to avoid unchanged writes; screener.in currently omits ETag/Last-Modified on observed company pages, so fingerprints are the normal no-op path. Per-symbol failures are isolated, the resolved on-demand scope is capped at 50 symbols, and syncs are single-flighted — a second concurrent refresh raises `KiteAlgoWorkerError` with status `409` ("fundamentals sync already in progress"). The nightly scheduler refreshes every supported index universe at 02:00 IST.

**Read-only guarantee:** all `get_fundamentals_*` methods are observation-only and never enable live execution; the live-mode gate of the platform is unaffected.

## Options workflows

Worker options flows use the `client.options` namespace and resolver helpers. This keeps option selection backend-backed and avoids ad-hoc strike logic in every worker.

### Options session and market data

```python
client.options.ensure_session("NIFTY")
expiries = client.options.list_expiries("NIFTY")
chain = client.options.get_chain("NIFTY", expiry="current_week")
greeks = client.options.get_greeks("NIFTY", expiry="nearest")
```

### Resolver helpers

Backend-backed helpers that resolve contracts into `OptionExecutionLeg` payloads.

```python
from kite_algo_worker import (
    resolve_option_leg,
    resolve_offset_leg,
    resolve_delta_leg,
    resolve_spread,
    SpreadLegSelection,
    SpreadSpec,
)

# Single leg by explicit selection
leg = resolve_option_leg(
    client.options, underlying="NIFTY", product="MIS", expiry="current_week",
    selection={"option_type": "CE", "strike": 25000},
    transaction_type="BUY", lots=1,
)

# By offset from ATM
leg = resolve_offset_leg(
    client.options, underlying="NIFTY", product="MIS", expiry="current_week",
    option_type="CE", offset="ATM", transaction_type="BUY",
)

# By delta target
leg = resolve_delta_leg(
    client.options, underlying="NIFTY", product="MIS", expiry="current_week",
    option_type="CE", delta_target=0.30, transaction_type="SELL",
)

# Spread
spread = resolve_spread(
    client.options, underlying="NIFTY", product="MIS",
    spec=SpreadSpec(
        spread_type="vertical_call_spread", expiry="current_week",
        legs=[
            SpreadLegSelection(selection={"option_type": "CE", "moneyness": "ATM"}, transaction_type="SELL"),
            SpreadLegSelection(selection={"option_type": "CE", "moneyness": "+1_strike"}, transaction_type="BUY"),
        ],
    ),
)
```

**Important:** The resolver helpers construct payloads but do NOT auto-create runs or place trades. You still own the run creation and entry/exit decisions explicitly.

### Options run lifecycle

```python
# Create
option_run = client.options.create_run(
    strategy_name="Bull Call Spread",
    product="MIS",
    legs=[leg.model_dump(exclude_none=True) for leg in spread],
    protection={"stoploss_pct": 2.0},
)

# Preview entry
preview = client.options.preview_entry(option_run["strategy_run_id"])

# Enter (safety-checked)
enter_result = client.options.enter(
    option_run["strategy_run_id"],
    safety_token=safety.safety_token,
    session_nonce=run.session_nonce,
)

# Protection state
state = client.options.get_protection_state(option_run["strategy_run_id"])

# Exit
client.options.exit(option_run["strategy_run_id"])
```

## GTT helpers

Account-scoped GTT (Good Till Triggered) helpers. These are worker-safe backend passthrough calls — they do not create local state or hidden automation.

### place_gtt(...)

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `type` | `str` | yes | `"single"` or `"two-leg"` |
| `condition` | `dict` | yes | Trigger condition (exchange, tradingsymbol, trigger_values, last_price) |
| `orders` | `list[dict]` | yes | Orders to place when triggered |

**Response:** `trigger_id` (int).

```python
result = client.place_gtt_snapshot({
    "type": "single",
    "condition": {
        "exchange": "NSE", "tradingsymbol": "INFY",
        "trigger_values": [1450.0], "last_price": 1448.0,
    },
    "orders": [{
        "exchange": "NSE", "tradingsymbol": "INFY",
        "transaction_type": "BUY", "quantity": 1,
        "order_type": "LIMIT", "product": "CNC", "price": 1450.0,
    }],
})

trigger = client.get_gtt_snapshot(result.trigger_id)
print(trigger.id, trigger.status)
```

### list / get / modify / delete

```python
triggers = client.list_gtts()
client.get_gtt(123)
client.modify_gtt(123, {"condition": {"trigger_values": [1460.0], "last_price": 1455.0}})
client.delete_gtt(123)
```

## Exits and recovery

### exit_run(...)

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| strategy_run_id | `str` | yes | Run identifier |
| reason | `str` | no | Human-readable reason |
| idempotency_key | `str` | no | Deterministic exit key |
| dry_run | `bool` | no | Preview exit without placing orders (safe for live) |

```python
client.exit_run(
    "run_basic_equity_001",
    reason="target reached",
    idempotency_key="run_basic_equity_001:exit:target",
)
```

For live runs: use `dry_run=True` first to preview the exit without sending live orders.

### Recovery helpers

Small polling helpers for warmup and recovery flows.

```python
from kite_algo_worker import wait_for_history, warmup_history, wait_for_terminal_order_state

# Poll until historical candles are available
history = wait_for_history(client, "NSE:INFY", timeframe="day", attempts=10)

# Poll until minimum candle count for indicator warmup
history = warmup_history(client, "NSE:INFY", timeframe="5minute", min_candles=50)

# Poll until an order reaches a terminal state
order = wait_for_terminal_order_state(client, "run_basic_equity_001", "250508000001")
```

Additional helpers: `wait_for_fresh_candle(...)`, `wait_for_quotes(...)`, `preview_then_place_order(...)`.

### Typical restart flow

1. `get_run(strategy_run_id)` — recover backend-owned run state
2. `warmup_history(...)` or `get_historical_candles(...)` — rebuild data context
3. rebuild local indicator state from historical candles
4. reconnect `stream_ticks(...)`, `stream_candles(...)`, or `stream_run_pnl(...)`

## Order builder helpers

Thin convenience functions that produce standard order payloads. Use these instead of hand-writing full order dicts.

### Equity

```python
from kite_algo_worker import equity_market_order

equity_market_order("INFY", "BUY", 1)                         # CNC, NSE, regular
equity_market_order("INFY", "BUY", 1, product="MIS")           # intraday
equity_market_order("INFY", "BUY", 1, variety="amo")           # after-market
```

### Generic builders

```python
from kite_algo_worker import market_order, limit_order, sl_order, sl_m_order

market_order("NSE", "INFY", "BUY", "CNC", 1)
limit_order("NSE", "INFY", "BUY", "CNC", 1, price=1450.0)
sl_order("NSE", "INFY", "BUY", "CNC", 1, price=1450.0, trigger_price=1445.0)
sl_m_order("NSE", "INFY", "BUY", "CNC", 1, trigger_price=1445.0)
```

### Options and AMO

```python
from kite_algo_worker import option_market_order, amo_limit_order, amo_market_order

option_market_order("NIFTY26MAY25000CE", "BUY", 75, product="NRML")
amo_limit_order("NSE", "INFY", "BUY", "CNC", 1, price=1450.0)
amo_market_order("NSE", "INFY", "BUY", "CNC", 1)
```

### Full control

```python
from kite_algo_worker import OrderBuilder

OrderBuilder("NSE", "INFY", "BUY", "CNC", 1) \
    .market() \
    .regular() \
    .build()
```

All helpers accept optional fields: `disclosed_quantity`, `market_protection`, `validity`, `validity_ttl`, `autoslice`, and variety-specific fields.

## Scenario-driven examples

Start with these canonical examples to understand the different worker patterns:

| Example | Pattern | File |
| --- | --- | --- |
| Basic equity | Raw-client baseline | `examples/basic_equity_worker.py` |
| Managed lifecycle | Session-aware worker | `examples/managed_run_worker.py` |
| Mean reversion | Indicator-driven strategy | `examples/mean_reversion_worker.py` |
| Options spread | Options workflow | `examples/option_basket_worker.py` |
| Live exit preview | Operational safety | `examples/live_exit_preview.py` |
| Signal-driven | External decision integration | `examples/signal_driven_worker.py` |

All examples default to `dry_run` mode and require explicit live acknowledgement (`KITE_ALGO_ENABLE_LIVE=1`). They are runnable against a local or remote Kite Algo backend using environment variables.

## Release conventions

- App/product tags: `vX.Y.Z`
- SDK package tags: `kite-algo-worker-vX.Y.Z`

The SDK has its own semantic version stream. Backend changes do not force SDK releases.

### Publishing a new SDK release

1. Update `sdk/python/pyproject.toml`
2. Run `python scripts/check_worker_sdk_version_refs.py`
3. Run the SDK test suite
4. Build from `sdk/python` and run `twine check`
5. Create and push the matching `kite-algo-worker-vX.Y.Z` tag

The repo uses GitHub Actions trusted publishing for PyPI.

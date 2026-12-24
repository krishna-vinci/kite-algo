# Offline practice and replay recipes

These synthetic recipes exercise the hosted `main(ctx)` entry point with an in-process SDK adapter. Run trusted local Python source only. The adapter supplies no production SDK client or credentials, but Python strategy code still runs with the caller's process permissions. The recordings demonstrate simulation behavior. They are ineligible as Phase H live-data practice sessions or real-money proof.

## Run a recipe

From the repository root, use a fresh output path. The recorder opens files exclusively and reports overflow instead of overwriting a tape.

```sh
PYTHONPATH=sdk/python .venv/bin/python examples/hosted_platform/autonomy/demo.py opening_range --record /tmp/kite-opening-range.ndjson
PYTHONPATH=sdk/python .venv/bin/python -m kite_algo_worker.practice examples/hosted_platform/autonomy/recipes.py /tmp/kite-opening-range.ndjson
```

The demo compares the report from the supplied frames with replay of the recorded frames and expected result. Both runs use the identical source bytes and include per-evaluation hashes, proposed targets, fees, signed slippage versus the decision price, fill times, owned quantity and pending work. Use the report's coverage and blockers before interpreting the journal or cash totals.

| Recipe | Recorded trigger and prerequisites | Expected trace |
| --- | --- | --- |
| `opening_range` | Opening trigger, two distinct closed five-minute bars, later executable bid and ask with depth | Target two units, one partial fill, no new proposal while pending, strategy reload, final fill, no-op and exit |
| `interval_vwap` | Interval trigger and two closed bars with recorded volumes | Compare price against the volume-weighted close, then follow the same partial-fill and exit trace |
| `spread` | Conditional entry, take profit, and exit events with two same-expiry dated contracts and explicit simulated margin buffer | Confirm the hedge before the short. Reduce two to one, then flat, buying back the short before selling each hedge quantity |
| `monthly_etf` | Supplied monthly evaluation and a dated CNC contract with simulated sell authorization | Seed one rejected request, then simulate a separately keyed request, wait for fills, skip an unchanged target and exit |
| `event_rebalance` | Event trigger, full recorded universe and capital basis, then a risk-off event | Fund two weights using recorded quotes. Risk-off submits an explicit zero target for each member |

The fixtures supply trigger identities and release reasons explicitly. They exercise strategy decisions and execution ordering. Exchange schedule compilation and production authorization are separate platform checks. The reload example restarts just the strategy module while retaining the simulator book, outstanding requests and scratch directory. It gives no process recovery or durable platform checkpoint evidence.

## Use a local source and observations

Call `run_practice(source_path, header, frames)` with a trusted hosted strategy and observations already gathered by the caller. `Recorder(path, header, max_bytes=...)` writes observed frames and optionally the completed report using `record_result(report)`. Stop recording and surface a coverage alert when `record(frame)` returns false. A completed tape can be checked by `run_replay(source_path, path)` or the CLI above. The tool changes no hosted setup or schedule. Scope per-host quota, cleanup and retention to wherever you collect these local tapes. The tool enforces the individual tape size and never prunes files.

Start with the shapes in [demo.py](demo.py).

- The header pins the strategy SHA-256, dated contracts, strategy parameters, starting cash, basis-point fees and slippage, and optional seeded latency and rejected evaluation outcomes. Every contract is identified by local ID, exchange, symbol, broker token, lot size, product, catalog publication and validity window. Options also carry the historical underlying, expiry, strike and right. Confirm the authenticity of the captured catalog and timestamps before supplying them.
- Each `quote` frame has its own observation and availability timestamps and the observed bid, ask, sizes and last price. The recorder carries those values as supplied. A fill requires an eligible later fresh observation, consumes at most available quoted depth and honors a seeded resting price limit if supplied. The simulator uses one active request at a time, with each dependent leg waiting for the prior leg to complete. The limited cash and margin model uses fixture amounts. CNC reductions require explicit sell authorization and an available-from time.
- A `bar` frame requires its exact resolution, start, observation and availability timestamps, observed OHLCV and closed status. Daily bars also require the dated session close. Bars provide inputs for decisions. The simulator only fills from executable quotes, so bars alone cannot establish intrabar execution or futures rollover prices. If a strategy can evaluate without trade premiums, `signal_only: true` records its proposals with no fills or cash result.
- An `evaluate` frame supplies an evaluation identity and published trigger metadata. `gap` stops replay with incomplete coverage. A strategy requesting a missing or ambiguous quote/contract, future inputs or unsupported resolution produces a coverage blocker. An unresolved order remains in `pending` at tape end.

To adapt a daily script, keep its hosted setup identity and schedule unchanged while extracting reads and writes through `ctx.quotes`, `ctx.candles`, `ctx.owned_work`, `ctx.propose_and_execute` and read-only occurrence metadata. Derive time from the occurrence or another injected observation instead of wall-clock calls. Start with a disposable fixture for one known occurrence and compare the decisions of the same candidate source in the appropriate verified environment. Local recipe names and trigger labels are fixtures. Bind actual hosted triggers and authorization using the existing platform configuration.

The current adapter handles positive single-instrument targets, full CNC weights and one covered one-to-one same-expiry option spread per tape. It uses a simple cash model with supplied delivery timing and margin fixtures. It has no historical data importer, corporate-action ledger, live recorder deployment, exchange margin model or independent broker and protection simulation. Recorded input validation and synthetic practice are separate from the live-data practice and manually authorized proofs in the [qualification guide](../../../documents/operations/autonomy-qualification.md).

## Capture a supported hosted paper run

A strategy version can declare a `practice_recording` object in its hosted parameters schema. Recording starts only when the owner supplies `enabled: true` in those parameters and the existing SDK attach verifies the run as paper. Strategy code keeps its usual `main(ctx)` and uses normal reads and governed proposals. Reserve `practice_recording` for the bootstrap. The same strategy can replay without that parameter.

The capture configuration takes the following fields.

| Field | Value |
| --- | --- |
| `enabled` | Explicit boolean opt-in |
| `contracts` | Public, dated catalog pins in the same format as [demo.py](demo.py), including exchange, symbol, token, lot size, publication and validity window. Delivery availability is a separate modeled input. |
| `public_params` | Explicit list of public parameter names needed by replay. Values must be simple scalars or short public labels, dates or symbols. Use labels and quantities only. |
| `starting_cash`, `fee_bps`, `slippage_bps` | Caller-selected simulation inputs. Use fixture amounts. |
| `max_bytes` | Optional, up to 8 MiB per job recording |
| `signal_only` | Optional. A quote with no executable depth can support a signal. The replay retains target decisions without simulating fills. |
| `session_closes`, `universe`, `option_margin_per_unit` | Supply dated session closes for daily bars, a pinned universe for full-weight replay, or an explicit simulator margin buffer for a supported spread. |

The hosted bootstrap writes `practice-observations.ndjson` with mode `0600` in the attempt's private scratch directory. The supervisor reserves the requested tape limit against a workspace-wide quota before launch. Its defaults are 256 MiB and seven days after confirmed child cleanup. Operators can set `HOSTED_PRACTICE_QUOTA_BYTES` and `HOSTED_PRACTICE_RETENTION_SECONDS` on the supervisor service. Quota refusals appear in the supervisor and run logs and leave the paper strategy running. The authorized workspace operator can archive the tape and exact source before expiry. The supervisor removes only the recorded tape for a confirmed stopped attempt. Unknown process cleanup keeps the reservation charged. Tapes left by earlier versions and other workspace files remain under operator control.

The recorder uses fields from successful worker quote and candle reads, including availability times, published closed candles, pinned contract coordinates, and up to five observed depth levels. It records either a supported finite evaluation or observations from one hosted cadence driver. The new proposal fingerprints cover all payload terms, including risk and order instructions. The tape omits worker bindings, account data, raw responses, and session state values. A scope hash and source digest bind the tape to the observed run. Capture failures emit a short reason in the run log and leave incomplete coverage in the tape.

For a finite evaluation, start with an observed empty owned book and use one `propose_and_execute` call or a known no-op occurrence. Unsupported reads, unmodeled holdings and forming candles leave incomplete coverage.

For a session, use one `ctx.cadence(...).stream(callback)` or one built-in `run_clock(callback)` driver. Start with an empty owned book, no committed cursor for the session and an empty callback state. The tape records the ordered input sent to each callback, its timestamps and cursors, completed lookbacks, state fingerprints and whether the returned plan was requested. The callback must derive decisions from its immutable inputs. SDK identities in replay are local placeholders. Use `mode="full"` for an ordered stream when executable depth is needed. Choose `signal_only: true` for an observation-only strategy or a feed without depth. The recorder treats feed disconnections, missed clock slots, custom clock readers and unsupported adapters as incomplete coverage. Event loops driven directly through `dispatch`, restart stitching and broker-authoritative paper fill timestamps are outside this replay adapter.

Try [paper_session_capture.py](paper_session_capture.py) with a bound paper market-session job and an exchange-qualified `symbol` from the same exchange as the `exchange` parameter. Include both names in `public_params`, pin its dated contract and enable recording. The example exercises ordered observations and state continuity without requesting execution. A setup can also use one cadence callback to return a governed proposal and request the delivered plan through `request_decision_execution`. The replay compares proposals and state at every committed callback, without storing those state values on disk.

Without later eligible quotes, a replay can show pending simulated orders even after the paper system filled them. The report keeps observed paper statuses in `paper_observations` and simulated outcomes in its journal. Execution simulation stops on unsupported protection or explicit order instructions. Use signal-only replay to compare those decisions separately.

Run the CLI with the archived source and tape to reproduce the supported inputs. Capture integrity and replay parity cover the local simulation. Phase H requires separate evidence of the actual practice market sessions and independent review.

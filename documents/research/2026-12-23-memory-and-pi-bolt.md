# Memory and Pi-Bolt review · 23 December 2026

Keep the existing Go market runtime, Python strategy service and Pi SDK. Two small changes reduced retained memory in isolated tests. Measure them under a full session before estimating whole-server savings.

Pi Opus 5.6 High reviewed selected code in two passes using the same session. The local measurements below test its recommendations. No model requests, brokerage calls or user data were needed for either benchmark.

## What changed

| Experiment | Original | Candidate | What stayed the same |
|---|---:|---:|---|
| Option metadata after 200 changing strike windows | 200 keys | 6 keys | 200 catalog fetches |
| Retained Python allocations in that exercise | 3,859,790 bytes | 106,244 bytes | Same 62 synthetic rows per fetch |
| Additional Node RSS during model registry setup, median | 13.66 MiB | 7.30 MiB | Same SDK, provider, chat and classifier models |
| Node registry setup time, median | 75.44 ms | 28.79 ms | Fresh process each time |

### Option metadata

[OptionsSession](../../backend/broker_api/options/options_sessions.py) previously checked expiry only on a repeat lookup. As the market moved, old windows could sit in the session for hours. The cache now stores the timestamp and result together. A miss evicts windows at least 60 seconds old. A hit never extends the deadline. An idle session performs no sweep. This leaves quote fallbacks, protective subscriptions, prices and order handling unchanged.

For reproduction, create a fresh session and start Python `tracemalloc` after initialization. Advance a synthetic clock by ten seconds per step for 200 steps. Request the same key twice per step, using a different key each step and returning 62 dictionaries of token, strike, lot size and symbol. Count fetches and keys, then read current traced bytes. The fixture uses more distinct windows than a typical quiet session. Python may keep freed pages for reuse. The table describes retained allocations in this workload only.

### Embedded Pi

[The internal route](../../frontend-next/app/internal/assistant/infer/route.ts) loads [the model adapter](../../frontend-next/lib/server/assistant/pi.ts) on demand. It limits concurrent requests to two and sets a 15-second timeout. It uses DeepSeek for structured intent and Jev for classification. The adapter now imports `createModels` from the SDK's exported `/models` path. The installed root entry point re-exports the same function. This avoids bringing unrelated exports into the first import.

The benchmark used Node 22.19.0 and `@earendil-works/pi-ai` 1.10.0. Alternate seven fresh processes per variant in `frontend-next`. Disable network calls, use `--expose-gc`, collect before and after, and subtract the initial RSS. Time import and registry initialization up to resolution of both model IDs. The existing [Next configuration](../../frontend-next/next.config.ts) externalizes this package. Verify the actual production process separately. There is no inference latency claim.

## Pi-Bolt decision

[Pi-Bolt at the reviewed commit](https://github.com/opensec-git/Pi-Bolt/tree/fb23d2b44a415da6e9a5db209ef2db5ccd0578f8) packages the coding agent as a native executable. Its [benchmark methodology](https://github.com/opensec-git/Pi-Bolt/blob/fb23d2b44a415da6e9a5db209ef2db5ccd0578f8/docs/BENCHMARKS.md) covers CLI startup, tools and long interactive sessions. Kite Algo calls an SDK inside an existing Node process. Its deterministic market calculations run in Python. The benchmark does not establish a speedup for this application.

Switching would introduce a process boundary, request cancellation, credential isolation and session cleanup. The reviewed materials do not establish an equivalent typed Jev classification contract. Keep the SDK. A separate developer workstation comparison could time interactive coding and long sessions without giving the app a shell or agent tools.

## Next measurements, in order

1. **Candle writes.** [Bootstrap](../../backend/app/bootstrap.py) configures eight intervals. [The aggregator](../../backend/broker_api/market/candle_aggregator.py) awaits forming-candle updates sequentially for ordinary tokens. Test Redis pipelining on synthetic replay first. Measure loop lag, round trips and CPU per 1,000 ticks. Require identical TTLs, finalization order, late-tick handling, per-token output and failure behavior. A CPU gain would not establish a memory gain.
2. **Persistence.** Measure synchronous storage time and unchanged-candle reads. Verify minute boundaries under a slow database. A cache of the last stored timestamp could hide missing rows after a restore. Avoid changing durability on the strength of timings alone.
3. **Stream memory.** Measure queued bytes for slow clients and the number of retained tick tokens. The [runtime client](../../backend/broker_api/orders/market_runtime_client.py) also renews ownership. Preserve reconnect guarantees, ordered cursors and all protection pins. Keep REST quote fallbacks until an alternative has equivalent coverage.
4. **Go.** Consider candle aggregation inside the existing Go runtime only if profiling still identifies it as a material bottleneck after the above work. Shadow it against Python with identical synthetic ticks, including volume resets and disconnects. Require exact parity for every bucket before switching. Keep order authority and protection in their current services.

The next deployment should compare equivalent session windows, positions and subscriptions. Record host headroom, per-service memory and queue depths alongside watchdog and exit timings. A freshly restarted process provides a poor comparison with a warm process.

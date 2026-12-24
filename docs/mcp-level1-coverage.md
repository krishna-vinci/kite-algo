# Kite Algo MCP Level 1

The MCP server is the Go program in [`mcp/go`](../mcp/go/README.md), served over authenticated HTTP. It does not add a backend strategy service. The
worker remains authoritative for token scope, account access, execution risk,
leases, persistence, and broker responses.

## Start-up

Enable the optional `mcp` Compose profile as shown in [`mcp/go/README.md`](../mcp/go/README.md). It listens on
`http://127.0.0.1:18789/mcp` by default and needs separate HTTP client and backend worker tokens.

Loopback `http://127.0.0.1`, `http://localhost`, and `http://[::1]` are
allowed for local development; non-loopback backend URLs require HTTPS unless
`KITE_MCP_ALLOW_INSECURE_BACKEND_HTTP=true` explicitly permits plaintext (used
for the Compose-internal backend connection). Credentials are read from the
environment or mounted secret files, never command-line arguments. Stdio emits
protocol data only on stdout and diagnostics only on stderr.

Profiles are `read`, `paper`, and `live`. Read mode exposes research and
inspection tools only. Paper mode exposes explicit paper run/order tools but
rejects live execution and account-level live GTT mutations. Live mode is an
explicit opt-in and still requires the worker token to authorize the selected
account, template, mode, and action. `KITE_MCP_ALLOW_DATA_REFRESH=true` is a
separate opt-in for historical ingestion and fundamentals refresh.

An MCP host should require an explicit human/host approval for write and
destructive tools. Approval annotations are metadata, not authorization.

## Safety and result semantics

The adapter exposes 73 reviewed tools in the full live/refresh catalog. It
uses the same catalog for visibility and dispatch policy, but checks backend
health capabilities again at invocation. Disabled tools are absent from
`tools/list`; direct calls are rejected. Inputs use strict Pydantic schemas and
reject extra fields. There is no generic HTTP, SQL, Python, filesystem-write,
credential-management, broker-login, Telegram, screener, scheduler,
rebalancer, optimizer, or background strategy tool.

All calls return a bounded `ToolResult` envelope. Responses are capped at 256
KiB; symbols, candles, event pages and basket legs are bounded before backend
calls. Missing fundamentals and indicator warmup values remain null. Non-finite
numbers become null with a warning. Sensitive credential fields and worker
lease nonces are redacted server-side.

Run mutations are serialized per run and use an MCP-owned temporary worker
lease. The nonce never crosses the model boundary. A claim conflict refuses
the operation; it does not force takeover. Entry submissions run the backend
safety check and carry an explicit idempotency key. Preview tools never submit
an intent. Cancellation and run exit remain exact, scoped risk-reducing
operations and are not blocked by an entry safety refusal.

If a mutation times out or disconnects after submission may have started, the
result is `outcome_unknown=true` with the matching reconciliation read tool.
The adapter never retries that write. Partial basket and broker rejection
details are preserved. A failed lease release is logged without replacing a
successful execution result with a retry instruction.

Times and freshness are returned from the worker in ISO form; market sessions
follow the worker's exchange/timezone metadata (NSE data is conventionally
Asia/Kolkata). The adapter does not fabricate stale, missing, margin, or depth
values. A quote without upstream depth is reported as `available=false`,
distinct from an empty order book.

## Tool families

The catalog covers capabilities rather than one tool per HTTP route:

- discovery: capabilities, token-scoped runs, funds, portfolio;
- market: instrument lookup, quotes/snapshot/depth, candles/history, calendar,
  supported index constituents and status (including nullable stored sectors);
- fundamentals: features, statements, freshness/status, and opt-in refresh;
- indicators: one allowlisted SDK indicator over bounded supplied bars (SMA,
  EMA, WMA, VWMA, Supertrend, RSI, MACD, PPO, DPO, stochastic, CCI,
  Williams R, linear regression, ATR, Bollinger, Keltner, ADX, Aroon, SAR,
  OBV, VWAP, MFI, crossover/crossunder, highest/lowest, rising/falling);
- scoped run/order tools: create, safety, previews, explicit paper/live
  submissions, orders/trades/history, baskets, brackets, GTTs, risk,
  protection, PnL/timeline/events, decision logging, exact cancellation/exit;
- options: expiries, chains, Greeks, PCR/max pain, typed contract resolution,
  previews, explicit option runs, protection state/update, and simulation-only
  protection replay.

WebSocket and SSE streams are not exposed; tools return bounded snapshots and pages.

| Surface | Level 1 disposition | Difference from a broad OpenAlgo-style surface |
| --- | --- | --- |
| Quotes, candles, calendar, index members, fundamentals | bounded MCP tools | snapshots/pages only; no generic route proxy or unbounded stream |
| SDK indicators | one typed calculation tool | no screener, universe scan, ranking or saved filter |
| Runs, orders, baskets, protection, options | explicit scoped tools | worker leases, safety and idempotency stay authoritative; no smart/split executor |
| Historical/fundamentals ingestion | opt-in data-write tools | never hidden behind an ordinary read |
| Telegram, scheduler, rebalancer, optimizer | excluded | planned only after this release's acceptance gates |

## Composition examples

Research composition is explicit: call `get_index_constituents` for a
supported universe, choose a bounded symbol subset in the host/agent, call
`get_fundamentals_features`, retrieve candles, then call
`calculate_indicator`. There is no universe scan, ranking, saved filter, or
dedicated screener tool.

Paper execution is similarly explicit: choose a paper account/run with
`create_run`, call `preview_order` or `preview_basket`, then submit once with
an idempotency key and inspect orders/trades/PnL before an exact cancellation
or exit. A preview does not imply eventual submission while the host is
offline; MCP does not keep a chat alive or guarantee scheduling.

Option workflows use typed expiry/underlying/selector fields, preview first,
then explicit run entry/exit. Option protection replay evaluates supplied
snapshots in memory and does not persist protection or orders; it is classified
as a read/computation tool.

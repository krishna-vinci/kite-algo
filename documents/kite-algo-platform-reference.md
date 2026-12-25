# kite-algo platform reference: architecture, flow, capabilities, gaps

[User guides](README.md) · [Installation](getting-started.md) · [Contributing](../CONTRIBUTING.md)

The original code audit covered `0a10c50` in September 2026. Later entries describe subsequent changes. Paths and line numbers are starting points for verification. Check the current implementation and tests before relying on them.

**25 December 2026 deployment.** The server and frontend run `038cab7`, including alerts, screeners, assistant tools and browser password setup. The [release record](plans/2026-12-17-autonomous-master-plan.md#5122-release-and-browser-sign-in--25-december-2026-ist) separates deployed features from market-session checks still to run.

**Labels**

| Label | Meaning |
| --- | --- |
| **EXISTS** | A reachable production path exists. |
| **PARTIAL** | It exists with the stated limit. |
| **MISSING** | Searched for and not found. The search is named. |
| **POSSIBLE BUG** | Found by reading the code. Not proven by running it. Confirm with a test before fixing. |

**Maintenance rule:** when you change behaviour described here, update the matching line in the same change. When
you find a line that is wrong, fix it and say so in your report. Stale capability claims have already caused wrong
plans.

---

## 0. One-screen summary

- **What it is.** A self-hosted trading platform for one owner's Zerodha Kite account. It covers market data,
  alerts and screeners, a journal and analytics, paper trading, and **hosted strategies**: the owner's Python code
  runs in a sandboxed child process and trades only through a governed pipeline.
- **The governed pipeline.** Strategy code never places orders:
  1. The strategy submits a **proposal** (a desired state).
  2. The platform compiles it into an immutable **plan**.
  3. **Admission** checks risk limits, margin and freshness.
  4. A **reservation** holds capacity.
  5. An **approval** (the owner) or a **standing grant** (autonomous mode) authorises it.
  6. An **execution request** is created and the **dispatcher** sends it to the paper or live executor.
  7. **Ingestion** records fills, and **attribution** updates the book.
- **Strong today:**
  - hedge-first option entry with a fill gate; short-first staged exits
  - option resize and roll through generations
  - staged CNC financing (sell before buy)
  - bounded LIMIT orders for gated live legs
  - approval pinning to version, catalog and plan hash
  - protection ownership per option run
  - repair, owner exit and cancel-pending
  - per-strategy attribution and account truth
  - event-driven server-side protection (250 ms tick debounce plus order updates, with a 5-second watchdog): SL,
    target and trailing %, basket rules, worker-stale exit, MIS square-off
- **Weak or missing today:**
  - **Intraday cadence.** Schedules fire at most once a day. A run-now loop that makes many decisions is allowed
    by the code, but no test proves it.
  - Option index, premium, MTM and configured Greek stops depend on fresh market observations.
  - No local freeze-quantity data. Supported derivative reductions use Kite autoslice.
  - **Live proof is options only.** Options have real-money evidence from 15-16 Dec (hedged options).
    Stocks CNC/MIS and futures are still fake-broker only.

---

## 1. Deployment topology

| Service | Definition | Role | Port (host:container) |
| --- | --- | --- | --- |
| postgres 16 | `compose.yml:2-30` | primary database | 15432:5432 |
| redis 7 (AOF) | `compose.yml:32-45` | tick and candle pub/sub, caches | 16379:6379 |
| market-runtime (Go) | `compose.yml:47-86` | the **only** Kite websocket owner; Redis fan-out; instrument lookup | 18780:8780 |
| finance-app (FastAPI) | `compose.yml:88-142` | API plus **all** in-process background loops, including alerts by default | 18777:8777 |
| frontend-next (Next.js) | `compose.yml:144-177` | UI; rewrites `/api/*` to the backend and `/ws/*` to market-runtime (`frontend-next/next.config.ts:13-26`) | 13000:3000 |
| alerts-worker | `compose.worker.yml` profile `alerts-standalone` | optional isolated workflow, screener and universe evaluation, plus notification delivery | — |
| strategy-runner and worker-gateway | `compose.supervisor.yml:13-126`, `Dockerfile.supervisor` | The supervisor uses the lifecycle API without DB credentials. The gateway exposes worker routes to isolated children over a private socket. | — |
| mcp-go | `compose.mcp-go.yml:8-34` (profile `mcp`) | Go MCP adapter, 81 catalog entries before filtering | 18789:8788 |

- **Migrations.** `alembic upgrade head` runs before uvicorn (`compose.yml:124-127`). The repository head
  is `20261218_setup_loss` after `20261218_session_decisions` and `20261218_account_loss_modes` (`backend/alembic/versions/`).
  Reading an admission policy leaves the stored limits and grant records intact.
  - **PARTIAL:** lifespan startup also executes `backend/schema.sql` (`backend/app/bootstrap.py:48-61,296`,
    `backend/app/database.py:26-33`). There are two schema paths.
- **Deploy.** Build all images first, then recreate `finance-app` first so it migrates, then the rest. See
  `documents/hosted-strategies-b2-c1-deployment-2026-09-26.md`.

**Background loops in finance-app** (`backend/app/bootstrap.py`, `backend/app/background.py`):

| Loop | Cadence | Evidence |
| --- | --- | --- |
| order runtime (order events, dirty-order sync) | 1 s | bootstrap.py:408-461 |
| position reconcile | 30 s | bootstrap.py:408-461 |
| position subscription sync | 10 s | bootstrap.py:463-504 |
| system token watcher | 5 s default, 10 s maximum | bootstrap.py:506-534 |
| account ingest | 60 s | background.py:51-54 |
| trading readiness | 10 s refresh, 1 min broker profile probe | `backend/app/background.py:39-62` |
| **worker protection** | **250 ms tick debounce and order updates; 5 s watchdog** | background.py:123-221, api/services/protection_scheduler.py |
| stale-run recovery | 30 s | background.py:167 |
| exiting-run recovery | 10 s | background.py:191 |
| reduction recovery | startup, then 15 s between passes | `backend/execution/reduction/recovery.py`, `backend/app/bootstrap.py` |
| bracket executor | 1 s | background.py:215 |
| **strategy schedule loop** | 60 s | background.py:295-350 |
| **hosted execution dispatcher** | 5 s, 10 requests per pass | strategies/execution_dispatcher.py:25-39 |
| live outcome consumer (ingestion, release, LIMIT timeout sweep) | 15 s | strategies/live_ingestion.py:122 |
| candle aggregator (1m–60m and day) | continuous | bootstrap.py:556-579 |
| journal runtime | 60 s | journaling/runtime.py:22-29 |
| embedded alerts evaluation, delivery and screeners | continuous / configured polls | workflows/worker_entry.py, bootstrap.py |
| event-loop lag watchdog | 1 s; rolling one-minute p50/p99 | app/loop_lag.py |

**Daily jobs (IST):**

| Time | Job |
| --- | --- |
| 02:00 | fundamentals |
| 05:45 | NSE calendar, up to two hourly retries before 09:00 |
| 08:00 | token refresh, retried every 30 s |
| 08:20 | instruments |
| 08:40 | Daily Nifty50, NiftyBank and Nifty500 members, monthly factor check and quote refresh for the two weighted lists. A late start checks today's state. Retry failures every five minutes before 09:00 and every 30 minutes thereafter until the day ends. |
| 08:45 | Recheck the previous verified daily close on trading mornings. Count calendar lookup time against the deadline, the earlier of 09:05 IST and ten minutes before open. Skip if less than ten minutes remain. The scheduler stops waiting at the deadline. A blocking request already running in a thread can finish later. No morning history warm-up. See [scheduler](../backend/broker_api/market/daily_candle_finalization.py). |
| 16:00 | Daily candle finalisation followed by bounded index member history repair on scheduled trading days |

Sources: `backend/app/schedulers.py:50-417`, `backend/broker_api/broker_api.py:1045-1055`,
`backend/broker_api/market/daily_candle_finalization.py:331`.

**Index history · EXISTS in source.** [The warm-up](../backend/broker_api/market/index_history.py) checks 253 final NSE sessions across fresh NIFTY 50, Bank and 500 rosters. The 23 December source change also checks the NSE tracker for each complete basket in the same pass. A missing or ambiguous tracker stays pending. The normal overwrite scope is unchanged. Overlapping members share the budget. A missing basket is reported separately, and explicit source restrictions also apply to repair. Calendar coverage must include today in IST. It uses the existing rate-limited historical reader and insert-only gap repair, with up to 40 ranges per pass and three per symbol. Missing latest and internal bars have priority over missing prefixes. The original three-session close correction still refreshes existing bars. A partial close with only empty responses among its failures may still warm other stocks. Transport failures or zero successes skip warm-up. The job records pending gaps and short histories separately. A short history does not prove a recent listing.

**Runtime efficiency (finance-app).** The [NIFTY checklist](../backend/assistant/nifty_report.py) imports the SDK indicators on first use. A checklist or worker indicator request can load pandas for the remaining process lifetime. The tick and option-snapshot JSON paths use `orjson` through `backend/shared/fastjson.py`.
Uvicorn runs with its standard extras (uvloop and httptools), compose caps glibc at two arenas via
`MALLOC_ARENA_MAX=2`, and startup performs `gc.collect()` followed by `gc.freeze()` before serving.
The API image defers the Python KiteTicker import until explicitly requested. The [build helper](../scripts/lazy_kite_ticker.py)
checks the installed kiteconnect 5.2.2 initializer against a known digest. A different version or file keeps the upstream imports.

## 2. Market data

- **Local Pi brief: PARTIAL.** [Usage](../ai/market-brief/README.md). The optional project Pi extension and run-once CLI in `ai/market-brief/` share a display of NIFTY 50 breadth, India events and locally matched Newsy headlines. `sources.mjs` uses worker market-data GETs and the direct Newsy articles API. `cli.mjs` can record a local comparison state. `index.mjs` exposes the brief and explicit Hindsight feedback/review commands. This is separate from the app dashboard and execution loops. No schedule or push delivery is installed.

- **market-runtime (Go): EXISTS.** Uses `gokiteconnect/v4` (`market-runtime/go.mod:8`).
  - Writes `SET market:tick:{token}` (TTL 900 s) and `PUBLISH market:ticks`, `market:order_updates` and
    `market:status` (every 10 s) (`internal/service/redis.go:47-83`).
  - Uses at most 3 Kite connections (`MARKET_RUNTIME_MAX_SHARDS`, allowed 1-3); bulk shards use a 2,800-token
    soft limit. Shard 2 is the priority connection: it carries every `INDICES` token plus tokens held by
    `MARKET_RUNTIME_PRIORITY_OWNERS` (default `backend:realtime-positions,backend:paper-runtime`), capped at
    `MARKET_RUNTIME_PRIORITY_SHARD_LIMIT` (default 100). Overflow and other tokens use the remaining bulk shards
    (1 and 3 at the default/maximum three connections).
    Owner subscriptions have a 90 s lease, and the access token is polled from Postgres every 5 s by default
    (`internal/config/config.go:38-48,59`, `internal/service/service.go:215-268`, `allocator.go:34-50,107-127`).
  - Multiple connections can deliver the same order update. Go keeps one concurrent copy during publication.
    A Redis error or zero subscribers allows another copy through. The 30-second suppression period starts
    after a successful publish with a listener. Matching includes account, order ID, status, exchange update
    time, quantities and prices. Redis subscriber count cannot prove processing. REST book reconciliation
    and the fill ledger still handle missed and repeated notifications. This path never submits an order
    (`internal/service/service.go:335-386`, `internal/service/redis.go`, `backend/broker_api/orders/order_runtime.py`).
  - Each tick still uses its own Redis SET and PUBLISH pipeline. The [API subscriber](../backend/broker_api/orders/market_runtime_client.py)
    yields every 64 messages so a buffered burst gives other tasks time to run. Ordered readers drain ready
    messages without starting a timer for each tick. Freshness, sequence, replay and overflow checks still apply.
  - The Go handler refuses the legacy `/ws/marketwatch` upgrade and browser-originated requests carrying
    Origin or Sec-Fetch-* outside health. The authenticated browser stream uses `/api/alerts/market/ws`
    (`internal/service/http.go`, `backend/api/routers/alerts_market_ws.py`). Header checks alone do not
    authenticate services. See the [access inventory](operations/autonomy-access.md) before rollout.
  - The [browser quote hub](../backend/alerts/market_stream.py) batches the latest price per instrument every 100 ms by default (`ALERTS_MARKET_FLUSH_MS`). This only affects display. [Live quotes](../frontend-next/features/live/hooks.ts) check arrival lag and silence separately per instrument, using runtime receipt time when no exchange timestamp is available. Index requests return to normal polling when a requested price is missing or late. The [browser socket](../frontend-next/features/alerts/lib/market-stream.ts) reconnects after missing heartbeats and releases removed instruments before subscribing to replacements.
  - With `MARKET_RUNTIME_REQUIRE_AUTH=1`, the Python service signs requests and Go verifies the account-bound
    signature, owner namespace for subscriptions, body, timestamp and nonce in memory and Redis. Health probes
    stay unsigned. Default is off. Finance-app registers signed standalone alert subscriptions from the
    active catalog bindings. The standalone worker consumes Redis without a signing key
    (`backend/broker_api/core/market_runtime_auth.py`, `market-runtime/internal/service/http_auth.go`).
- **Finance-app tick fan-out: EXISTS.** `MarketDataRuntime` decodes each Redis tick once, updates its normalized
  cache, and exposes `subscribe_ticks()` for in-process consumers; candle aggregation, paper
  execution, operator market streams and worker quote SSE use that subscription when wired at bootstrap
  (`backend/broker_api/orders/market_runtime_client.py`, `backend/app/bootstrap.py:461-463,659-754`).
- **Alerts tick fan-out: EXISTS.** Embedded alerts use one bounded subscription to finance-app's
  `MarketDataRuntime.subscribe_ticks(name="alerts_workflows")`; per-instrument sources retain the same epoch,
  timestamp freshness and lag semantics as `RedisTickSource`. Standalone mode keeps the process-local
  `SharedTickFanout` and one Redis `market:ticks` reader (`backend/workflows/runtime.py`).
- **Candles: EXISTS.** `backend/broker_api/market/candle_aggregator.py` consumes ticks and writes
  `candle:{token}:{interval}:current|latest`, then publishes `realtime_candles:*` (`:242,365-415`).
  Deployed 23 Dec 2026 · [minute aggregation](../backend/broker_api/market/candle_aggregator.py#L347)
  rejects ticks from an older minute for every assistant capture token, including tokens shared
  with alerts. This does not establish completeness after a disconnect or order ticks within a minute.
- **Instrument refresh: EXISTS.** The catalog compares each exchange's payload with the identities from its
  last accepted snapshot that are still unexpired on the current IST date, including undated listings.
  The coverage floor applies to both the payload size and identity overlap. A retained exchange keeps its
  original accepted timestamp and count, even when other exchanges advance the published generation.
  Acceptance marks missing contracts expired or retired and keeps the rows
  (`backend/broker_api/instruments/catalog.py:436-521,581-590,758-768,1000-1010`).
  The publisher streams staging values to the driver in pages. The [Go store](../market-runtime/internal/instruments/store.go) shares symbol storage across its two indexes.
  The scheduled job downloads, publishes, upserts the legacy instrument table, and backfills on
  a worker thread. The underlying backfill reads 1,000 instruments at a time by token and flushes each batch within the same transaction. Its PostgreSQL lock spans the job through Go's cache reload acknowledgement
  (`backend/broker_api/broker_api.py`).
  After two consecutive trading days on retained data, the publisher schedules one owner alert per exchange
  per trading day, including on failed refresh attempts. Alerts require verified calendar coverage. NSE, BSE,
  NFO and BFO use NSE/CM, and MCX uses MCX/COM
  (`backend/broker_api/instruments/catalog.py:548-558,592-632`, `backend/strategies/market_session.py:59-75`).
- **Option chain and Greeks: EXISTS, hybrid always-on/on-demand lifecycle.**
  - An `OptionsSession` per underlying recomputes on its contract ticks at least every configured minimum interval
    (default **1 s**), with the configured cadence (default **5 s**) as the ceiling. Tick-driven computation can be
    disabled live through the owner settings API. Expiries refresh every 60 s.
  - The [instrument cache](../backend/broker_api/options/options_sessions.py) in the 23 December source expires strike windows after 60 seconds and evicts stale entries on the next miss. See the [memory measurements](research/2026-12-23-memory-and-pi-bolt.md).
  - Subscription tiering streams the nearest `OPTIONS_STREAM_EXPIRIES` (default 2) expiries at
    `OPTIONS_STREAM_STRIKES` (default 15) strikes each side of ATM. Later expiries are REST-tier: when read, their
    strikes are fetched through the shared `kite.quote` batcher, refreshed at most every 5 s for 60 s after the read,
    and chain rows carry `source: rest` plus `age_sec`; streamed rows carry `source: stream`
    (`options_sessions.py:55-79,196-303,575-609,727-748`, `options_sessions.py:1257-1264`). Live sends force a
    REST-tier expiry refresh before the existing freshness checks (`backend/app/bootstrap.py:54-70`).
  - Open or pending option runs, live and paper, pin every leg plus each underlying index through the market-runtime
    owner `backend:realtime-positions`, independent of protection rules and expiry tiers; the set is refreshed every
    10 s by default (`backend/app/bootstrap.py:758-815`,
    `backend/options/market/session_pins.py:130-213`).
  - Owner-chosen `always_on` sessions start at boot (default `NIFTY`). Any of NIFTY, BANKNIFTY, SENSEX, FINNIFTY,
    MIDCPNIFTY and BANKEX starts non-blockingly on its first read; the first read remains unavailable until its first
    snapshot. A session is also started and pinned while an active option-protection owner depends on its underlying,
    or while a queued/starting/running hosted job has proposed an option structure on it in the last 24 hours.
    On-demand sessions stop after 15 idle minutes by default. At the NSE close, strategy pins release and their
    sessions stop, while active-position pins and always-on sessions remain. `idle_stop_minutes=0` disables intraday
    idle stopping. When no DB row exists, `OPTIONS_AUTOSTART_UNDERLYINGS` remains the always-on fallback
    (`options_sessions.py`, `backend/options/market/session_pins.py`, `platform/options_settings.py`).
  - Instrument discovery reads the active published catalog, using NFO for NIFTY, BANKNIFTY, FINNIFTY and
    MIDCPNIFTY and BFO for SENSEX and BANKEX. NIFTY/SENSEX select weekly plus monthly expiries;
    BANKNIFTY/FINNIFTY select monthlies (`backend/broker_api/instruments/instruments_repository.py`).
  - **Model:** Black-76 on a synthetic forward `F = median(K + C_K − P_K)` from multi-strike parity (r = 0),
    with per-strike IV where solvable and an explicitly flagged expiry fallback (`options_sessions.py:324-395,604-640`).
    Each expiry computes all contract Greeks in one Numba array kernel; forward instruments use the 60-second session
    instrument cache, and max pain is NumPy-vectorized and refreshed at most every 30 seconds by default. Kernels are
    in `options_greeks.py`. Theta is per day; vega is per 1%.
  - Token subscriptions use a rank-ordered cap (spot/ATM are never dropped); dropped counts are reported in
    `health.dropped_tokens`. Spot reuse is explicit in `health.spot_live` and `health.spot_age_sec`. The legacy
    `options:snapshot:*` key and unused `options:updates:*` publish are removed. The v1 JSON key refreshes at least
    every five seconds, while unchanged market payloads skip redundant publishes.
  - Time to expiry is anchored at 15:30 **IST** (fixed in Phase 0, `391adf0`; it was UTC, which overstated T by
    about 5.5 hours).
  - **Freshness limits:** 10 s at plan freeze and **5 s** before a live send (`backend/options/market/freshness.py:17-18`).
    The 5 s limit remains the session cadence ceiling, so expect occasional stale refusals when contracts are quiet.
  - **Endpoints:** option sessions, expiries, chain, PCR and max pain (`backend/options/api/market_router.py`).
    Worker routes also expose mini-chain, Greeks and strike selection (`backend/options/api/worker_options_router.py`).
    Owner runtime settings are `GET/PUT /api/platform/options-settings`; each PUT is audited and applied live, and
    each session row reports its running reasons (`always_on`, `position`, `strategy`, or `recent_use`).
  - **Feed health:** `GET /api/platform/status` returns `market_data.exchange_lag_s` (latest NIFTY spot receive
    time minus exchange time), `market_data.lag_p95_s` (nearest-rank p95 over 60 s), and
    `market_data.lag_state`: `ok` below 3 s, `behind` from 3-10 s, `stale` above 10 s, or `unknown` without a
    measurement
    (`backend/platform/status.py:55-71,74-108,337-360`, `backend/api/routers/platform.py:289-303`).
  - Two additional owner-session reads in `backend/api/routers/platform.py` separate monitoring from admission.
    `GET /api/platform/watchdog` reports verified market windows, recorded exposure, last market input,
    held-contract freshness during open sessions and the last protection sweep. Held quotes have a 10-second
    limit on receipt time and on exchange time when present. Missing rows cannot establish broker flatness. A healthy sweep cannot establish a successful exit.
    `GET /api/platform/telemetry` reports decision, job progress, lease, dispatch queue, process-local writer
    counts, canonical processing delay, pending backlog, failures received in the last 24 hours, unresolved
    claims, protection triggers and order evidence
    (`backend/platform/telemetry.py`). The completed close observation is historical and limited to supported
    account positions. Check current positions separately.
  - The existing timer retains its NSE checks by default. A timer environment setting of
    `KITE_AUTONOMY_WATCHDOG=1` selects `scripts/ops/watchdog.py` via `scripts/ops/watchdog.sh`.
    The opt-in path monitors open sessions and recorded or uncertain exposure after hours, retries failed
    notifications and reports recovery. For the watchdog route it refreshes login once on HTTP 401.
    HTTP 404 reports an app/watchdog version mismatch. Missing evidence keeps prior incidents open
    (`scripts/ops/watchdog.py:24-37,104-136`). A changed boot ID or gap over 180 seconds can be detected only
    when a subsequent check runs. No off-host monitoring is implied.
- **NFO close limitation.** Scheduling and watchdog checks still use the shared NSE calendar window
  (`backend/strategies/market_session.py:143-183`, `backend/platform/status.py:447-458`). They cannot
  distinguish the 15:30 IST close for expiring index contracts from the 15:45 close for other index and
  stock derivatives. See [Zerodha's December 7 change](https://zerodha.com/z-connect/general/changes-to-closing-auction-session-cas).
  Keep the pilot inside the earlier window.
- **Calendar: PARTIAL.** Covers NSE CM holidays only (`backend/broker_api/market/nse_calendar_source.py`,
  `exchange_calendar.py`). There are no imported MCX or CDS calendars; MCX is gated on its own clock instead (§5.3,
  `backend/strategies/market_session.py`), and its holidays stay unverified.
- **Calendar correction deployed · 25 December 2026.** NSE held Budget sessions on [1 February 2025](https://nsearchives.nseindia.com/content/circulars/CMTR65729.pdf) and [1 February 2026](https://nsearchives.nseindia.com/content/circulars/CMTR72349.pdf) from 09:15 to 15:30 IST. The [8 November 2026 Muhurat session](https://nsearchives.nseindia.com/content/circulars/CMTR76941.pdf) ran from 14:20 to 15:30 IST across CM. Individual closing auction cutoffs need their own rules. On successful refresh the importer also corrects these dates in earlier years if already present as holidays. It preserves verified special hours and leaves gaps outside regenerated years untouched.
- **2027 rollover · deployed 24 December 2026.** The 05:45 IST scheduled refresh still reads the NSE holiday master first.
  From 22 December 2026 through 26 January 2027, if the 2027 list is incomplete, the
  [synchronizer](../backend/broker_api/market/nse_calendar_source.py) can supplement it from
  [Zerodha RSS](https://zerodha.com/marketintel/holiday-calendar/?format=xml). Its weekday closures after excluding
  three settlement dates must match the ten in [NSE CMTR/78111](https://nsearchives.nseindia.in/content/circulars/CMTR78111.pdf).
  A conflicting NSE weekday blocks the supplement. The importer preserves verified special sessions.
  29 October has no normal session. Muhurat hours still require separate verification. Manual imports keep their existing release check.

## 3. Broker integration

- **Login: EXISTS, headless only.** Uses `KITE_USER_ID`, `KITE_PASSWORD` and a TOTP secret
  (`backend/broker_api/session/kite_auth.py:17-183`). There is one `system` session.
  - The app **will not boot without Kite** (`bootstrap.py:567-634,984-995`).
  - The access token is stored in plain text (`kite_session.py:27-33`).
- **Backend loopback callback: EXISTS.** The [API](../backend/app/middleware.py) on port 8777 serves
  an empty GET at `http://127.0.0.1:8777/broker/callback` on its loopback interface. It removes the
  query from the Uvicorn access log. No second listener or container is needed. Docker publishes 18777
  on the host. A remote browser's loopback points at that browser's device.
  [Connect redirects](../backend/broker_api/session/kite_auth.py) to the exact backend URL are checked
  in the originating client so startup never waits on its own API. An incoming GET cannot establish
  a broker session. The URL must be registered separately, after the updated backend is available.
- **Mid-session token recovery: EXISTS** (commit `1c26b8c`). When a system Kite call fails with `TokenException`,
  the expiry hook marks broker readiness down and starts one background recovery
  (`backend/broker_api/session/kite_session.py:40-59,72`, `backend/broker_api/session/token_recovery.py:46-105`).
  Recovery is single-flight, retries at most every 120 s and pauses after 3 failures until the next daily login.
  It confirms the stored token is dead, logs in headless, verifies the same broker user, rotates the token in
  Postgres and wakes the order worker (`token_recovery.py:107-186`, `backend/app/bootstrap.py:499-507,634,857-866`).
  The expiry hook log is limited to one line every 30 s.
- **Broker readiness** (`backend/platform/trading_readiness.py:30-31,213-226,348-371`,
  `backend/app/background.py:39-50`). The broker profile probe runs every 60 s. On `TokenException` the check is
  marked down immediately with the token-expired detail. A probe older than 180 s is down during the NSE session;
  outside it the limit is 600 s. A healthy probe must match the stored user ID to the system session. A change
  from healthy to down alerts the owner.
- **Kite writer: EXISTS.** `run_kite_write_action` sends order placement, basket legs, order updates and cancellations, and GTT writes
  through the finance-app writer (`backend/broker_api/orders/service.py`).
  - The app holds `pg_try_advisory_lock(hashtext('kite-writer'))` on a dedicated PostgreSQL session. It starts
    serving reads while waiting for ownership, retries every 3 s, checks the session before each handoff,
    and releases it on shutdown. Lock health appears in the alert-only readiness heartbeat check
    (`backend/app/bootstrap.py`, `backend/broker_api/orders/writer.py`, `backend/platform/trading_readiness.py`).
  - The writer reserves at most 9 writes per rolling second and persists quota reservations before send.
    Normal writes get up to 180 per rolling minute and 2,900 per IST calendar day. Reductions may use the
    full 200/minute and 3,000/day. Reductions are dequeued first and can use the fourth in-flight slot when
    three normal writes are already in flight. Placement and cancellation accept a priority argument that
    defaults to normal.
  - Writer preflight reads occupy at most three in-flight slots without holding the dispatcher. Stop-loss
    placements and cancels without a preflight can use the fourth slot. A ready preflight waits for pacing
    and refreshes once if its evidence is older than two seconds. Reduction cost quotes have a two-second
    deadline and use the unavailable cost contract on timeout.
  - Queue deadlines are 20 s for normal and 45 s for reduction, clamped to fit the Redis processing claim's
    TTL after allowing for the configured Kite HTTP timeout. At the daily cap the writer refuses immediately.
    `KITE_WRITER_NOT_OWNED`, `KITE_WRITE_QUEUE_TIMEOUT`, and `KITE_WRITE_DAILY_LIMIT` are definite pre-send
    refusals. Placement releases its own Redis processing claim and marks the intent failed with not-sent
    evidence. In-flight requests report the broker outcome (`backend/broker_api/orders/writer.py`,
    `backend/broker_api/orders/service.py`, `backend/strategies/live_adapter.py`).
- **Coordinate admission: EXISTS.** Placements verify the actual Kite account against the system session and any
  attribution account. They commit a claim under a coordinate advisory lock with a 2 s wait before entering the
  writer. Pending and unknown claims refuse sends on either side. Existing exits with reduction priority can
  pass an opposite-side terminal claim while its fills are being booked. A same-side terminal claim still
  waits for accounting. Entries and normal-priority orders require all prior terminal fills to be booked.
  Executor reductions also refuse on working claims. Account identity is cached by access-token hash across
  clients. If Kite profile is unavailable, only the current system token can use its stored account identity.
  Raw worker single orders, basket legs and bracket entries use the entry readiness gate unless attributed
  quantities prove a bounded opposite-side exit (`backend/broker_api/orders/admission.py`,
  `backend/broker_api/orders/service.py`, `backend/api/routers/worker_execution.py`).
  - Basket results carry typed `not_sent` proof per leg. Bracket actions retry a definite refusal after 1, 2, 5,
    then every 10 seconds while active. The executor alerts the owner once when a retry observes a stop-loss
    unplaced for at least 30 seconds. Staged option protection and owner option repair require a failed intent
    with typed proof and either an absent claim or a claim in `not_sent`. Staging still closes shorts first.
    Worker exit recovery retries proven pre-send refusals and fully accounted cancellation remainders on its
    existing poll. Automatic cancellation restarts cap at three attempts and alert once. A new explicit exit
    or protection trigger can restart broker-rejected legs after every prior leg has finished. Missing evidence
    after an interrupted attempt keeps the run fenced. Each send attempt is committed before submitting to Kite
    (`backend/broker_api/orders/bracket_runtime.py`,
    `backend/options/protection/staged_exit.py`, `backend/api/services/runtime_recovery.py`).
  - The system account's existing REST order-book poll feeds the canonical projection and claim reconciliation
    even when order alerts are disabled. Trade syncing is account-scoped and keeps retrying with backoff until
    broker-reported fills are applied. A claim's accounted quantity counts only applied trades.
    Pending claims become unknown when the writer takes ownership. Missing orders leave unknown claims open
    (`backend/app/bootstrap.py`, `backend/broker_api/orders/order_runtime.py`).
  - Python Kite REST orders supply naive IST datetimes for `order_timestamp` and `exchange_timestamp`, and
    normally a naive IST string for `exchange_update_timestamp`. REST `order_trades()` and account-wide
    `trades()` use the same SDK formatter, including for `fill_timestamp`. REST and postback ingestion
    assign IST only when the broker omits the offset. The Go WebSocket client parses Kite's local time in
    Asia/Kolkata before Redis sends RFC3339 with an offset. Python preserves that instant and ignores Go's zero
    timestamp. The order ledger, canonical event store and account trade importer persist the resulting instant
    (`backend/broker_api/core/timestamps.py`, `backend/broker_api/orders/{order_runtime,market_runtime_client,models}.py`,
    `backend/strategies/account_truth.py`).
  - The owner can list open claims at `GET /api/platform/write-claims` and resolve an unknown write or a short
    autoslice at `POST /api/platform/write-claims/{claim_id}/resolve`. Resolution checks a fresh same-account
    snapshot and records the reason and evidence atomically with the change. Old claims appear in the alert-only
    stuck-work check (`backend/api/routers/platform.py`, `backend/platform/trading_readiness.py`).
- **Reduction executor core.** Each operation holds a dedicated PostgreSQL session lock on its chain and records
  the round in the placement claim transaction. The writer rechecks the session, position size and current strategy
  book at the queue head. It sends protected MARKET orders with Kite autoslice for NFO and BFO and whole orders
  for NSE and BSE. Recovery adopts orders by tag, waits for physical child orders to finish, accounts applied
  fills and republishes the strategy book. Further recovery sends require a current-day operation in an open
  exchange session. Earlier-day operations are checked at most once every ten minutes. Transient sizing
  and order-book reads back off before consuming a round. The executor can cancel and account working
  orders owned by the reducing strategy after fresh session, identity and sizing checks show it can send.
  It fences those brackets against rearming and alerts if cancellation leaves a position without its stop-loss.
  A quantity of `-1` in an unsized result means the remainder is unknown.
  The shared metadata resolver accepts a matching token, exchange and symbol from a current IST-day accepted
  publication. Otherwise it caches a successful Kite instruments read per exchange and IST day, with a validated retained row
  available when the fetch fails. Derivatives use Kite's instrument name as their underlying key, and cash equity
  uses its trading symbol. The per-strategy hedge check protects related shorts during sizing and again at handoff
  (`backend/execution/reduction/{executor,metadata,ordering,store,recovery}.py`).
- **Account close.** Owner-only preview, confirmation and status under `/api/platform/account-close`.
  Confirming returns HTTP 202 after the approved operation is stored. `GET /active` returns the open operation.
  Live lanes close with an audit before cancellation. All entry placements remain gated while all effective
  lanes are closed. With no saved settings row, the existing deployment allowlist applies and defaults to
  closed when unset. Approved orders on a flat coordinate include stops. A flat CNC sell remains in Kite as a
  holdings order. GTTs remain informational and their availability does not affect confirmation.
  Short options precede cash and futures, then long options, with up to three coordinates per phase.
  After 120 seconds a working row holds its dependent hedges while independent underlyings continue.
  Recovery keeps settling tracked orders. A final fresh broker read determines completion
  (`backend/api/routers/platform.py`, `backend/execution/reduction/account_close.py`).
  Strategy books on a coordinate are closed one at a time before any manual remainder, using a fresh broker
  position for each send. Equal and opposite quantities of offsetting books are reserved and reported. The
  executor sizes from the broker net and never trades the offsetting shares or contracts against the market.
  A failed short protects later rows of its underlying. Missing derivative metadata holds long options when
  a short cannot be identified.
- **`PlaceOrderRequest`** (`backend/broker_api/orders/models.py:55-65`) has the fields `market_protection`,
  `autoslice`, and `iceberg_legs` (2–10).
  - Live F&O orders set `autoslice=true`; equity and paper sends do not. Kite child slices are linked back to the
    submitted parent through its `autoslice:<parent>` tag so fills remain step-attributed. Claims aggregate all
    known physical children. An explicit partial receipt establishes the accepted membership; the order book
    supplies the children's quantities. A lost response with a short accounted total needs owner evidence.
- **Broker REST routes: PARTIAL.** Their decorators were lost by accident in the `c598871` refactor.
  - Phase 0 (`15ab018`) **restored the read-only ones** under `/api`: orders, trades, positions, margins, charges,
    trigger range, realtime positions (initialize, realtime, stream, reconcile), order-runtime status, GTT reads and
    order-event reads. `tests/broker_api/test_orders_routes.py` checks which routes are on.
  - The control-plane reconcile route delegates to the realtime position handler
    (`backend/api/routers/control.py`, `backend/broker_api/orders/routes.py`).
  - Raw broker write routes stay unregistered: place, modify, cancel, basket, position conversion, GTT writes,
    process-now, ws enable/disable and postback. Hosted trading uses the governed pipeline. Strategy positions
    can use the scoped MIS-to-CNC conversion described below.
- **Order updates** arrive over the websocket through `market:order_updates`. Live orders flow internally through
  the worker routes (`backend/api/routers/worker_execution.py`), the bracket executor and MCP.

---

## 4. Hosted strategy lifecycle

### 4.1 Data model (`backend/strategies/models.py`)

- **`hosted_strategies`** (`:39-97`)
  - `default_execution_mode`: paper, dry_run or live.
  - `default_job_kind`: continuous or finite.
  - `authorization_mode`: `approval_based` (default) or `autonomous`.
  - `max_duration_s` and `progress_deadline_s` are capped at 7 days by the API (`backend/api/schemas/strategies.py:38-39`).
  - `stale_exit_policy`: none or `exit_on_worker_stale`.
- **`hosted_strategy_versions`** (`:100-130`) are immutable. Each holds:
  - `source`, limited to 256 KiB and hashed; it is never executed by the API.
  - `parameters_schema` (JSON Schema 2020-12, with no remote refs).
  - `capabilities_snapshot` with `data`, `trade` and `notify`. The default is data-only.
  - `risk_policy` (`backend/strategies/service.py:128-318,541-629`).
- **Per-version risk policy:** `max_loss_inr`, `notional_limit_inr`, `margin_limit_inr`, `protection`,
  `expiry_policy`, `allowed_structure_families` and `naked_permitted` (`backend/strategies/risk_policy.py:79-87`).
  - Option max-loss arithmetic includes frozen entry premiums and the classifier
    names butterfly, ratio-spread, calendar and diagonal families (`backend/strategies/risk_policy.py:58-67,561-621`).
  - Effective policy = min(declared, operator, platform ceiling).
  - The operator policy is applied to **option** plans only (`admission.py:494`).
  - **PARTIAL:** there is no UI to author it; it is API only.
- **`hosted_strategy_schedules`** (`backend/strategies/models.py`): one per strategy. Kinds are daily, weekly,
  monthly, calendar, market session and interval.
- **`strategy_jobs`** (`:218-335`):
  - Lease, epoch and attempt fencing.
  - Status: queued, starting, running, fencing, recovery_required, stopped, failed or hung.
  - `identity_json` holds the bound evaluation.
- **`hosted_execution_grants`** (`:403-516`): standing authorisation. A grant is bound to the version, source hash,
  account, environment and policy snapshot. There is one active grant per (strategy, account, environment).
  Grant, queued request and dependent release checks compare the normalized allocation, daily loss and run
  protection. Legacy snapshots and current policies apply the same effective allocation rule before comparison
  (`backend/strategies/execution_authorization.py`).
- **`hosted_execution_requests`** (`:519-622`): requested → awaiting_approval or queued → dispatching → executed,
  refused, rejected or dispatch_unresolved.
- **`account_scope`**: paper needs a paper scope; live needs `kite:<ID>`. It must be listed in
  `HOSTED_STRATEGY_ACCOUNT_SCOPES`, which is an exact-match allowlist and denies by default
  (`backend/api/services/hosted_strategy_authz.py:10-66`).

### 4.2 API and UI

- **Routes** live in `backend/api/routers/strategies.py`:
  - CRUD: `:452-924`
  - versions: `:2642-2684`
  - jobs, run now, stop, logs and reconciliation: `:2776-3296`
  - schedule: `:716-833`
  - admission preview and plan-step surfaces; reservation, approval and
    execution happen inside the execution-request dispatcher
  - authorization and grants: `:1873-1993`
  - execution requests, approve and reject: `:2009-2088`
  - option runs, settlement, repair and rolls: `:1259-1693`
  - Owner actions are in `strategy_owner_actions.py` and option runs in `strategy_option_runs.py`.
  - The supervisor lifecycle is in `backend/api/routers/hosted_lifecycle.py`.
  - `GET /api/strategy-ideas` and `GET /api/strategy-ideas/{id}` group existing setup
    identities under an owner-named idea. The detail includes idea and per-setup equity.
    Create, rename, archive, and merge are handled by `backend/api/routers/strategy_ideas.py`.
    The builder can check setup configuration with `POST /api/strategy-ideas/{id}/setup-match`.
    `POST /api/strategy-ideas/launch` creates or reuses a setup, then queues a finite one-off
    entry or pins a daily time schedule. The launch receipt binds retries and identifies the
    originating one-off entry to protection. Live builder entries use approval-based authorization.
    `backend/cli/backfill_strategy_ideas.py` groups builder setups by structure across
    underlyings and code setups by source hash and normalized name. Merges and backfill
    update the nullable setup-to-idea link in `strategies.idea_id`.
  - **Code strategy visibility.** [Strategies](../frontend-next/features/ideas/components/ideas-list-page.tsx) lists ideas. For hosted code, [POST /api/strategies](../backend/api/routers/strategies.py) asks the [repository](../backend/strategies/repository.py) to write a code idea and its linked setup in the same transaction. Internal callers opt out by default so the options builder can still group setups. This does not backfill earlier setups.
  - [New code strategy](../frontend-next/features/strategies/components/hosted-strategy-composer.tsx) can save a Practice setup and its first version without requesting a job, schedule or grant. Version registration is a separate request. If it fails after setup creation, reopen the setup under Advanced to finish. Single-setup code ideas link directly to the editor. See the [Python walkthrough](code-strategies.md).
  - `GET /api/strategies/overview` supplies the list's approval count, detail header and dock. It reports
    positions from the strategy book and option-run ledgers, exit distances from protection metrics,
    and only actionable owner alerts (`backend/platform/strategy_overview.py`). The overview reads
    gross strategy P&L from journal v3 through `backend/platform/strategy_pnl.py:get_strategy_pnl`.
    For multiple setups it loads the same grouped journal summaries as the strategy list, once per owner and mode.
    Cost bases stay keyed by setup, mode, instrument and product. Unlinked setups and failed grouped reads use
    individual lookups. An individual lookup that raises falls back to average-cost fill replay.
  - Archive and unarchive require a flat book and no active jobs or unresolved execution work.
    Archiving disables the hosted definition and schedule in one transaction. Unarchive makes the
    definition runnable and leaves the schedule off. Pause and resume use schedule enablement.
    Existing position protection continues when a schedule is paused.
  - The option exit editor saves the run policy and protection owner policy in one transaction.
    The editor checks the read digest, validates the exits, and records the owner, timestamp and
    old and new policy on the option run (`backend/options/protection/policy_edit.py`).
  - Staged live option exits finalize an entered run when fresh broker positions and the run's
    ledger both prove it flat. The finaliser respects the owner action and requires terminal stage
    receipts and accounted fills. Audited reassignments count toward this flat-run proof
    (`backend/options/protection/staged_exit.py`).
  - The 23 December [settlement check](../backend/strategies/settlement.py) applies audited journal corrections at trade level to both affected live books. A mismatched order, original run, actor or destination binding prevents the proof. This leaves the original worker link and broker fill intact. The owner reconciliation endpoint still checks for other work and validates the current proof inside its transaction.
  - See [Strategies v2 API](plans/api/strategies-v2.md) for request and response examples.
- **UI** (`frontend-next/features/strategies/components/*`):
  - A composer with a source textarea, readiness check, a schema field builder, capabilities and job kind.
  - A params form generated from the schema (`hosted-params-editor.tsx`).
  - The detail page has: new version, run now, an authorization panel (mode, grants, admission policy), an
    execution-requests panel with approve and reject, a schedule panel and an options panel.
    - The options panel covers runs, repair, exit, cancel-pending, flatten and stop. Flatten displays the
      remaining quantities and reasons returned for books and option legs (`hosted-options-panel.tsx`).
  - Editing a schedule and Run now start from the settings the schedule already uses.
  - The job detail page shows stop, logs (streamed live by the runner; the page polls every 5 s and can read
    incrementally by `after_seq`), notifications and reconciliation.
- **Safety page.** The owner uses `/safety` to review an account close, start the kill switch, and resolve
  orders with unknown results or a short autoslice. The page reads readiness and discovers running work
  from the server. It refreshes the progress of running operations every two seconds and shows the remaining
  positions the server can identify (`frontend-next/features/platform/components/safety-page.tsx`,
  `frontend-next/features/platform/hooks/use-safety-queries.ts`).

### 4.3 Runtime (supervisor)

- **Isolation: EXISTS.**
  - The child runs as uid/gid 10002 in its own process group.
  - rlimits: 2 GiB address space, **1 h CPU**, 256 files, 128 processes (`backend/strategies/supervisor_process.py:197-205,406-435`).
  - The environment is an allowlist (`supervisor.py:595-628`).
  - The source file is read-only after a hash check.
  - The image carries the SDK plus pandas, numpy and numba (`Dockerfile.supervisor`).
- **Lease, heartbeat and progress.**
  - Lease 120 s, heartbeat 30 s, progress poll 5 s (`supervisor.py:140-147,253-258`).
  - A child is stale after `progress_deadline_s` plus a 30 s grace.
  - Reaching `max_duration_s` means a fail-closed fence (`:961-1007`).
  - The child token expires at `max_duration_s` + 300 s (`hosted_lifecycle.py:476`).
- **After a supervisor crash** the supervisor fences orphaned children on startup. It cannot infer death from silence.
  Most ends go to `recovery_required`. Finite jobs can continue after a successful exit (`continuation.py`).
  A separate opt-in session recovery path requires evidence of child death from the surviving supervisor
  (`backend/strategies/session_restart.py`).
- **Stop:** SIGTERM, then SIGKILL after 10 s (`supervisor.py:1038-1043`). A plain Stop **does not flatten or
  cancel orders** (`strategies.py:3199-3203`); `POST .../jobs/{job}/stop` takes ``flatten: bool`` (default false)
  and, when true, follows the stop with the governed strategy flatten, reporting both outcomes.
- **Concurrency: EXISTS.** A cycle supervises up to `concurrency` children at once (default 3,
  `HOSTED_SUPERVISOR_CONCURRENCY`). Each child keeps its own lease, heartbeat, progress and stop handling.
  The loop waits with a `progress_poll_s` timeout (default 5 s), so it rediscovers queued jobs even while every
  slot is busy and refills a freed slot (`supervisor.py:983-1038`). Each real discovery records health through
  `_discover_with_health` (`supervisor.py:410-422`). A job already scheduled is never started twice. A child's
  failure remains its own outcome, and supervision continues for siblings (`_supervise_safe`).
  `compose.supervisor.yml` still pins one runner container, and no production run has yet exercised more than one child.
- **Logs: EXISTS (streamed + post-termination).** The runner streams new child stdout to the lifecycle API about
  every 5 s or 16 KiB while the child runs, then drains the remainder at exit; shipments are bounded per request
  and idempotent by byte offset so the final shipment never duplicates a live one (`supervisor.py:448-508`). The
  API redacts on ingest and keeps a 256 KiB **ring buffer over the newest output** in `strategy_job_logs`,
  evicting the oldest chunks and setting `logs_discarded` when it does (`hosted_lifecycle.py:60-61`,
  `repository.py:2097`). `strategy_jobs.logs_source` is `live` when any shipment arrived while the child ran and
  `post_termination` otherwise. `GET .../jobs/{job}/logs?after_seq=<seq>` reads incrementally
  (`strategies.py:3327`). Near-live signals are still `ctx.progress` and `log_decision_event`.
- **`continuous` vs `finite`: `continuous` is effectively a label.** The supervisor never reads `job_kind`. The
  only difference is that continuous jobs never auto-continue (`continuation.py:454-456`).
- **Many decisions per job:**
  - **EXISTS for run_now jobs.** They have no bound evaluation, so the child can mint fresh `evaluation_id`s
    (`backend/api/routers/worker_proposals.py:225-280`; test at `tests/strategies/test_proposals.py:776-794`).
  - A scheduled job answers one evaluation. The server records a generic `run_now` submission under the
    job's scheduled occurrence. A different explicit occurrence or session is refused. Identical retries replay
    the original decision, and a different target conflicts (`backend/api/routers/worker_proposals.py`).
  - An interval schedule starts a separate finite job for each due slot. The child uses the same
    `ctx.occurrence` API as a daily schedule.
- **Execution is tied to the originating attempt.** The dispatcher rechecks the same run, token, epoch and attempt.
  A live attempt also needs a live lease. A finished attempt may dispatch an already-valid request only if the
  supervisor recorded a clean exit, confirmed cleanup and reconciliation cleared the attempt. Crashes, hangs, stops,
  timeouts, missing proof and a newer attempt refuse by name. Approval and reservation validity still apply after exit.

### 4.4 Scheduling (`backend/strategies/scheduling.py`)

- **Kinds: EXISTS.** daily, weekly, monthly and calendar, each with one `at_time` (`:59,128-133,246-338`). Misfire
  grace is 3600 s and overlap is deferred (`:64-70,109-116`).
- **Legacy schedules have at most one run per day.** There is one schedule per strategy, and these occurrences
  are keyed by date.
  A validated proposal without a request clears the predecessor check once the job ends. A refused or rejected
  request without a reservation also clears it. Before deferring for a recovery-required job, the scheduler
  tries automatic continuation and checks the predecessor again. Unknown or in-flight sends keep it deferred
  (`backend/strategies/scheduling.py`).
- **Holiday-aware daily/weekly occurrences: EXISTS** (`:642-651,686-711`, helper `backend/strategies/market_session.py`).
  A daily/weekly occurrence that lands on a weekend or an NSE holiday is still materialised, then recorded `skipped`
  with `market_weekend` / `market_holiday` and the exchange and session date in its detail, so a schedule that did
  not run says why. The calendar read fails OPEN here: an unreadable calendar leaves the occurrence to its ordinary
  decision rather than skipping it on unknown evidence. Monthly and calendar kinds are untouched.
- **`market_session` kind: EXISTS** (`:376-403`, `backend/strategies/service.py` `validate_schedule`). One job per
  session day, started and stopped by `start_offset_min` / `stop_offset_min` from that session's own open and close.
  The schedule carries an optional `exchange` (default `NSE`, `MCX` allowed; column
  `hosted_strategy_schedules.exchange`, migration `20260927_000055`), and a session occurrence is skipped on its OWN
  exchange's weekend/holiday rather than on the NSE calendar's.
- **`interval` kind.** A finite job every `interval_minutes` (at least 1), using `at_time` and `window_end`
  in Asia/Kolkata. The configured cadence stays aligned to `at_time`, with an inclusive final clock minute.
  Slots must fall inside the verified exchange session, including special days and early closes. Uncovered days
  produce no slots. The authenticated schedule route reports the next eligible slot and the latest recorded outcome.
  Live order admission uses the imported opening and closing times, including verified weekend sessions.
- Each interval evaluation is `sched:<schedule_id>:<YYYY-MM-DD>T<HH:MM>`. Daily evaluation IDs stay date-only.
  Jobs and proposals use the existing full-key uniqueness constraints. After downtime only the current slot can
  start, and missed slots from the current exchange date are recorded. The scheduler expires unstarted jobs
  and unclaimed requests at the slot boundary. Active jobs and unsettled work skip the next slot. An owner Stop
  pauses the interval schedule that launched the job. Three consecutive failures or misses trigger an alert,
  with a durable limit of one alert per cause per schedule per exchange date.
- A confirmed clean interval completion clears the worker heartbeat used for stale exits. A held non-option MIS
  position keeps its server-side protection between slots, including after the final slot or a failed slot.
  Option structures keep their own durable protection ownership.
- **MISSING:**
  - market-hours gating of legacy explicit `at_time` schedules (a schedule set to 03:00 IST still fires)
  - use of schedule-level `squareoff_at`

### 4.5 SDK available to strategy code (`sdk/python/kite_algo_worker`)

The [import guide](../frontend-next/features/strategies/components/sdk-draft-guide.tsx) provides copyable local ETF project commands. The [portfolio explanation](../frontend-next/features/strategies/components/portfolio-decision.tsx) shows the recorded breadth and allocation for NIFTY 500 Momentum & Mean Reversion. Neither panel places orders or changes a schedule.

- **Imports and logs.** The package root defers client imports until they are requested. Hosted startup still loads the sync transport when attaching to a run. `ManagedRun.log_decision_event` forwards the attached session nonce. Pass `decision_type`, `action` and `summary` to `ctx.log_decision`. Strategy attribution returns `account_id` (`__init__.py`, `managed_run.py`, `examples/hosted_platform/autonomy/recipes.py`).
- **Entry point.** `main(ctx)` receives a `ChildContext` with params, client, run, scratch, `execution_mode`,
  `progress`, `request_execution` and `owned_work` (`hosted.py:36-58,134-144`).
- **Hosted targets** (`hosted.py:157-250`). `ctx.propose_and_execute_once(kind, payload)` derives the
  account and evaluation from the claimed run or scheduled occurrence. A new Run now job is a new
  evaluation. Market sessions use `ctx.request_decision_execution(decision)` after validation.
  `ctx.wait_for_execution(request_id)` polls a single receipt and reports worker progress. The default
  90-second deadline stops new polls. A timeout leaves the request intact. Inspect the book for fills.
  `Cadence.stream` checks worker progress on the first live input and at five-second intervals while
  inputs arrive. A refused progress write stops dispatch. Idle time and replay do not simulate progress
  (`cadence.py:748-809`).
- **Data** (`market:read`/`market:stream`, from the `data` capability):
  - quotes, candles, history, indicators, index constituents, calendar and ticker search
  - read-only market analysis: `get_market_indices`, `get_market_candles`, `get_market_movers`,
    `get_market_volatility`, `get_market_returns`, `get_market_options_snapshot`, `get_global_markets`
    and `get_economic_calendar`
  - SSE and websocket streams
  - universes (`endpoint_manifest.py:48-141,182-183`)
- **Options reads:** `get_chain`, `get_greeks`, `list_expiries`, `get_mini_chain`, `resolve_contracts`, the leg,
  delta and spread resolvers, `get_pcr`, `get_max_pain` and `ensure_session` (`options/client.py:31-172`).
- **Trading** (from the `trade` capability): `submit_proposal`, `request_execution`, `execution_requests`,
  `owned_work` and `submit_and_request_execution` (`managed_run.py:197-262`). A proposal refusal returns its
  reason with `execution_request: None`, using a generic refusal when a retry lacks detail. The combined
  method checks the frozen plan kind against the target kind and requires both on idempotent retries.
  Transport errors still raise. Funds and positions reads come with it.
  - **Raw orders and option mutations are refused** for hosted children (`HOSTED_RAW_MUTATION_FORBIDDEN`,
    `backend/api/services/hosted_attempt.py:356-385`).
- **Notify:** `ctx.run.notify(...)` (`managed_run.py:89-112`).
- **Scheduled occurrence: EXISTS.** Fixed in Phase 0 (`cd9f048`): `attach_run` merges the server's
  `runtime_state`. A scheduled child reads `ctx.occurrence` (`job_id`, `evaluation_id`, `evaluation_kind`,
  `occurrence_key`, `due_at`) and proposes with that `evaluation_id` and `evaluation_kind="scheduled_occurrence"`.
  For run-now children it is `None`.

**SDK 0.15 · source tree, 22 December 2026.** [Author guide](../sdk/python/README.md#write-a-strategy-on-your-pc). The five commands live in `sdk/python/kite_algo_worker/cli.py`. Offline discovery and AST checks use `capabilities.py`. Input preparation and paper starters reuse the cadence and governed request APIs. Optional local research uses daily bars and synthetic next-bar fills. `study.py` executes trusted user code only for backtest. Historical option fills and automatic deployment are unsupported.

**Practice file import · PARTIAL.** `handoff.py` exports a review document. The composer’s `sdk-import-panel.tsx` previews it and creates a new Practice setup. `backend/api/routers/strategies.py:create_version` recomputes the review document and checks runner readiness. `backend/strategies/repository.py:create_version` enforces the first Practice revision under the parent lock. No existing book, grant, job or schedule is changed. A lost create response can leave an empty setup. The UI reads saved versions after an ambiguous version response. Existing-book upgrades, rollback and checkpoint migration are outside this path. Availability requires the updated server, UI and runner.

### 4.6 Examples (`examples/hosted_platform/`, `examples/hosted_acceptance/`)

| Example | What it shows |
| --- | --- |
| `autonomy/h1_paper_spread.py` | Paper Run now on a fresh book, NIFTY bull call spread with a 20% premium stop and time exit by 15:10 IST. |
| `autonomy/monthly_etf.py` | Paper NSE session, first eligible session each month, five minutes after open with a 15-minute catch-up window. Adds units to owned NIFTYBEES CNC quantity. |
| `index_indicator_strategy.py` | An index plus indicator signal trades one instrument through proposal → request → wait |
| `index_universe_equal_weight.py` | An owner universe driving an equal-weight rebalance |
| `nifty500_momentum.py` | A momentum portfolio with a breadth gate; calendar-aware |
| [NIFTY 500 Momentum & Mean Reversion](../examples/hosted_platform/nifty500_dual_engine.py) | **PARTIAL** · One daily check combines monthly Top 15 momentum with daily Connors signals. A gain above starting capital alone no longer changes share counts. Constituent removals, a new month, exposure changes or the momentum cap can still require trades. Retained pullbacks keep their units between resizes. Fresh buys must fit the original allocation. Whole shares are capped at 10% of active momentum capital per name at sizing. Deeper monthly ranks can replace unaffordable shares. Overlapping pullbacks are separate. The optional `sizing_quote_age_s` caps receipt and exchange ages at 180 s by default. Stale feed flags still block use. Two whole-batch retries are available. Before requesting increases, the strategy rechecks the frozen quantities against current prices (15 s or tighter), the portfolio budget and momentum cap. The SDK timeout is 45 s only during this strategy’s session decision. Live CNC buy handoff retains its own [quote and money checks](../backend/strategies/live_adapter.py). The REST fallback preserves Kite’s timestamp in [market_data.py](../backend/api/services/market_data.py). See [setup, proofs and limits](plans/2026-12-17-autonomous-master-plan.md#535-nifty-500-dual-engine-and-index-recovery--21-december-2026). One [hosted Practice entry](plans/2026-12-17-autonomous-master-plan.md#541-investing-quote-age-and-nifty-500-portfolio-compilation--21-december-2026) matched its target after a paper book refresh. Rebalances, exits and live operation remain unproven. |
| `options_index_setup_adjustment.py` | An index setup plus premiums and Greeks, with one bounded adjustment |
| `options_dynamic_straddle.py` | A straddle with wings: entry, delta-threshold resize, days-to-expiry roll, exit. **One decision per run.** |
| `options_ready_made.py` | One entry per one-off evaluation on a flat setup. Scheduled evaluations manage recurring entries. The server chooses strikes and enforces the attached exits. |
| `options_intraday_premium.py` | Two Practice schedules enabled. First run on 24 December entered 10:21 and closed 15:10, both flat. One hedged NIFTY straddle (500-point wings) or 0.20-delta strangle (300-point wings) a day at 10:20 on a daily schedule. The server owns the ₹3,000 stop, ±250-point index limits and 15:10 exit. Skips expiry day, short sessions, listed dates, RBI rate decision days and high-importance Indian events due before the exit. Saves breadth, top 10 contribution, 60-minute index path, India VIX, IV and estimated Zerodha fees with every decision. These do not filter entries yet. |
| `run_phase5_acceptance.py` | The acceptance harness (real API, supervisor child, disposable Postgres). Evidence is in `evidence/` (an audit record; never delete). |
| `simple_entry_exit.py` | Entry and exit in one job, kept alive with a keep-alive loop |

---

## 5. Proposal → plan → admission → execution

### 5.1 Proposals (`backend/strategies/proposals.py`)

Both [plan detail handlers](../backend/api/routers/strategies.py) use FastAPI's synchronous worker pool. If the catalog has changed, [invalidation](../backend/strategies/proposals.py) resolves stored symbols in batches by exchange. This keeps synchronous lookups off the event loop. It makes no change to execution authority.

- **Identity.** `UNIQUE(strategy_id, evaluation_id)` on `strategy_plans` (`attribution_models.py`). Evaluation kinds
  are `scheduled_occurrence` and `run_now`.
- **One record.** A proposal and its frozen plan are one `strategy_plans` row (migration `20261210_000068`).
  `proposal_id` is the primary key (audit identity); `plan_id` is the execution and foreign-key handle. A refused
  proposal keeps its row with every plan column NULL, so any query that lists plans to execute or settle filters
  `plan_id IS NOT NULL`. There is no `strategy_proposals` table.
- **Idempotency.** The same payload hash is an idempotent retry. A different payload for the same id is refused
  with `PROPOSAL_EVALUATION_CONFLICT` (`:459-492`).
- **Capital basis.** `target_weights` freezes `capital_basis_inr` from the admission policy's `allocation_inr`
  (`:365-457`).
- **Target kinds** (`compiler/__init__.py:54-60`): `single_instrument`, `intent_bundle`, `target_weights`,
  `target_futures` and `option_structure`.

### 5.2 Compilers (`backend/strategies/compiler/`)

- **`single_instrument`.** Needs a pinned, active instrument. MIS overnight is refused. Lot multiple and maximum
  are **not** checked (`single_instrument.py:29-108`).
- **`intent_bundle`.** EQ legs only, with no cap on leg count. **Paper only**: live refuses it with
  `LIVE_PLAN_KIND_UNSUPPORTED`.
- **`target_weights`.** Needs a universe revision, reference prices and a capital basis. The cash buffer defaults to zero. The [compiler](../backend/strategies/compiler/target_weights.py) looks up symbols in one query per exchange at the pinned generation, preserving the revision order and zero-weight members. Ambiguous, missing or inactive coordinates still refuse the plan. See [pinned reads](../backend/strategies/compiler/base.py) and [catalog queries](../backend/broker_api/instruments/catalog.py).
  - CNC quantity targets must be whole numbers at or above zero. The single-instrument compiler enforces this
    for standalone and bundle legs (`backend/strategies/compiler/single_instrument.py`).
- **`target_futures`.**
  - Takes whole lots, FUT only, an expiry, and a catalog lot size - or, instead of a token, a SELECTOR:
    `{underlying, exchange, expiry: near|next|far}` resolved once against the pinned generation
    (`PinnedCatalogRead.futures_contracts`, `backend/broker_api/instruments/catalog.py`), which freezes the token,
    symbol, lot and expiry it chose. An unknown underlying, or a rank the pin cannot answer, refuses
    `CONTRACT_UNRESOLVED`; a self-contradictory payload (token **and** selector) refuses `PAYLOAD_INVALID`.
  - `FREEZE_LIMIT_EXCEEDED` fires **only if the payload declares `freeze_quantity`**, because the catalog has no
    freeze column (`futures.py:177-255`).
  - Supports a roll with `open_new`/`close_old`. The close half declares an ABSOLUTE FLAT (`lots: 0`, the only place
    a zero-lot target compiles) because the executor sizes a close from the attributed book, so a competing negative
    target would close the position twice.
- **`option_structure`.**
  - Legs are given as direct coordinates or through a `selection` policy.
  - Leg quantity = `lot_size × ratio × structure_units`, with no upper bound.
  - Expiry policies, the naked flag, and exit/adjust references (`option_structure.py:56-574`).
  - **No freeze check.**
- **Tick size** is validated only for live gated LIMIT orders (`live_limit_orders.py:39`).

### 5.3 Admission and risk (`backend/strategies/admission.py`)

- **Operator policy (`StrategyAdmissionPolicy`).** Every field is optional: null means not enforced (`:175-187,1154-1226`).
- **Lapsed-reservation sweep.** Before measuring capacity, admission expires lapsed
  `active`/`renewed` reservations only when the hold has no `hold_advanced_at`, no
  `order_request_steps` row and no submitted paper trail or runtime paper order.
  A sweep failure is logged and admission continues with its existing held-capacity
  figure.

| Refusal | Condition |
| --- | --- |
| `ADMISSION_POLICY_MISSING` | A live increase needs an allocation unless an explicit, eligible code-options grant provides shared funding. |
| `ALLOCATION_EXCEEDED` | Post-plan exposure plus commitments outside the attributed book exceed the allocation. |

- Admission, the live entry gate and execution classify from the attributed position and the frozen target.
  A smaller same-side position or a close reduces exposure. A larger position, a reversal or unknown quantity
  needs the entry controls (`backend/strategies/financing.py`).
- Allocation reads use the tighter of the stored allocation and any legacy gross cap. Admission, reservation
  sizing, weights, grant comparison and the owner's policy view all use that amount. A missing allocation
  stays missing. Owner API edits preserve omitted limits and legacy ceilings. Only explicit null clears
  an optional budget. Zero remains a limit (`backend/strategies/admission.py`).
- `GET /api/strategies/{id}/proposals` serializes journal proposal UUIDs as strings
  (`backend/strategies/proposals.py`).

- **Option risk gate** (`:488-730`):
  - A strategy without a declared policy is refused with `STRATEGY_RISK_POLICY_MISSING`.
  - Other refusals: `OPTION_STRUCTURE_FAMILY_NOT_ALLOWED`, `OPTION_EXPIRY_POLICY_NOT_ALLOWED`,
    `OPTION_NAKED_NOT_PERMITTED`, `OPTION_NAKED_REQUIRES_STOP`, `OPTION_MAX_LOSS_EXCEEDED`, `STRATEGY_NOTIONAL_LIMIT_EXCEEDED`, `MARGIN_INSUFFICIENT`.
  - Genuine reductions skip this gate. Removing a hedge can increase uncovered exposure and require a new check.
- **Live margin and funds.** Evidence must be no older than `ADMISSION_MARGIN_MAX_AGE_SECONDS` (60 s). The basket
  margin is `required_margin_inr`. Cash below the requirement is refused on increases, with staged funding for
  CNC rebalances. A reducing MARKET order can proceed without margin evidence or a fresh valuation quote and
  uses Kite market protection. Bounded LIMIT steps still validate price evidence.
- **EXISTS: `daily_loss_budget_inr` and the account-wide `account_daily_loss_cap_inr`.**
  - Strategy budget: admission is handed today's realized P&L for the strategy/environment, computed from its
    attributed confirmed fills with an average-cost fold (`backend/strategies/daily_loss.py`; the fill's own IST
    calendar day decides what is "today"), minus order-level charge estimates when the fill source records them. An
    exposure-INCREASING plan is refused with `DAILY_LOSS_BUDGET_EXCEEDED` once the realized loss reaches the budget;
    Unreadable evidence refuses increases with `DAILY_LOSS_BUDGET_UNAVAILABLE`.
  - Account policy has disabled, alert-only and automatic modes. Migration `20261218_account_loss_modes`
    preserves existing configured caps as automatic. `GET /api/platform/status` reports broker day P&L
    from fresh reconciled `m2m` values independently of enforcement. Alert-only records and retries
    transitions. Automatic refuses increases at the threshold or with missing evidence. Unreadable
    settings also block new live risk. Account loss control never flattens positions.
  - An individual live grant may opt into `setup_loss_stop` with an explicit daily budget. A breach
    persists across restart. The independent monitor can request reductions for verified MIS books
    only. Unresolved evidence, mixed option books and pending work require review. Legacy grants
    retain their realized loss guard (`backend/strategies/{setup_loss,setup_loss_monitor}.py`).
- **Market session gate.** Live orders require an open session on NSE, BSE, NFO, BFO and MCX. A closed market
  reports `MARKET_CLOSED`. An unreadable calendar reports `MARKET_CALENDAR_UNAVAILABLE`. The hosted writer
  rechecks the session for reductions before handoff. Paper uses its existing simulator rules.
  MCX: 09:00 to 23:30 IST during US DST, 23:55 otherwise (`MCX_SESSION_CLOSE` overrides). Holidays/special sessions
  are honoured once imported (`python -m backend.cli.import_exchange_calendar <csv> --exchange MCX --segment COM
  --apply ...`); days without an imported row are flagged `not_verified_holiday`.
- **MISSING:**
  - A per-plan or per-day **count** cap on orders, trades or legs. The searches for `max_orders`, `max_trades` and
    `max_legs` found none. Order **rate** is limited to ≤10 Kite writes per second, with excess queued (§3).
- **Inert inputs:**
  - Futures peak margin: no caller passes `peak_capacity_inr`.
  - Paper funds at admission: `paper_funds` is never passed; the paper runtime checks funds per order instead.
  - Worker admission and hosted continuation still read stored account reconciliation state
    (`backend/api/routers/worker_execution.py`, `backend/strategies/continuation.py`).

### 5.4 Reservations, approvals, authorization, requests

- **Reservations** (`reservations.py`):
  - Postgres takes an account advisory lock.
  - Refusal: `CAPACITY_EXCEEDED`.
  - Valid for 900 s.
  - A live execution refusal before any durable live submission releases the plan's
    unstarted reservation with reason `refused_before_submission`; a submission row,
    verified progress or a terminal state keeps it held.
  - The admission sweep expires only proved never-started reservations. Live work,
    paper trail/orders and `advanced` progress are explicit hold proofs.
- **Approvals** (`approvals.py:356-600`):
  - An approval pins the plan hash, exposure snapshot, reconciliation version, catalog generation, version id,
    source hash, policy hash and the option run and generation.
  - Any mismatch is refused by name. Valid for 900 s.
  - **Not pinned to price.** Price is bounded only at live release.
  - An approval is stored on the `hosted_execution_requests` row that dispatch wrote it for
    (`approval_pins`, `approval_status`, `approval_actor_kind`, `approval_evidence`,
    `approval_valid_from/until`); there is no `strategy_approvals` table. One active approval per plan
    and per option run generation is a partial unique index on those rows. A request that reuses an
    existing approval only records its `approval_id`.
  - Production approvals are written by request dispatch. The hand-operated
    plan reserve/approval/revoke/execute and approval/reservation-history routes
    were removed; admission preview and plan execution-trail reads remain.
- **Authorization** (`execution_authorization.py:1-18,831-992`):
  - `autonomous` mode plus an active grant means requests queue without a click.
  - Refusals: `GRANT_*`, and `AUTHORIZATION_MODE_NOT_AUTONOMOUS`.
  - A live grant is refused while `HOSTED_LIVE_ENABLED` is off.
- **Requests and dispatcher** (`execution_requests.py`, `execution_dispatcher.py`):
  - Requests are idempotent per (owner, plan, key).
  - Dispatch performs admission, reservation, approval and execution in one
    shared pipeline; a scheduled MIS square-off is a pure reduction and carries
    no owner approval or reservation.
  - The money hold ("reservation") lives on the execution request that claimed it
    (`hold_*` columns of `hosted_execution_requests`, migration `20261210_000069`;
    the `strategy_reservations` table is gone). One holder request per plan
    (partial unique index on `plan_id WHERE hold_status <> 'none'`); other requests of
    the plan point at it through `reservation_id`, which is the holder's `request_id`.
    `hold_status` (active, renewed, action_required, consumed, released, expired) is
    separate from the request `status`. `ReservationLedger` keeps its methods and views
    over those columns; `hold_advanced_at`, `hold_consumed_at` and `hold_staged_increases`
    carry the facts that were read from events. `hosted_execution_request_hold_events`
    (was `strategy_reservation_events`, keyed by `request_id`) stays as the append-only
    audit. Reduce-only MIS and owner flatten requests hold nothing.
  - The live multi-step parent (frozen step specification, per-leg outcomes, settlement) lives
    on the one request that materialized it (`live_*` columns of `hosted_execution_requests`,
    migration `20261210_000070`; the `live_plan_executions` table is gone). One holder per
    plan (partial unique index on `plan_id WHERE live_state IS NOT NULL`); the holder is the
    request that holds the plan's money, else the newest dispatched request, and a plan with
    none is refused `LIVE_SEQUENCE_MISSING`. `live_state` (planned, executing, settled,
    blocked) is the parent's own lifecycle, never the request `status` (a request is
    `executed` at dispatch while legs are pending). Leg-outcome and settlement writes lock
    the request row and merge into `live_detail`, and bump `live_updated_at`, which orders the
    release scan. `LivePlanSequence` keeps its methods and views; `execution_id` is the
    holder's `request_id`.
  - The per-step live claim table is `order_request_steps` (was `live_plan_submissions`,
    renamed in place by migration `20261210_000071`; model `OrderRequestStep`). Columns,
    states and the `UNIQUE (plan_id, step_no)` send fence are unchanged. New `request_id`
    references the plan's live-parent holder request (set when `LivePlanSequence.materialize`
    claims the steps, backfilled from the holder); it is NULL only for settled history whose
    plan has no holder, and the migration aborts if an open step has no holder.
  - A valid queued request can survive a clean, reconciled child exit when every authority pin still matches.
  - The dispatcher's claims time out after 900 s.
  - An unproven claim becomes `dispatch_unresolved` and is never replayed.
  - The dispatcher is on unless `HOSTED_EXECUTION_DISPATCH_ENABLED` is falsy.

### 5.5 Paper executor (`backend/strategies/execution.py`, `backend/paper_runtime/`)

- **Steps.** Each leg's step is target minus the attributed current position, floored to the lot. Every step is a
  MARKET order (`:3149`).
- **Sequencing.**
  - CNC rebalance sells before it buys.
  - Options go hedge-first, with `OPTION_HEDGE_NOT_FILLED`.
  - Rolls acquire first.
  - A plan can execute only once (`PLAN_ALREADY_EXECUTED`).
- **Paper fills** (`paper_runtime/service.py`):
  - Fills at the opposite depth, or LTP.
  - Slippage is 0.
  - Lot multiples and funds are enforced.
  - Partial fills are opt-in: `PAPER_PARTIAL_FILL_RATIO` defaults to 1.0, a full fill.
  - A Practice tick [marks the open position](../backend/paper_runtime/repository.py) only if its timestamp still matches the listed row. It updates the price, unrealized P&L and timestamp. A fill that changed the row takes precedence, and a skipped tick publishes no position event.
- **Practice fees are estimates.** Equity option previews and fills use the [Zerodha domestic rates](https://zerodha.com/charges/)
  for NFO and BFO in [the calculator](../backend/paper_runtime/charges.py). Brokerage is ₹20 on the first fill of an order.
  Each fill uses its own premium for exchange fees, SEBI charges, GST, sale STT and purchase stamp duty, rounded
  by component to paise. Exercise and contract-note rounding are outside the estimate. Orders retain the reference
  estimate. Trades and the journal use the fill amount. Other products and legacy calls without a side or venue
  retain their earlier estimates. Margin remains a fallback estimate when broker margin is unavailable.
  There is no expiry or T+1 settlement.

### 5.6 Live (`backend/strategies/live_*.py`)

- **Gates:**
  - `HOSTED_LIVE_ENABLED`: off by default; truthy values only (`live_settings.py:19-37`).
  - `HOSTED_STRATEGY_ACCOUNT_SCOPES`.
  - **Lane gate** `HOSTED_LIVE_LANES` (committed `25beed9`):
    - Default deny.
    - Refuses `LIVE_LANE_NOT_ENABLED` for exposure-increasing plans and releases; reductions are never blocked.
  - **Trading readiness** (`backend/strategies/live_service.py:269-272,837-847`). Exposure-increasing hosted
    plans and withheld steps are refused with
    `LIVE_ENTRY_NOT_READY` when Redis is unreachable, the system broker profile is unverified or stale, live
    account ingestion is stale, an execution outcome is unknown, or the market-runtime tick is stale during the
    NSE session. Reducing hosted plans and steps bypass this gate. The owner-only `GET /api/platform/readiness`
    reports check status, age and detail, including advisory backup, heartbeat and unresolved-work checks
    (`backend/api/routers/platform.py:263-272`, `backend/platform/trading_readiness.py:275-302`).
- **Lanes** (`live_sequence.py:351-356`, `live_service.py:1342-1347`):

  | Lane | Plan kinds |
  | --- | --- |
  | `cnc` | `single_instrument` CNC, `target_weights` |
  | `mis` | `single_instrument` with MIS |
  | `futures` | `target_futures` / roll |
  | `options` | `option_structure` |

  - Single, MIS and futures take **one leg** (`LIVE_PLAN_COMPOUND_UNSUPPORTED`).
- **Quotes** for exposure increases and bounded LIMIT orders must be ≤5 s old. For exposure increases the live
  quote reader returns best bid and ask from the market-runtime depth alongside LTP
  (`backend/strategies/live_readers.py:279-284`, `backend/strategies/live_service.py:965-967`). Deferred dispatch
  awaits the live quote reader before freshness validation (`backend/strategies/live_adapter.py`).
- **Order types.**
  - Gated dependent legs use a **bounded LIMIT** (`live_limit_orders.py:101-114`): drift is 0.5%
    (`LIVE_OPTION_LIMIT_MAX_DRIFT_PCT` / `LIVE_STAGED_BUY_MAX_PRICE_DRIFT_PCT`), passive tick rounding, and a 10 s
    timeout (`LIVE_GATED_LIMIT_TIMEOUT_SECONDS`).
  - Exposure-increasing gated legs price at the visible book touch and refuse `touch_outside_band` when that touch
    is outside the approved band instead of resting a LIMIT. Reductions keep the band clamp. When the required
    book side is absent, a gated increase falls back to LTP under the same band
    (`live_limit_orders.py:392-520`, `live_adapter.py:2213-2224`).
  - A hedge-gated option entry credits the confirmed hedge fill improvement to its dependent short, split across
    the dependent quantity, so the structure's net premium stays inside the approved band. The step records the
    net band credit and each hedge's reference and confirmed average fill (`live_limit_orders.py:240-324,432-458`,
    `live_adapter.py:2215-2244,3445-3461`).
  - The timeout is swept by the 15 s consumer, so a LIMIT can live longer than 10 s.
  - Only gated legs are banded. Immediate option entry legs are not re-priced against the frozen plan price.
    Immediate increases without a gating rule, immediate reductions, and protective legs use MARKET
    (`live_adapter.py:2136-2158,2592-2596`).
- **Staged CNC financing** (`financing.py`): increases are authorised only against confirmed reductions, and funds
  are read under the account lock.
- **Ingestion, ledger and repair.** `live_ingestion.py` handles broker fills through the barrier, attribution and
  consumption. `live_lane_ledger.py` records lane-owned fill effects. `live_repair.py` offers abandon residual and
  abandon staged dependent. The dated cleanup can resolve an uncertain step from an owner's broker evidence
  file when the failed intents carry no broker order (`live_repair.py:634`). These repairs never re-send.
- **Weight sizing: one rule.** `financing.weight_target_quantity` (weight × buffered capital / price, floored to
  the lot) is shared by admission, paper and live. Fixed in Phase 0 (`3ceed0e`); live used to round a sub-lot
  weight up to 1 lot.
- **Freeze-quantity slicing: via Kite autoslice.** Every step remains one API order for its full quantity, with
  `autoslice=true` on live F&O sends (`live_adapter.py:2104-2125`); Kite creates the child orders and the ingestion
  ledger aggregates parent/slice fills by cumulative quantity.

### 5.7 Attribution, accounting, owner actions

- **Attribution.** A quantity-only projection per (account, strategy, environment, identity, product)
  (`attribution_models.py:211-226`). It is **not per run** and carries **no P&L**.
- **Account truth.** Account ingestion records trade facts. Manual residuals derive from unlinked
  fills and audited adjustments (`backend/strategies/account_truth.py`).
- **Live CNC splits and bonuses.** Account ingestion and the order preflight compare Kite's settled and T1
  share total with the saved reading. A clean increase with an inverse change in Kite's average cost and
  insufficient trade evidence opens a case for each strategy holding the share. The case blocks new buy and
  sell proposals and writer sends with `CORPORATE_ACTION_SUSPECTED`. The owner can list cases at
  `GET /api/platform/corporate-actions` and POST `/{id}/confirm` with a `new:old` ratio or `/{id}/dismiss`.
  Confirmation waits for open orders and replays a durable quantity adjustment. It rounds down to whole shares,
  retains the full cost basis, and records the discarded fraction without booking cash. Daily loss and journal
  episodes replay the adjustment alongside fills. The holdings close price has no exchange-adjusted comparison
  or dated adjustment marker, so a price drop before the demat credit by itself cannot open a case
  (`backend/strategies/corporate_actions.py`, `backend/broker_api/account/portfolio_snapshot.py`,
  `backend/broker_api/orders/service.py`, `backend/strategies/daily_loss.py`,
  `backend/journaling/repositories/episodes.py`).
- **Execution attribution** preserves the run-provided strategy name and family when merging
  order metadata (`backend/algo_runtime/execution_attribution.py`).
- **Per-run P&L** exists only for paper display (`paper_runtime/run_state.py`).
- **Strategy realized P&L** is derived on demand for the daily-loss controls
  (`backend/strategies/daily_loss.py`): today's attributed fills folded at average cost. It is not stored on the
  projection.
- **Owner actions** (`backend/api/services/owner_actions.py`):

| Action | Paper | Live | Notes |
| --- | --- | --- | --- |
| Cancel pending | EXISTS | EXISTS | Reductions and protective legs cannot be cancelled |
| Dead-submission disposition | EXISTS | EXISTS | |
| Option owner exit | EXISTS | EXISTS | One POST authorizes the whole structure exit. Both stages carry the same `action_id`. GET reports `closing shorts`, `selling hedges`, or `done`, and reports `needs_action` when progress stalls. Live legs use the frozen Kite token or resolve it from the instrument catalog. An exit during live entry fences unsent entry legs (`option_run_repair.py`, `entry_abort.py`). |
| Interrupted live option entry | EXISTS | n/a | Runtime recovery (`runtime_recovery.py` `recover_interrupted_option_entries`) closes confirmed fills after a job dies or the entry release deadline expires. Entry-abort fencing records a named terminal `rejected` outcome with `not_sent=true` on proven-unsent steps. A broker-backed or unresolved entry claim stays with reconciliation before staged exit can close the hedge. |
| Margin on live option approval | EXISTS | n/a | Live option entry requests store Kite basket margin (`basket_order_margins`, positions considered) in `decision_evidence.margin`: required, final, available, checked time, source `kite_basket` or `unavailable`. Shown on the approvals inbox. Paper option fills reprice the whole open paper option book with Kite basket margin (positions not considered); each leg records `margin_in_use` and `margin_source` (`kite_basket` or `estimate` when no Kite session). |
| Flatten | EXISTS | EXISTS | Live non-option books use the attributed reduction executor and durable attempts. The request returns in progress after ten seconds while the status route reports each book. Live owner option exits account for every physical child and keep hedges until shorts are settled. Paper uses the governed plan path (`owner_actions.py`, `option_run_repair.py`). |
| Kill switch (`POST` and `GET /api/platform/kill-switch`) | EXISTS | EXISTS | Owner session and same-origin POST with `confirm: "FLATTEN ALL"`. Persists the operation, closes all live lanes, requests every active job stop, runs account close including manual positions and working orders, then flattens paper books. POST waits up to ten seconds. GET shows live finality, account-close rows, reasons, remaining exposure and the GTT warning. |

- **Live Flatten send fence.** The hosted adapter locks its submission inside the Kite claim transaction and
  attaches the claim before handoff. Flatten takes the strategy book lock, then submission row locks in plan
  and step order. The writer takes the account-entry lock when required, then the coordinate lock, then
  the submission row. Flatten reads claims without taking writer locks. A releasing submission can be
  rejected when no broker ID or claim exists and its intent is absent or has a typed failed-send proof.
  Dead submissions stay visible as individual blocked items. Affected books wait for proven claim settlement.
  Unresolved protective stages hold their run and books of the affected underlying
  (`backend/api/services/owner_actions.py`, `backend/api/services/flatten_fence.py`, `backend/strategies/live_adapter.py`).
- **Kill-switch dead jobs.** A job counts as stopped when stop was requested, its lease expired more than
  `IDEMPOTENCY_PROCESSING_TTL_SECONDS + 30` s ago and the account has no open Kite write claim
  (`kill_switch.py` `_dead_lease_reason`). Otherwise it is listed as waiting with `write_claim_open` or
  `write_claim_unreadable`.
- **Kill-switch recovery.** The owner-action journal links each manifest atomically to the live close. An
  existing owner account close is adopted. Recovery reasserts lane closure and job stops only while the
  live part is active on the original IST day. A settings-route lane change records `ended_by_owner` with
  the actor, audit ID and time. It ends the live part, as do verified completion, the three-close limit,
  a closed exchange and exposure that needs owner action. A fresh confirmed POST after any final live state
  starts a new operation. Previously sent orders keep reconciling from broker evidence without new placements
  or cancellations by the retired close. Their claims fence the affected coordinates. An interrupted paper
  pass resumes books it had yet to attempt. Failed job stops or paper books keep the overall result incomplete
  and remain visible for the owner. A closed exchange keeps its positions listed for a new confirmation after
  it opens. There is no AMO (`backend/api/services/kill_switch.py`, `backend/execution/reduction/account_close.py`).

- Historical order projections can carry locally derived
  terminal statuses. Owner repair and staged protection require broker terminal proof
  (`backend/api/services/owner_actions.py:540`,
  `backend/options/protection/staged_exit.py:599`).
- **Live recovery.** Settlement and continuation share the in-flight checks. An order is covered by a broker
  terminal status or by ingested trades that match its account, order ID, side and coordinate and sum to
  exactly its durable ordered quantity. The quantity comes from a broker order event or, when no event exists,
  a hosted submission for one unsliced order. Partial fills, overfills, and an `EXPIRED_EOD_DERIVED` projection
  cannot provide fill-based proof (`backend/strategies/settlement.py:405`, `backend/strategies/continuation.py:1184`).
  Linked trades across all bound live runs and audited owner reclassifications are added once per book and
  exchange/symbol/product. Any nonzero coordinate keeps execution work outstanding
  (`backend/strategies/settlement.py:175`). A reconciliation blocked by outstanding work returns HTTP 409
  and records the previous proof time as ISO text in its blocked audit (`backend/api/routers/strategies.py:2929`).

---

## 6. Options subsystem

- **Owner chain settings: EXISTS.** `GET/PUT /api/platform/options-settings` persists the always-on set, cadence,
  tick-driven mode, minimum compute interval and idle stop time in the singleton `platform_options_settings` row;
  writes append `platform_options_settings_audit` and update running sessions without a restart. The response also
  reports available underlyings, current session age/token state and why each session runs (`always_on`, `position`,
  `strategy`, or `recent_use`) (`backend/api/routers/platform.py`, `backend/platform/options_settings.py`).
- **Expiry selectors: EXISTS.** `nearest`, `current_week`, `next_week`, `current_month` (the last expiry of the
  month), `next_month` (the last expiry of the following month) or an explicit date
  (`backend/options/market/expiry_selectors.py`). SENSEX/BANKEX selector legs resolve on BFO.
- **Relative strikes (ATM ± N, ITMn/OTMn, `delta_target`): EXISTS.**
  - They are resolved by `resolve_selection` (`backend/options/market/service.py:115-240`,
    `selection.py:16-223`), exposed to workers at `.../selection/resolve`, and wrapped by the SDK helpers
    `resolve_offset_leg`, `resolve_delta_leg` and `resolve_spread` (`sdk/.../options/resolvers.py:97-157`).
  - Proposals may use `selection` legs. The production chain resolver selects a contract and the compiler resolves
    its identity from the pinned catalog. Ready-made entries use exact-strike selections so a later ATM move cannot
    change the geometry whose premium set the stop (`backend/strategies/proposals.py:244-279`,
    `backend/strategies/compiler/chain_resolver.py:77-122`, `option_structure.py:485-574`).
  - **Lot size.** When a leg omits `lot_size`, the resolver uses the contract's lot size from the chain snapshot.
    If none is available it refuses with `OPTION_SELECTION_LOT_SIZE_UNAVAILABLE`. Fixed in Phase 0 (`391adf0`); it
    used to default to 1.
- **Ready-made paper structures.** `GET /api/options/ready-made/structures` lists choices.
  `POST /api/options/ready-made/preview` accepts the structure plus optional explicit `legs` (1-8 exact contracts
  sharing one expiry), `exits`, and `tag` (`plan` or `intuition`). Explicit legs replace distance/delta/wing
  selection; duplicate option-type/strike pairs and calendar legs are refused
  (`backend/options/strategy/ready_made.py:27-92,159-170`).
  - `defaults` and the merged `exits` carry `index_lower`, `index_upper`, `premium_stop_pct`,
    `premium_target_pct`, `trailing_pct` (`activate_pct` and `giveback_pct`), `time_exit`, and `max_loss_inr`.
    An explicit null disables the corresponding rule. An `exits` object opts into the new family defaults
    unless it supplies legacy point or INR fields without a v2-only field or `use_family_defaults: true`.
    Legacy-only requests retain their prior family rules and return the legacy fields in `preview.exits`.
    Top-level stop and target aliases count as legacy inputs. Requests that omit both `exits` and
    `use_family_defaults` use the legacy MTM policy. A null top-level `stop_inr` retains the legacy default.
    `defaults` always uses the new shape
    (`backend/options/strategy/ready_made.py:593`).
  - Neutral short-premium baskets (condor, iron fly, short straddle or strangle) stop outside either short
    strike, stop on a 100% premium loss, and target 50% of entry credit. Directional debit baskets have one
    adverse index stop and one favorable index target, a 40% debit loss stop, and a target of 50% of maximum
    profit for a debit spread or 100% gain on the debit for a single long. Long-volatility straddles and
    strangles default to a 30% loss stop and 50% gain target. Each family defaults to a 30% premium trailing
    activation and a 15-percentage-point giveback, an exit at 15:15 IST, and a null optional INR loss cap.
  - Preview `rules` include the rule's `metric`, `operator`, and `action` alongside its key, label, role, unit,
    threshold, distance and signed `inr_at_trigger` estimate. For a percentage trail, that estimate is the
    activation percentage minus the giveback percentage, multiplied by absolute quoted entry premium and divided
    by 100. An INR trail uses the same subtraction in rupees. The threshold and distance describe activation.
    Index and time rules return null for `inr_at_trigger`. Legacy point thresholds are displayed as a percentage
    of entry premium. Their frozen rule still evaluates the absolute mark in points. The compiler freezes v2 `protection_policy.exits`
    and executable `protection_policy.rules` into the plan and option run. `tag` is copied into the result and proposal metadata
    (`ready_made.py:368`, `backend/options/execution/plan_binding.py:1539`).
  - `margin` is the read-only Kite basket requirement plus live available balance (source `kite_basket`), cached
    for 15 s per leg set; a broker/read failure leaves it null and appends a warning. The route runs this network
    read off the event loop (`ready_made.py:596-651`, `backend/options/api/market_router.py:104-121`).
  - The worker options preview accepts the same `structure` request for the hosted example. The owner creates the
    version with trade and data capabilities. Naked shorts carry a stop, and admission still applies the owner and
    platform risk policy (`backend/options/api/worker_options_router.py:261-286`,
    `backend/strategies/admission.py:389-665`).
- **Selected-leg templates.** `backend/options/strategy/compiler.py` also accepts caller-selected legs on the worker
  preview route and emits rules in the enforced vocabulary, including index boundaries and premium or MTM rules.
- **Option runs** (`backend/options/execution/`):
  - `OptionRunState` and the status lifecycle, including `adjusting` and `settled` (`models.py:12-142`,
    `lifecycle.py`).
  - Settlement validates run ownership and structure digest and moves the run to `settled` in one transaction; the
    option settlement axis is scoped to strategy plus environment and reports `satisfied`, `failed` or `unknown`
    (`protection/expiry_policy.py`).
  - Durable store with CAS on status and generation (`durable_store.py:409-506`).
  - A generation history with all generations kept (`execution.py:2380-2413`).
- **Adjust: EXISTS for paper and live.**
  - **Resize** keeps the same expiry and changes the quantity.
  - **Roll** is triggered when the desired expiry differs from the held one (`execution.py:1644-1652`). It acquires
    first, SELL acquires are hedge-gated, and the old generation is released behind
    `RULE_OPTION_ROLL_RELEASE_GATE` (`live_sequence.py:129-132,895-920`). It completes only when the released legs
    are proven flat.
  - Admissibility refuses, each by name: not owned, adjust already in flight, stale basis, short left unhedged,
    owner unknown (`plan_binding.py:1191-1300`).
  - **The strategy decides when to roll.** The expiry watcher starts expiry-day staging for eligible
    scheduled and legacy option structures. One-off builder runs are handled by worker protection,
    which begins the staged exit at the 10:00 IST window one verified trading day before expiry and
    continues under its durable claim through short closure and hedge release. The journal records
    `expiry`. The same worker protection stage claims and fill evidence govern these exits.
- **Hedged live entries.** A dependent short requires full hedge fill proof and the required net quantity still
  held on each hedge leg in the option run ledger. An exit request fences proven-unsent entry steps under the
  live book lock. Protection and owner exits use this fence, and the kill switch runs it before account close.
  A withheld short expires after `OPTION_SHORT_RELEASE_DEADLINE_SECONDS` (default 60) from its last required
  hedge fill. Runtime recovery then closes the orphan hedge through staged exit. A flat run with settled entry
  steps moves to `exited` (`live_service.py`, `live_adapter.py`, `options/execution/entry_abort.py`).
- **Staged exit**: shorts close first, and the stage is made durable before the send
  (`backend/options/protection/staged_exit.py`, `exit_builder.py:50`).
  An owner exit stores its authorization with the journal entry before submission and links each stage
  to that action. The existing reduction recovery worker checks active owner exits every second, resumes
  them after an app restart, and runs one indexed-status candidate query every 15 seconds while idle.
  Protection defers during an active owner exit and can take over once the action is stalled or failed.
  Live hedge release still requires terminal short receipts and their fills on the owning run.
  After 30 seconds a stalled action records its reason and uses the existing owner alert path.
  A flat run records completion, and unknown sends remain fenced during any takeover
  (`backend/api/services/option_run_repair.py`, `backend/execution/reduction/recovery.py`).
- **Live exit sizing.** Staged protection and owner reductions cap closes at fresh Kite net quantities.
  Hosted non-CNC reductions recheck the matching Kite position before sending and refuse if the full
  requested quantity is unavailable (`backend/strategies/live_adapter.py`).
- **Protection ownership**: one owner row per run with an `owner_epoch` CAS (`ownership.py:340-737`). The entry
  claim is at `plan_binding.py:2199-2217`.
  - **PARTIAL:** `transfer()` has no production caller.
- **Repair** (`repair.py`) covers partial entry, partial exit, cleanup and a finished adjust. An ambiguous run
  escalates.
- **Position Greeks: EXISTS.** The option-run route aggregates fresh per-contract Greeks with signed open quantities
  and reports an unavailable value when the run or a leg's market evidence is missing
  (`backend/api/routers/strategy_option_runs.py:822-893,1065`, `backend/options/market/greeks.py`).
- **UI.** The strategy detail page has a run panel. On `/options`, the chain and payoff builder can launch a one-off job or daily schedule through `POST /api/strategy-ideas/launch`. Live builder entries require approval.
  See `frontend-next/features/options/components/{options-chain-page.tsx:178,builder-panel.tsx:206}`, `backend/api/routers/strategy_ideas.py:225-251` and `backend/api/services/strategy_idea_launch.py:171-216`.

## 7. Protection (risk exits)

- **Generic runtime: EXISTS.** The first tick schedules an immediate evaluation. Further ticks within 250 ms
  coalesce into a trailing pass. Routing uses the latest successfully completed token map. A pending refresh
  cannot suppress an earlier success, and a late older result cannot overwrite newer routing. After removing
  listeners, graceful shutdown waits up to five seconds for scheduled work. The timeout logs unresolved work
  and leaves any ongoing evaluation running until process shutdown. A crash can interrupt an exit.
  See [scheduler](../backend/api/services/protection_scheduler.py) and [shutdown](../backend/app/background.py).
  Order updates schedule every exit-in-flight run. The 5 s loop remains a watchdog (`WORKER_PROTECTION_ENABLED`,
  `WORKER_PROTECTION_INTERVAL_SECONDS`). Watchdog runs are evaluated concurrently (default 8), with a per-run lock
  preventing overlapping in-process evaluation. Option protection checks in-memory prices first. Missing,
  stale or invalid index and leg observations share a Redis MGET bounded to 100 ms per evaluation.
  The default stream path checks all index and leg timestamps against one clock reading after retrieval.
  If Redis is needed it rechecks the whole basket, including local hits, after the wait. Future and stale
  prices remain invalid. Replacements must pass token, price and freshness checks. If both sources fail, affected metrics remain
  unavailable (`backend/app/background.py`, `backend/options/protection/live_metrics.py`).
  - Rules (`backend/api/services/protection.py:117-613`):
    - per position: SL %, target % and trailing SL %
    - basket: SL %, target %, trailing activate/drawdown
    - `worker_stale` exit
    - MIS square-off (NSE 15:20, NFO 15:25 by default; `background.py:20-35`)
  - Live prices come from `realtime_positions_service` (`worker_protection.py:427-483`).
  - A durable claim precedes any submit. Structures exit through `StagedStructureExit`; others exit the whole book
    (`protection_runtime.py:58-313,633-784`).
  - Exit orders are MARKET with Kite `market_protection=-1`; live F&O exits also use Kite autoslice
    (`protection_runtime.py`, `options/protection/exit_builder.py`).
  - An exception after a generic exit send is persisted as unresolved. Later ticks reconcile durable order
    references against the intent and broker book. Missing evidence leaves the attempt unresolved
    (`protection_runtime.py`).
  - A fresh exit claim has a 2 s in-flight grace. After that, an incomplete staged exit continues under the same
    claim even if its triggering metric has cleared; metric-only writes are limited to once per 5 s per run.
  - The `worker_protection` heartbeat records `last_breach_to_submit_ms`, measured from the scheduling tick through
    a successful exit submission.
- **Standing protection for interval MIS.** The predecessor stays in the protection loop until the successor's
  credential handoff commits. That transaction retires the predecessor and transfers the stop rules and trailing
  extrema. A slot can replace the price rules with `ctx.run.update_backend_protection(...)`. The server owns stale-worker
  and market-close exits. Flat books retire their standing rules.
  - A stop claim takes the same strategy lock as scheduled dispatch. It fences the worker and waits for any already
    dispatched order to settle. It then reduces the current attributed MIS quantity through the paper plan executor
    or live reduction executor. The durable claim survives a finance-app restart.
  - The MIS square-off lead time is applied to the verified session close, including early closes. Live interval MIS
    entries use that same cutoff. Clean worker completion removes the stale heartbeat while leaving the square-off
    clock and price protection active.
- **Option rule vocabulary: EXISTS for paper and live owner runs.**
  - Rules use `index_ltp`, signed `combined_premium` in points per entered basket unit, `strategy_mtm` in rupees,
    `premium_change_pct`, `max_profit_captured_pct`, `open_quantity`, `net_delta`, `net_gamma`, `net_theta` and `net_vega`. The premium
    metric combines the priced closes already executed with the marks of the remaining legs. The same fills and
    marks drive whole-run MTM. Live staged fills carry their account-scoped execution prices. Hosted partial exits
    record confirmed quantities under the run lock, and a later complete price sample can value the unpriced
    remainder. `premium_change_pct` is signed profit
    divided by absolute filled entry credit or debit. A debit spread target uses the expiry payoff and actual entry
    fills to determine maximum profit. Frozen `combined_premium_change_pct` rules retain their loss-positive sign
    (`backend/options/protection/metrics.py:95`, `live_metrics.py`, `staged_exit.py`,
    `backend/strategies/live_ingestion.py:879`, `backend/options/execution/durable_store.py:721`).
  - Net Greeks require confirmed signed fills for each current leg and fresh contract observations. A pinned
    instrument token must match. Older legs without a token use symbol matching. Unavailable Greeks leave
    independent price and time checks in place. Theta is theoretical ₹ per day and vega is ₹ per IV point
    (`backend/options/protection/{models,live_metrics}.py`, `backend/api/services/protection_runtime.py`).
  - The option-run detail endpoint reports `pnl.premium`, `pnl.mtm`, and profit-positive
    `pnl.premium_change_pct`. A closed run returns realized P&L when its own priced fills prove the entire close.
    Missing fill quantities or prices return an unavailable result with a reason
    (`backend/api/routers/strategy_option_runs.py:813`).
  - A trailing stop tracks `premium_change_pct` or legacy `strategy_mtm`. `activate_at` arms it, `trail_by` must
    be positive, and `best` only ratchets upward from fresh snapshots. The exit fires when its metric is at or below
    `best - trail_by`. Without a fresh snapshot, trailing rules are skipped; stored state alone cannot arm or fire
    them. When no precedence is supplied, trailing rules are checked after hard stops and before targets; the
    canonical order is `emergency_guard`, `hard_stop`, `trailing_stop`, `profit_target`
    (`backend/options/protection/runtime.py:62-98,113-147`,
    `backend/options/protection/evaluator.py:54-102`, `backend/options/strategy/models.py:94-98,175-181`).
  - On a verified NSE trading day the watchdog evaluates `time_exit` for entered runs at or after the frozen
    IST cutoff, including when there are no ticks. A null cutoff allows the basket to carry subject to its
    other protection and expiry rules (`backend/api/services/protection_runtime.py`,
    `backend/strategies/market_session.py`).
  - The ratcheted state is persisted under run metadata `trailing_stops` before any exit claim. Ordinary run
    saves preserve that key, and only `update_trailing_stops` moves it, so the best value survives a restart
    (`backend/api/services/protection_runtime.py:821-833`,
    `backend/options/execution/durable_store.py:65-79,622-650`).
  - Event-driven protection derives the run's index, option-premium, MTM, open-quantity and configured Greeks
    from fresh ticks/fills, then replaces the entire durable snapshot. Each metric records observation time and
    availability; missing/stale live values are never backfilled from older metadata and cannot trigger an exit
    (`live_metrics.py`, `durable_store.py`, `metrics.py`, `protection_runtime.py`).
  - A triggered owner-run verdict both **blocks** increases (`OPTION_ADJUSTMENT_PROTECTION_ACTIVE`,
    `OPTIONS_PROTECTION_TRIGGERED`) and submits the run's short-first staged exit. Confirmed fills and terminal order
    states are read in account-scoped batches; cancelled/rejected unfilled remainders receive a new fenced attempt,
    while hedges remain held until every short is proven closed. Once staged fills prove the live run is flat
    and no stage order remains working, the run moves to `exited`. The same transaction releases protection
    ownership, clears the action state and removes the active stage reference (`staged_exit.py`, `ownership.py:743`).
  - Live staged-exit retries are fenced (`stage_fills_pending`). Before another close leg is sent, the engine
    checks earlier submitted or partial stages on the same coordinate, even when the new digest or size differs.
    The prior attempt must be terminal at the broker and every filled quantity must be recorded on the run's own
    trades. Missing or unreadable evidence keeps the stage fenced. A zero-fill rejection still retries after its
    backoff, and a partial fill shrinks the retry (`backend/options/protection/staged_exit.py:939-1009,1564-1589`).
  - Paper owner protection reads account-scoped paper order receipts and actual fill prices, claims the option run's
    exit transition, and releases ownership after confirmed flat. It can act after the hosted worker closes
    (`backend/options/protection/paper_exit.py:14`, `backend/api/services/protection_runtime.py:127-158,679-850`).
- **Kite backup alerts.** `OPTION_BACKUP_STOP_ENABLED` defaults to false and permits notification only.
  `backend/options/protection/backup_stop.py` can preview a directional index stop with short buy-backs
  only. Neutral and two-leg structures remain server-protected. No new ATO is placed. Existing alert
  liabilities are checked even with the switch off. Unclear retirement or possible fills block overlapping
  sends until reconciled. A fired alert has no verified mapping to all resulting broker orders.
- **Owner policy with generic position rules: fixed** in Phase 0 (`2502123`). It was confirmed by
  `test_generic_owner_rules_do_not_block_a_resize`: metric-less rules made every resize-up or roll acquire
  "unreadable". `_option_protection_block` now skips metric-less rules; an unsupported option metric still fails
  closed.

## 8. Other features

**25 December release.** [Verification and limitations](research/2026-12-25-ai-and-screener-fixes.md) and [approved engineering plan](plans/2026-12-25-screeners-alerts-ai-master-plan.md#approval).

- In-app Pi instructions in `frontend-next/lib/server/assistant/skills.ts` use question and evidence context. The assistant identifies the actual return session, labels unverified saved prices and distinguishes a news sample from the price interval. Chat can open an editable draft for one price or RSI threshold, a close crossing EMA or SMA, two averages of the same type crossing, or a percentage move between completed candles. RSI and average rules default to daily. Percentage requests require a candle interval. Ambiguous direction requires a choice. A named pause request opens a search. The model has no alert-write capability.
- The options specialist reports valid per-strike IV and OI coverage across up to 22 nearby NIFTY legs. The first observed OI of the session is the baseline. Chat explains why IV rank needs comparable history and full-expiry PCR and max pain need a complete chain.
- The screener uses completed daily bars by default. A live scan can also read today so far (see below). It compares both sides at consecutive observations. Fixed levels count on touch. Percentage candle changes use the previous completed bar. The NSE equity scan consumes only contiguous verified closed sessions. Schedules respect verified hours and skip prior dates. The scanner omits unknown matches and cannot send attachments for a partial run.
- A paused screener revision cannot publish a scheduled run. Explicit manual runs and existing queued messages remain possible. Triggered and expired alerts are distinct from active ones. Deliveries group changes per attachment, run and channel. Both invalid saved scans were archived in production on 25 December 2026 at 17:51 IST with their history kept. The review of historical subscriptions is pending.
- **Alerts pages, deployed.** `/alerts` has two tabs. Watching lists every running and paused rule with its condition in words, last check, live price and distance to a fixed price level, with Pause, Resume or Watch again on the row. A select finds drafts, finished, expired and archived rules. Triggered is a feed from `GET /api/alerts/triggers` (`backend/api/services/alert_triggers.py`). `backend/alerts/explain.py` turns the stored evidence into a reason such as "Price crossed above 100: it was 99.40, then 100.20". Changes from one screener run stay together, and each entry shows its delivery outcome.
- One form (`unified-alert-editor.tsx`) creates and edits alerts from the page, a holding, the index chart or a chat draft. A draft link may omit the side; the form then asks for it and stays disabled. Telegram and ntfy are opt-in. An in-app-only alert is allowed. Editing a paused alert keeps it paused (`activate?keep_state=true`). `POST /api/alerts/workflows/{id}/watch-again` restarts a finished one-time alert without firing on the price it is already past. The "Keep reminding" choice now saves the `reminder` trigger; before, it was saved as a plain crossing and never repeated.
- **Markets and overnight moves, deployed and awaiting a live session.**
  - The `nse_equity` session covers NSE, BSE, NFO and BFO on the verified NSE calendar (`registry.py` `SESSION_EXCHANGES`). MCX and currency are unchanged.
  - `change_pct` works in alerts on the live price only. It uses the previous close in the tick (`ohlc.close`). A tick without one is unknown and never fires.
  - The first price of a day is compared with the previous close when the alert was on before the open. A stock that opens past a level now fires. Before, the overnight silence cleared the comparison and the alert stayed silent (`predicates.state_at_previous_close`, `trading_time.watching_since_open`). Rules with indicators, sequences, percentage baselines or candle counts still start the day without a comparison.
  - The last candle of one session and the first of the next are neighbours, including across weekends and verified holidays (`trading_time.is_session_break`). Before, intraday candle rules missed overnight crossings and daily rules missed every Friday-to-Monday crossing. A candle missing inside a session still prevents a crossing.
  - A live price rule still resets after five minutes without a tick inside a session, so a contract that trades rarely can pass a level unreported.
  - `expiry.end_finished_alerts` runs once a minute. An alert on an expired contract ends with one notice, or silently when paused. An alert past its chosen end date ends without a message. Contracts never roll.
  - Instrument search matches every word ("NIFTY 24000 CE") and lists shares first, then the nearest contract (`catalog.search`).
  - Measured locally: a 500-stock scan with two EMAs and RSI took 6.2 s and held the event loop 5.2 ms at the median and 10.3 ms at p99 in the same process, against 0.1 ms and 0.3 ms in its own process. The `alerts-standalone` worker already provides that separation.
- **Position and combined-premium alerts, deployed and awaiting a live session.** A `watch` block (`backend/workflows/watch.py`) names one of four things: chosen option legs, the at-the-money straddle or strangle, a holding or position, or an option run. `watch_sources.py` reads the values and `backend/api/services/alert_watchables.py` lists what can be watched. A missing leg price makes the value unknown and never fires. Stop and target distances are known only for share strategies with percent stops and for option-run rules. Otherwise the owner types the level. Stops placed by hand at the broker are not read.
- **Alert evaluation speed, deployed.** A price tick is now handled as it arrives. A local replay of 60 ticks went from 2 handled, up to 19.8 s late, to all handled without measurable delay (`_local/alerts-build/latency.py`). Phone delivery time in a live session is not measured.
- **Full screener, deployed.**
  - Rules are functions in `registry.FEATURE_FUNCTIONS` with their own wording. `backend/alerts/rule_features.py` does the arithmetic. They cover averages, breakouts, 52-week range, gaps, volume, volatility, candle shapes, trend, strength against NIFTY 50, the sector and the list, weekly and monthly candles, and company results.
  - A rule can hold on the latest close, on any of the last days (`within_bars`) or on each of them (`for_bars`). Groups accept all, any, not and `at_least`.
  - One evaluator serves the scan, the reason a stock is listed and past results (`backend/screeners/runner.py`). `POST /api/alerts/screeners/preview` and `POST /api/alerts/screeners/past-results` save and send nothing.
  - Past results use today's stock list, so dropped companies are missing. They are close to close and before costs. Company results hold only the latest values and are refused in past results.
  - Ready lists (`universes.ready_lists`) are the three indexes, F&O stocks, each NIFTY 500 sector and My holdings. My holdings uses the shared read-only Kite portfolio read (`platform._read_portfolio`), so it needs a working Kite login. Shown matches can be saved as a fixed stock list.
  - A schedule is optional. A scan without one runs only when asked. Run details report new stocks, days listed and stocks that left, compared with the previous trading day of the same version.
  - The runner reads ten spare candles (`SPARE_BARS`), so a stored candle on a day the calendar calls closed does not leave a 252-session rule one session short.
  - One form (`frontend-next/features/alerts/components/scan-form.tsx`) creates and edits scans. It replaces the short composer and the advanced editor.
  - Rules on the day use completed daily candles unless the scan has `screener.live`. A 52-week range means 252 sessions.
- **Live scanning, option and company-date rules, deployed and awaiting a live session.**
  - `screener.live` adds today's unfinished candle from one quote request per 500 stocks (`backend/screeners/market_reads.py`). A stock with no trade today or a changed price basis is unknown.
  - A second `filter` stage of 5, 15 or 60 minutes checks finished candles within the day, for the 60 best-ranked matches and up to 90 s per run. Opening range and session VWAP exist only there. The candles are read from Kite for the run and not stored.
  - Delivery percentage comes from the exchange's daily file, kept in memory, and is always for the day before.
  - Requested scans, previews, past tests and candle fetches run one at a time on their own thread (`backend/screeners/scan_lane.py`), with three waiting and a 429 after that. The app's routes answer within 20 s, and the page asks again for a slow result (`GET /api/alerts/screeners/trials/{id}`), so the web proxy keeps its normal 30 s limit. Worker-token routes still wait for the whole result.
  - Candle reads of scheduled and requested scans take turns. Scan quotes go through the shared `QuoteBatcher`, behind protection. A one-second Redis key (`kite:quote:turn`) keeps the standalone alerts worker and the app from quoting in the same second. Without Redis, quotes go ahead as before.
  - Option rules (`option.*`) and option scans read `assistant_option_samples` through `backend/workflows/option_archive.py`. Nothing else records. They cover the nearest NIFTY expiry, five strikes each side, every five minutes. IV rank needs 60 sessions; four were stored on 25 December 2026. Past results are refused.
  - Company dates (`event.*`) come from the exchange's public board-meeting and corporate-action lists, kept in memory for three hours. Only announced dates are known. An unreadable list makes the rule unknown, not false. Scans only, no past results.
- **Messages, deployed.**
  - Each destination has optional quiet hours, one daily time and strategy news (`backend/notifications/preferences.py`, stored in `channel_references.destination`). Held messages leave as one. Alerts and scan messages marked `urgent`, strategies' own messages and strategy failures are never held. A changed choice does not move messages already waiting.
  - Assistant ntfy pushes retain their confirmed research schedule. Both the assistant and destination quiet hours apply when queuing and sending. Eligible triggers group after both windows end. A digest due during quiet hours stays in the app. Already queued pushes expire at the first quiet start or the existing deadline, whichever comes first. Editing channel preferences preserves consent. Changing the target or its secret reference requires confirmation again (`backend/assistant/delivery.py`).
  - `strategy_news.py` runs inside the delivery worker every 20 s and reads `strategy_jobs` only. It reports starts, stops and failures of the last 15 minutes, once each.
  - An alert can be paused until a time, up to 31 days (`pause?until=`). The existing once-a-minute sweep resumes it.
  - A scan run sends one message in plain words. Messages have no link to the app, because no public app address is configured.
- **Daily trial check, deployed.** `python -m backend.workflows.trial_check [date]` runs after 15:45 IST and only reads. It works out each candle alert again from Kite's final candles, compares fixed-price alerts with each minute's range, and checks scan runs and messages for missed, false, repeated, failed or slow ones. Alerts on calculated numbers, lists and rules of several stages are listed as not checked.
- Not built: news about a holding, copies of alerts in Kite, near-the-strike alerts, live NIFTY 500 candles, and moving the assistant's scheduler into the shared engine. The canvas editor, the Classic, Rankings and Drafts pages and the old tables stay until five live sessions pass and the owner approves their removal.
- The pre-open recheck now covers three verified sessions for the configured daily instrument lists. Success requires the requested final date. This cannot certify older adjusted prices or supply missing historical membership and weights.

- **Alerts and workflows: EXISTS** (`backend/workflows`).
  - They run inside finance-app by default (`ALERTS_EMBEDDED=true`) and share its SQLAlchemy engine and tick bus.
    The standalone worker remains available through the `alerts-standalone` Compose profile. Both modes contend
    for the same refreshed Redis lease `alerts:engine:owner`. A PostgreSQL session lock blocks takeover while
    the previous engine drains. On lease loss, the embedded engine stops its components, alerts the owner, backs
    off, and waits to acquire ownership again. The standalone engine exits with an error after lease loss
    (`backend/workflows/worker_entry.py:436-560,1244-1357`, `backend/app/bootstrap.py:1014-1021`).
  - Component crashes restart with 1–60 s exponential back-off; five crashes in ten minutes stop that component
    and alert the owner. Finance-app publishes one-minute event-loop lag p50/p99 and pauses only screeners for ten
    minutes when sustained lag coincides with an alerts evaluation/screener run.
  - Clocks: `ltp` or `candle_close`. Sessions: NSE/BSE/NFO/BFO, MCX, currency.
  - Operators: gt/lt, crosses, within, rises/falls %, breaks previous high/low.
  - Indicators: sma, ema, wma, rsi, macd, atr, bollinger, supertrend, vwap_session, volume.
  - Also all/any/not groups, sequences, breadth, pairs, relative strength, fundamentals, and a canvas editor
    (`models.py`, `registry.py:20-233`).
  - **Alerts only notify. They never trade.**
- **Screeners and universes: EXISTS.** Screeners run on NSE-calendar schedules with rank and top-N attachments.
  Universes are resolved every 300 s (`backend/screeners`, `worker_entry.py:896-951`).
- **Notifications: EXISTS, outbound only.** Telegram `sendMessage` and ntfy (`backend/notifications/adapters/`).
  There are **no inbound commands**.
- **Owner alerts:** risk/action alerts send directly to ntfy via `SCHEDULER_NTFY_URL`, independent of the
  alerts-worker, for protection exits/triggers, unknown order outcomes, approvals, blocked kill-switch targets
  and repeated broker-login failures. Alerts deduplicate per stable key for 300 s by default
  (`OWNER_ALERT_COOLDOWN_SECONDS`).
  - Live order outcomes also push: one synchronous listener on `MarketDataRuntime.add_order_update_listener`
    (`backend/app/bootstrap.py:483-491`, `backend/platform/order_alerts.py`) alerts on `COMPLETE`, `REJECTED`,
    `LAPSED`, and on `CANCELLED`/`CANCELED` only when `filled_quantity > 0`; every other status (OPEN, UPDATE,
    unfilled cancels) is ignored. It dedupes `(order_id, status)` in memory (bounded at 5000) and passes
    `key=order:<order_id>:<status>` to `alert_owner_nowait`. Set `ORDER_ALERTS_ENABLED` to `0/false/no/off` to
    disable (default on). Paper orders never reach the broker, so they never alert.
- **Journal and analytics: EXISTS.** Daily, weekly and monthly journal; episodes with notes; analytics for
  summary, strategy, equity, costs and paper-vs-live; the live journal projector (`backend/journaling`,
  `api/routers/{journal,analytics}.py`). Hosted strategies: paper and live fills land on a journal run keyed by
  the strategy run. Episodes for a bound strategy follow its fills by instrument and product across runs and
  trading days. An episode closes at the fill that brings the net quantity to zero. The existing maintenance
  cycle repairs projected episodes and their timeline events from the fill ledger. It reuses an episode only
  when all of its fills belong to the same trade. Empty superseded episodes retain their IDs and notes.
  Live ownership uses the same order links and run bindings as the owner
  trade view. A partial itemized fee update preserves previously recorded charges for omitted fields
  (`backend/journaling/{live_projector,runtime}.py`, `backend/journaling/repositories/{episodes,legacy_repository}.py`).
  Execution-request decisions and protection exits are attached to their originating runs
  (`backend/strategies/journal_bridge.py`). Journal rules are not enforced by admission (they carry no
  machine-checkable condition).
- **Journal v3:** `GET /api/journal/v3/day` shows one trade per option run or continuous code position episode,
  including legs, charges, exit evidence, incidents and an automatic daily review. Audited fill reassignment
  is shared by the option ledger, attribution and journal. Strategy Performance and the Analytics comparison
  use the same closed trades. A text confirmation of a flat position is separate from the exit reason. When no reason was recorded on the trigger or run, the journal checks the matching exit stage and otherwise shows unknown. See [Journal v3 API](plans/api/journal-v3.md).
  The [position lookup](../backend/journaling/repositories/strategy_trades.py) walks the existing observation index by instrument and product within the account and mode, then reads the latest mark through the requested cutoff. Existing observation history is preserved.
  The [Practice journal trigger](../backend/alembic/versions/20261223_paper_minute_marks.py) records openings, position changes and closes immediately. During price-only updates the current position holds the newest tick. The next minute's first update, a position change or removal archives the preceding mark at its actual timestamp. A historical cutoff inside a minute can return an earlier mark. No synthetic ticks are added. Live reconciliation and option protection observations retain their existing cadence.
  [Strategy P&L](../backend/journaling/strategy_pnl.py) and [idea summaries](../backend/api/services/strategy_ideas.py) seek the latest non-null option MTM through each cutoff for episodes still open in the fill ledger. [Journal detail](../backend/journaling/strategy_journal.py) keeps the observation path for relevant trades, including index-only rows for entry and exit movement. Option protection triggers and freshness checks are unchanged.
  The [latest-mark projection](../backend/journaling/repositories/strategy_trades.py) retains complete stages with order IDs for exited options, including nested legs and child orders in original order. Full incident history, persistence, open runs, archive checks and execution continue to use the original order arrays.
  Day trades carry idea ID, idea name, and setup label. The Performance endpoint accepts an idea ID
  for a rollup of its setups in the selected environment. Analytics supports `group=idea`
  alongside the setup and template groupings.
- **Paper runtime: EXISTS.** Fills, margin and charge heuristics, and account reset/upsert
  (`/api/system/paper/accounts/...`).
- **Shared runtime helpers.** `backend/algo_runtime` holds account-scope parsing, execution attribution,
  and the hosted Kite order-intent handler. The worker's Redis candle reader lives in
  `backend/api/services/market_data.py`. Strategy evaluation runs through
  the hosted supervisor or the external worker. Both runtime status responses report `algo_runtime: null`
  and continue reporting paper-runtime availability (`backend/api/routers/auth.py`, `backend/app/bootstrap.py`).
- **External signals: EXISTS.** A producer credential can submit a typed value with expiry and optional idempotency through `POST /api/worker/signals/values`. Success confirms storage. It gives no order authority (`backend/api/routers/worker_signals.py:30,59-67,252-301`).
- **MCP: EXISTS.** The Go adapter has 81 distinct tool names in `mcp/go/internal/catalog/catalog.json`. Profiles and backend capabilities filter visibility (`mcp/go/internal/policy/policy.go:110-220`).
  - HTTP startup requires a separate `KITE_MCP_HTTP_TOKEN` distinct from the worker token. Only the exact
    `/healthz` path is public. The guard rejects browser headers and compares bearer digests in constant time
    (`mcp/go/cmd/kite-algo-mcp/main.go`). The Compose overlay still defaults to the live profile and an empty
    token. Provision the token before upgrading and review the selected profile (`compose.mcp-go.yml`).
- **Auth.** A single admin user; JWT access 15 min and refresh 14 days, in httpOnly cookies (`backend/app/auth.py`).
  - The [first login](getting-started.md#set-your-app-password) uses a single-use, 15-minute code issued on the server. Existing installs continue to use the previous credential until the owner changes it in **Settings → Password**. [Credential storage](../backend/app/admin_credentials.py) keeps a password verifier and session version in PostgreSQL. [Setup and password changes](../backend/api/routers/auth.py) require an accepted origin. A credential change invalidates old refresh tokens and access checks use a version cache of up to five seconds. Open sockets may persist until reconnect. A missing credential table blocks login. Downgrade refuses to discard a configured password.
  - Worker tokens are hashed and scoped (account, modes, actions, templates).
  - **Gaps:**
    - Verify internal service authorization and proxy behavior before enabling autonomous execution.
    - Postgres and Redis are host-published with default credentials.

## 9. Frontend map (`frontend-next/app/(app)`)

**Navigation and research · deployed 24 December.** The [walkthrough](plans/2026-12-23-frontend-ux-audit.md)
covers the single-setup shortcut, IST Journal dates, matching rows in screeners, retrying an unavailable option chain
and Ask scope. The [idea list](../backend/api/services/strategy_ideas.py) supplies `sole_setup_id` only for an unambiguous setup.
The list's mode filter is for navigation. The [assistant](../backend/assistant/service.py) discards the previous
analysis context when the requested symbol changes. A candle interval does not set the analysis window.


**AI and chart Ask · DEPLOYED (20 Dec 2026).** The [optional overlay](../compose.assistant.yml) is opt-in. This installation enables research, watches and local memory. External memory sharing is off. The rail and phone More link to `frontend-next/app/(app)/assistant/page.tsx`. Chart Ask shares its conversation. `backend/assistant/threads.py:166` serves stored evidence, visits and owner-only threads. General chat uses the Pi SDK, DeepSeek intent selection and optional Jev headline labels. `backend/assistant/research.py:61` exposes typed local checks. Company research and eligible cached portfolio matches use a public Newsy sample. `derivatives.py:278` compares fixed contracts. `journal_review.py:519` reads Journal v3 separately for paper and live. Use Ask Journal for private questions. No order actions. [Scope, configuration and tests](plans/2026-12-20-market-intelligence.md#i4i7-local-delivery-and-recovery).

**Setup decisions and holdings.** Overview shows the latest decision and collapses earlier decisions. The [read-only journal](../backend/platform/decision_journal.py) selects at most 20 records from recent scoped decisions and plans, with linked strategy summaries when recorded. Compare saved share targets against the published book. An approval, proposed change or target never proves a fill. Check individual order steps for other structures. Unconfirmed holdings and missing evidence stay unknown. [Strategy status](../backend/platform/strategy_overview.py) gives unresolved orders and exits priority over approvals. An autonomous mode label alone does not prove permission to execute.

**Strategy chat · 24 December 2026.** [Ask about this strategy](../frontend-next/features/strategies/components/strategy-chat.tsx)
uses signed-in [history, question and confirmation routes](../backend/assistant/strategy_routes.py).
[Local conversations](../backend/assistant/strategy_chat.py) use a separate owner namespace and a server-derived
selection key for setup, mode, version, job, run, decision and exception day. [Masked question interpretation](../backend/assistant/strategy_ai.py)
uses the existing Pi endpoint with a local fallback. [Answers](../backend/assistant/strategy_answers.py) can combine three evidence reads.
General AI context is labelled. No strategy source, journal rows, position records or raw notes are submitted to the chat model.
[Confirmed monitors](../backend/assistant/strategy_monitor.py) run inside the existing watches loop and skip external delivery.
Confirmation checks the scheduled version again. A monitor cannot change a strategy or its orders.
See the [walkthrough](operations/2026-12-22-ai-workspace.md#study-one-strategy) for scope and data limitations.

**Decision and adjustment review · 24 December.** [Selected decisions](../backend/assistant/strategy_context.py)
can show NIFTY 50 moves after recorded holds and refusals using three exact minute closes in one verified session.
A missed run and a missed profit are different claims. [Since entry](../backend/assistant/since_entry.py) compares
signed holdings across recorded fill groups and estimates decay and IV effects for short, covered sample intervals.
[New option samples](../backend/assistant/observations.py) include vega where available. The estimates exclude stale
or pre-fill quotes and have no authority over execution, positions or accounting.

**Options and Journal questions.** For a single open options run, expand the exposure section for recorded premium, Greeks and recent P&L changes. [Estimated underlying impact](../backend/api/services/option_run_change.py) requires usable observations and stable legs. The [exposure view](../frontend-next/features/strategies/components/option-run-insight.tsx) estimates elapsed decay at constant latest theta. The remainder cannot isolate realised IV effects. Refresh on demand. In Ask Journal, try “Compare straddle and strangle this month” or “How did this setup do in the last 30 days?” with the Strategy field filled. The [local analyst](../backend/assistant/strategy_analyst.py) separates Practice and Live and uses settled trades, recorded costs and closed-trade drawdown. Analysis covers up to 93 days and 2,000 matching trades. The underlying journal still reads historical fills to reconstruct positions. Missing costs or fewer than ten settled trades per side prevent a ranking.

**Decision reports and execution.** The hosted [SDK](../sdk/python/kite_algo_worker/hosted.py) accepts an optional display-only report after deciding. The [owner query](../backend/platform/strategy_reports.py) selects one setup, mode and job and returns up to eight recent titles plus independent recorded CNC steps when present. A request alone cannot establish a fill. [Overview](../frontend-next/features/strategies/components/strategy-reports.tsx) labels strategy commentary separately. Older deployed code continues to use its original behavior. The new NIFTY 500 example needs a separately reviewed version change on a hosted setup. See the [author guide](code-strategies.md).

**Practice publication.** A [bound fill](../backend/paper_runtime/repository.py) marks its paper book pending in the same transaction. [Plan completion](../backend/strategies/execution.py) publishes the batch and the [dispatcher](../backend/strategies/execution_dispatcher.py) retries from recorded facts after delayed fills or interruption. Pending position reads return 503. The owner views distinguish updating from a confirmed flat position. [Option overview](../backend/platform/strategy_overview.py) exposes a persisted metric observation and incident for one held structure only. The timestamp is historical evidence, never a guarantee of current coverage.

**Journal review.** A [daily review](../backend/assistant/journal_review.py) counts saved intentions, recorded fills and exceptions scoped to owner and environment. Missing evidence can include requests waiting for approval. Fees are based on settled trades.

**On-demand movement history · DEPLOYED (23 Dec 2026).** [Chat](../backend/assistant/service.py), manual previews and [interactive refresh](../backend/assistant/workflow_routes.py) can supplement missing minutes with [read-only Kite history](../backend/assistant/minute_history.py). The database session closes before network I/O. Verified membership and session boundaries still come from [intraday analysis](../backend/assistant/intraday.py). The shared history limiter, three workers, a 25-second waiting budget and a 90-second in-memory cache bound the work. No history ingestion or scheduled recording is enabled by a question. The saved chat can contain the resulting analysis. Background checks and scheduled previews remain storage-only.

**Public briefing · deployed 24 December 2026.** [Today](../frontend-next/features/assistant/components/today.tsx)
and the [strategy assistant](../frontend-next/features/strategies/components/strategy-assistant.tsx) share an
[on-demand panel](../frontend-next/features/assistant/components/market-context.tsx). The signed-in, assistant-enabled
[GET /api/assistant/market-context](../backend/assistant/router.py) accepts no strategy inputs.
[Public context](../backend/assistant/market_context.py) reads two cached Zerodha feeds concurrently. It keeps IST dates,
publication labels and source failures separate. The browser checks title mentions against the selected decision's steps.
[Manual and scheduled NIFTY briefs](../backend/assistant/briefs.py) add bounded public evidence alongside the primary
economic calendar and Newsy. The four public context feeds do not set trading hours or trigger exact-time watches.
[Walkthrough](operations/2026-12-22-ai-workspace.md).

**Assistant research · 24 December 2026.** On a close-report attempt
before 22:00 IST, a missing NIFTY close keeps the report pending just like a missing constituent close. A report can
still have gaps after that cutoff. Prices use the completed session. The latest earnings observation can arrive after
that close. The [report](../frontend-next/features/assistant/components/report.tsx) separates whole-window point
contributions, including departed constituents where available, from rankings of current or screened rows.

The [local parser](../backend/assistant/analysis_parser.py) and [turn handler](../backend/assistant/service.py) support
movement and daily technical questions. [Follow-ups](../backend/assistant/analysis.py) filter stored values in the same
scope and thread. A period edit can run a fresh base calculation. A [saved screener](../frontend-next/features/assistant/components/analysis-library.tsx)
can retain up to four validated conditions. Ranking answers remain snapshots. Movement can include explicit daily
[EMA and RSI columns](../backend/assistant/technicals.py) matched by symbol with a separate cutoff. Intraday volatility
compares complete adjacent windows using the root sum of squared minute log returns. The [interactive history reader](../backend/assistant/minute_history.py)
requests the entire preceding path for the first window when there is room for both in the same session.
Scheduled checks rely on stored candles. Unknown values do not qualify.
Comparison uses compatible definitions and data timestamps, with no directional delta for tied or unknown times.
[Ask Journal](../frontend-next/features/assistant/components/journal-ask.tsx) checks the server's
[period scope](../backend/assistant/journal_review.py) before comparing consecutive completed calendar periods.
It keeps the mode and strategy fixed. Calendar days can cover different numbers of market sessions.

Exact [session questions](../backend/assistant/session_questions.py) read the imported NSE cash calendar locally.
The next-opening lookup checks at most 14 days, starting today, and stops at the first unverified date. The
[Market session list](../frontend-next/features/market/components/session-list.tsx) reads a week at a time and offers
a single-date read when that fails. Schedule previews request only the four dates shown. None of these displays can
establish live exchange status. The [separate holiday importer](../backend/broker_api/market/nse_calendar_source.py)
can supplement 2027 only during its bounded scheduled fallback window, with the required weekday match and conflict checks.

**Assistant workspace · DEPLOYED (23 Dec 2026).** [Release checks and data limits](operations/2026-12-23-personal-rollout.md). [Guide, examples and constraints](operations/2026-12-22-ai-workspace.md). [Turn handling](../backend/assistant/service.py) validates bounded market analyses locally and guards Pi responses. [Intraday movement](../backend/assistant/intraday.py) uses common minute endpoints from a verified session. [Daily technicals](../backend/assistant/technicals.py) uses dated observations. Only a confirmed interval definition with recording enabled requests [shared minute capture](../backend/broker_api/market/candle_aggregator.py). [Screeners](../frontend-next/features/assistant/components/analysis-library.tsx) uses the existing research scheduler and versioned previews. [Strategy context](../backend/assistant/strategy_context.py) and [since entry](../backend/assistant/since_entry.py) use local evidence. Preferences and [optional delivery](../backend/assistant/delivery.py) depend on migration `20261222_assistant_workspace`. Delivery requires a separate flag and confirmation. Raw journal and strategy evidence stays local. Approval, risk and exit authority remain unchanged.

**Native Pi tools · deployed 25 December 2026.** [Catalogue and limits](research/2026-12-25-assistant-native-tools.md). The installed [Pi adapter](../frontend-next/lib/server/assistant/conversation.ts) offers ten public checks. [FastAPI](../backend/assistant/orchestrator.py#L308) verifies each proposal and permits three distinct reads in up to two rounds. [Historical comparisons](../backend/assistant/price_history.py) reuse the market candle and return services behind MCP. If Kite fails, chat can read saved completed daily bars and labels the data cutoff. Hourly and minute requests require their own resolution. Chat can match a 24-hour headline sample to [filtered screen rows](../backend/assistant/service.py#L261). The private panels, schedule confirmations and trading permissions remain separate. No CLI, MCP server or shell is required by app chat.

**Conversational assistant · 25 December 2026.** The [chat page](../frontend-next/features/assistant/components/assistant-home.tsx) opens with a conversation. Chat and Settings → AI models share a browser preference from the [Pi OpenCode Go catalog](../frontend-next/lib/server/assistant/models.ts). DeepSeek 4.1 Flash is the default. Catalog membership does not guarantee provider access. Jev 1.14 separately classifies public headlines. The [strategy dialog](../backend/assistant/strategy_chat.py) uses the same model selection for its redacted question planner and keeps account evidence local.

The [orchestrator](../backend/assistant/orchestrator.py) can answer a public question with up to six prior public exchanges from the same thread and compatible scope. It may ask up to three [specialists](../backend/assistant/agents.py) for checks. Market, News, Options, Screener and Research each have an allowlist of public reads. Options uses archived NIFTY straddle data. Research covers one company or a NIFTY close summary. Multiple specialist readings can run concurrently before the final answer. When interpretation fails, verified data can still appear with a warning. Exact source checks remain available separately.

[Local routing](../backend/assistant/local_tools.py) opens one [private answer](../frontend-next/features/assistant/components/local-answer.tsx) in chat. Strategy reads a permitted setup in the chosen mode. Journal reviews recorded trades for a supported IST window. Portfolio checks current live exposure and related headlines. Automation lists assistant follows and schedules or opens a preview for confirmation. The browser calls the existing authenticated endpoints. Reloading does not replay a private request. Private results stay out of general chat history and public model context. Strategy retains its own chat history and can send a redacted question to its planner. Free text for public questions goes to the chosen provider. Avoid typing secrets into chat.

[Newsy](../backend/assistant/newsy.py) samples up to 30 recent Markets & Economy articles for index and holdings checks and falls back to the general sample if the category returns no articles. Matching happens locally. The sample can miss relevant news.

**Assistant follow-ups and navigation · 25 December 2026.** [Review](research/2026-12-24-assistant-integration.md). The [Pi adapter](../frontend-next/lib/server/assistant/pi.ts) uses the selected chat model for interpretation and optional public [fact selection](../backend/assistant/explanation.py). Only validated IDs can select evidence from eligible market cards. [Strategy follow-ups](../backend/assistant/strategy_answers.py) shorten scoped answers locally. [Screeners](../frontend-next/features/alerts/components/screener-library.tsx) groups saved analyses, drafts, rankings and classic scans. [Alerts](../frontend-next/features/assistant/components/assistant-watches.tsx) hosts reports, rules, follows and delivery. Assistant links to management controls. Storage, execution authority and confirmation requirements are unchanged.

**Investigations and research notes · 25 December 2026.** [How to use them](operations/2026-12-22-ai-workspace.md#investigate-a-move-and-keep-a-research-note). [Runtime skills](../frontend-next/lib/server/assistant/skills.ts) feed the Pi adapter directly. The standalone Pi extension remains independent. [NIFTY investigations](../backend/assistant/investigation.py) combine up to three server-defined checks. The chat model may select additional checks and supply one labelled interpretation with validated evidence references. The facts remain usable when that step fails. This expands the earlier public selection-only path for explicit investigations. The [note view](../frontend-next/features/assistant/components/research-note.tsx) charts the stored response in React and exports Markdown locally. Unsaved draft text stays in the browser. Jev provides tentative public headline labels.

**AI quota loss · 25 December 2026.** The [Pi adapter](../frontend-next/lib/server/assistant/pi.ts) tracks provider failures independently for each chat model and Jev. A new request can test recovery after 30 seconds to five minutes, with one probe per model per process. The [local checks](../backend/assistant/pi.py) recognise exact quick-check requests without broadening time windows. [Chat](../frontend-next/features/assistant/components/assistant-provider.tsx) refreshes availability while keeping history and the composer usable. [Operational details](operations/2026-12-22-ai-workspace.md#when-ai-quota-runs-out).

**Research notebook · 25 December 2026.** [Research](../frontend-next/features/assistant/components/notebook.tsx) saves notes through [signed-in routes](../backend/assistant/notebook_routes.py). The [migration](../backend/alembic/versions/20261224_assistant_notebook.py) adds owner-scoped notes and change history. [Storage](../backend/assistant/notebook.py) copies answers from the signed-in user's chat and resolves outcomes against Journal v3 for the specified mode. [Reviews](../backend/assistant/notebook_reviews.py) link original versions and count user assessments separately for Practice and live. [Templates](../backend/assistant/notebook_format.py) use bounded market checks or one local review period. The [scheduler](../backend/assistant/workflows.py) requires a separately confirmed preview and records notes without alert delivery. Only the public template instruction can go to Pi. Notebook evidence stays local. See [the walkthrough](operations/2026-12-22-ai-workspace.md#reuse-a-format).

**Research checks and strategy views · 25 December 2026.** [Changes only](../backend/assistant/notebook_changes.py) compares the last completed close with the saved report for the preceding verified session. [Range checks](../backend/assistant/notebook_predictions.py) lock a user threshold before that day's close and use two final daily NIFTY 50 prices. Reviews flag changed sources and results on read. The [strategy views](../frontend-next/features/ideas/lib/pnl.ts) use [one setup ID per single-setup book](../backend/api/services/strategy_ideas.py) to match cached marks by mode and setup. Multi-setup totals stay server-owned. The overview wins timestamp ties. A missing amount stays unavailable during reconciliation.

**Assistant page and Journal mode.** The [AI page](../frontend-next/features/assistant/components/assistant-home.tsx) runs outside the Journal layout. Only Tools needs the starting mode for Ask Journal. It reads the explicit link mode, then the saved session mode, then defaults to live if neither is available. The selection only scopes the journal query. Verify a signed-in browser renders Today and both Tools modes, since a successful HTTP response alone cannot detect a client render failure.

**Index weights.** [Monthly ingestion](../backend/broker_api/instruments/index_monthly.py) reads the previous completed month’s [NSE Indices archive](https://www.niftyindices.com/reports/monthly-reports). The [scheduler](../backend/app/schedulers.py) refreshes the roster first. Each index uses its own reported index market cap divided by the same day’s closing price. The [publisher](../backend/broker_api/instruments/index_ingestion.py) requires a full match, checks the printed weights and prevents an older report from replacing a newer manual confirmation. Only a complete price basket supplies derived weights. A new stock may have to wait for a matching monthly report or a full manual review. Share, float and cap changes between reports can affect estimates. History starts at observation time. The API image includes `pdftotext` from `poppler-utils`.

**Approved memory.** [Memory learning](../backend/assistant/memory_learning.py) ranks approved items by research topic, rechecks ownership and consent after remote calls, drafts weekly suggestions and retries cleanup. PostgreSQL keeps the text. The additional `KITE_ASSISTANT_MEMORY_REVIEWED` gate must be enabled before optional Hindsight sync. Trader and Journal use separate owner-hashed banks. New lessons share topic labels and opaque IDs. The existing results preference shares the selected symbol when enabled. To enable Hindsight alongside the assistant, layer `compose.hindsight.yml` last with the trusted service root, provider review flag and `KITE_ASSISTANT_MEMORY_TOKEN_FILE`. Only the API receives the read-only file. Local-only lessons are never uploaded retroactively. For new suggestions from multiple synced lessons, Hindsight may pick a related topic from the source labels. Only a locally worded question can be added to a pending suggestion. Remote unavailability leaves the local review in place.

**NIFTY research · DEPLOYED (I1–I3, 20 Dec 2026).** [Usage, defaults and limits](plans/2026-12-20-market-intelligence.md#local-implementation-and-verification). `backend/assistant/market_history.py:38–131,219–291` observes membership, derives dated weights and reads consolidated earnings. `candles.py:22–72,135–189,226–286` checks local history and supports operator-only gap filling. `nifty_report.py:57–199,217–279` computes the checklist and attribution. `briefs.py:19–116,139–244` separates close evidence, intraday estimates and sampled news. `observations.py:21–110,159–211` samples only available chains and pinned ticks. The journal context view is a time link to market evidence. It does not attribute any position.

**Scheduled research.** `backend/assistant/recipes.py:20–181,234–312` bounds reports, rankings and divergence alerts. `workflow_routes.py:33–101` uses the existing signed-in watch owner and same-origin check. `workflows.py:28–147,233–418` stores previews, claims due work and fences each result by version and lease. `backend/app/bootstrap.py:1026–1049` runs observation and schedule loops only with both assistant and watches enabled. The chart panel and Alerts share `frontend-next/features/assistant/components/{report,workflows}.tsx`. Current limitations include dated coverage, corporate actions, feed access and market-session verification.

**Menu:** Market, Strategies, Portfolio, Screeners, Alerts, optional AI, Options, Journal, Safety, Settings. Phones show the first four in a
bottom bar and the rest under More (`lib/navigation.ts`, `components/left-rail.tsx`). Orange means real money and
nothing else. The header links account permission, kill-switch progress and entry checks to Safety (`components/top-bar.tsx`). The [bottom bar](../frontend-next/features/deck/lib/deck-model.ts) separates broker day P&L from strategy results. Only complete daily position marks from a current portfolio can stand in for a missing account figure. Product rules are in `documents/PRODUCT.md`.

| Route | What it shows |
| --- | --- |
| `/dashboard` | [Strategy briefing](../frontend-next/features/market/components/market-briefing.tsx) above charts and movers. Real money and Practice have separate daily figures and mark times. On phones open Sigma, Options, Global or Events below Movers. |
| `/strategies` | [Strategy list](../frontend-next/features/ideas/components/ideas-list-page.tsx) separates Real money and Practice. Each shows today's change and total gross P&L including open trades. The list, strategy and setup use [one selection rule](../frontend-next/features/ideas/lib/pnl.ts) for an identified single setup. They use the newer complete same-mode snapshot and preserve unavailable overview values during reconciliation. Multi-setup totals stay server-owned. Visible market-hour polling aligns to the clock and current open marks show IST seconds. Independent responses can arrive at different times. Filter with `?mode=paper` or `?mode=live`. Real-money issues from the overview stay visible in Practice. One New strategy menu, approvals when pending, archived strategies folded unless open. |
| `/strategies/ideas/[ideaId]` | [Strategy detail](../frontend-next/features/ideas/components/idea-page.tsx) shows the same amounts by mode, with the opening balance of cumulative P&L when nonzero. Closed-trade results after charges are under each mode's comparison. See [Ideas API](plans/api/strategy-ideas.md). |
| `/strategies/new` | Ready-made Nifty trend or own code; paper by default |
| `/strategies/[id]` | The header shows journal P&L today and total before charges. The [setup query](../frontend-next/features/ideas/hooks/use-ideas.ts) follows its parent strategy and polls the same detail feed. The [header](../frontend-next/features/strategies/components/strategy-detail-header.tsx) uses that setup’s amounts and timestamp together when the ID and mode match and the mark is at least as recent as the overview. Unavailable overview amounts stay unavailable during reconciliation. Individual Practice holdings can use dated closes without recalculating the strategy result. The [four tabs](../frontend-next/features/strategies/components/strategy-tabs.tsx) are Overview, Timeline, Performance and Manage. Manage groups Checklist, Schedule, Money and Controls and code. Older section links retain their destinations. In mixed books the page labels positions and Exit now separately from the selector for the options list, history, performance and Flatten. A live position row also triggers the real-order warning. |
| `/strategies/[id]/jobs/[jobId]` | One run: log, stop, clear a held run |
| `/strategies/approvals` | The request reference expands to the full ID. Approval names the money mode. When available, margin shows the time of the check and the observed shortfall. |
| `/portfolio` | Holdings, positions and today's orders from Kite, with the strategy that owns each part. Position P&L is labelled separately from the broker day figure. Saved snapshots show the date and IST time when known. |
| `/alerts`, `/alerts/*` | Watching and Triggered tabs, one alert form, each rule's own page and history, screeners, share lists, delivery and health. A selected screener run shows its creation time when known. Live price refers to the quote. |
| `/options` | Chain, payoff, exits and governed setup launch from the builder (§6). A completed price tap reveals B and S. Selecting a side edits the draft. |
| `/journal/*` | Daily, week, month, trades and analytics. Day groups separate closed results from open marks and label the charge basis. Unreconciled trades say Position unverified and stay outside these subtotals. Strategy comparison places the net result beside the name. |
| `/safety` | Failed checks show whether they block entries. Entry readiness and active close or kill-switch operations are reported separately. The account-wide preview shows eligible positions, orders and exclusions. Unknown order results have a separate panel. |
| `/settings` | Real-money lanes and account loss limit, Kite login, options data, index lists, worker tokens, accounts |

- **Read-only owner documents** (`backend/platform/owner_views.py`, routes in `backend/api/routers/platform.py`):
  - `GET /api/platform/portfolio`: funds, holdings, positions and orders through the app's own Kite session. One read is
    shared for 10 s; if Kite fails, the last answer is returned with `stale: true`. The older `/api/positions`,
    `/api/holdings_kite` and `/api/orders` need a separate browser Kite session, which the web app does not have.
  - `GET /api/platform/strategies`: one row per strategy plus recent runs.
  - `GET /api/platform/strategies/{id}/trades`: the fills behind one strategy's book.
  - `GET /api/platform/strategies/{id}/practice-holdings` reads the owner's simulated positions by account and instrument token. The Practice overview uses matching live stream quotes within the page's subscription limit, then dated cash-market closes from the last 30 days. Each fallback requires a verified session and a daily bar updated at least 15 minutes after the close. Missing prices stay unknown. The NIFTY 500 example (source `660f7038497d`) also shows “Why this portfolio?” for a matching saved target, including breadth, the trend window, momentum allocation and ranks. Other versions need review before inheriting those rules. The options overview is separate.
  - A strategy's result is reported only when its fills add up to its book. Otherwise it is `null` ("Not known").
- Migration `20261209_000063` corrects live fill times when the raw timestamp matches the old UTC-labelled
  clock and the as-of catalog identity stays the same. It stashes the original timestamp in that row's payload
  for downgrade. Owner trades, daily loss and the Journal consume the stored instant. Daily loss derives the IST
  session date from that instant, including evening MCX trades. Settlement checks accounted quantities. The
  performance endpoints and exports have no separate live-fill timezone adjustment
  (`backend/strategies/{attribution,daily_loss,settlement}.py`, `backend/platform/owner_views.py`).
- `/trading` and `/custom-display` redirect to `/strategies`. `/paper` redirects to `/strategies?mode=paper`.
- **No manual order entry.**

## 10. Configuration

- **`.env.example`**: DB, Redis, Kite credentials plus TOTP, JWT and admin credentials, alerts, Telegram, ntfy,
  MCP and the market-runtime URL.
  - Stale entries: `MEILI_*`, `VITE_*`, and `MARKET_RUNTIME_ENABLED=false`, which would crash the app if compose
    didn't override it.
- **Most trading behaviour is env-only and not in `.env.example`; option-chain runtime settings are DB-backed:**

| Setting | Default |
| --- | --- |
| `HOSTED_LIVE_ENABLED` | off |
| `HOSTED_STRATEGY_ACCOUNT_SCOPES` | deny |
| `HOSTED_LIVE_LANES` | deny |
| `HOSTED_EXECUTION_DISPATCH_ENABLED` | on |
| `ADMISSION_MARGIN_MAX_AGE_SECONDS` | 60 |
| `ADMISSION_RISK_*` ceilings | none |
| `LIVE_OPTION_LIMIT_MAX_DRIFT_PCT` | 0.005 |
| `LIVE_STAGED_BUY_MAX_PRICE_DRIFT_PCT` | 0.005 |
| `LIVE_GATED_LIMIT_TIMEOUT_SECONDS` | 10 |
| `PAPER_PARTIAL_FILL_RATIO` | 1.0 |
| `SCHEDULE_MISFIRE_GRACE_SECONDS` | 3600 |
| `FUTURES_EXPIRY_WARNING_DAYS` | 5 |
| `WORKER_PROTECTION_INTERVAL_SECONDS` | 5 |
| `PROTECTION_TICK_DEBOUNCE_MS` | 250 |
| `PROTECTION_CLAIM_INFLIGHT_SECONDS` | 2.0 |
| `PROTECTION_MAX_CONCURRENCY` | 8 |
| `PROTECTION_METRICS_PERSIST_SECONDS` | 5 |
| `ACCOUNT_INGEST_*` | — |
| `KITE_WRITE_OPS_PER_SEC` | 9 (ceiling 9) |
| `HOSTED_SUPERVISOR_*` | — |
| `ALERTS_EMBEDDED` | true |

- **Hard-coded:** quote max age 5 s; approval and reservation validity 900 s.
- **Settings stored in the DB or UI:** option-chain always-on/cadence/tick/idle settings, marketwatch subscriptions,
  worker tokens, notification channels, paper account balance and risk, admission policy, authorization mode and grants.
- **Agents never edit `.env*`.**

---

## 11. Capability matrix by strategy type

| Type | Plan kind / lane | Paper | Live | Decision cadence today | Protection |
| --- | --- | --- | --- | --- | --- |
| Portfolio / investing (equal weight, momentum) | `target_weights` / cnc | EXISTS | EXISTS (fake broker only), staged financing | Once-a-day schedule fits | Basket % rules |
| Equity signal, delivery | `single_instrument` CNC / cnc | EXISTS | EXISTS (fake broker only), one leg | **Needs intraday.** Only a run-now loop, not proven | Position % rules |
| Intraday equity | `single_instrument` MIS / mis | EXISTS | EXISTS (fake broker only), one leg | Needs intraday (same gap) | % rules plus MIS square-off |
| Futures (NFO, MCX) | `target_futures` / futures | EXISTS | EXISTS (fake broker only), one leg, `near`/`next`/`far` contract selector, roll state machine | `market_session` schedules cover the 09:00-23:30 MCX window (23:55 outside US DST); holidays honoured once imported, else `not_verified_holiday` | % rules; freeze refused only if declared |
| Options | `option_structure` / options | EXISTS, including ready-made entries | EXISTS, real-money proven 15-16 Dec (hedged options); hedge gate, LIMIT, roll, repair | Needs intraday (same gap) | Fresh index, premium, MTM and configured Greek rules; staged exit |
| Order bundle | `intent_bundle` | EXISTS | MISSING | — | — |

## 12. Known gaps, ranked by production risk

**Optional assistant · PARTIAL.** The workspace passed the 23 December pre-open API and browser checks. Dated NIFTY rosters begin on 21 December. Incomplete windows withhold point attribution. Hindsight is enabled for approved labels. Synthetic bank retention, recall, reflection and removal passed. Real stock-news coverage, live session sampling and resource overhead remain unqualified. Weekly suggestions require explicit approval. External delivery is deployed but disabled. Follows remain in-app only. The assistant is opt-in and outside execution.

**Option ownership · PARTIAL (18 Dec 2026).** Governed live increases now refuse shared
contracts in either direction. Existing ambiguous ownership requires reconciliation. Protection
and legacy worker exit baskets bind a separate preflight to each leg in the writer. The check
requires a current claim, accounted fills, matching broker quantity and current ownership
(`backend/broker_api/orders/exit_preflight.py`, `backend/options/protection/staged_exit.py`).
A manual trade can still race the last broker read. Unbound raw worker orders
and trades outside the platform can lack a strategy book. Keep these separate from hosted option
contracts. See `backend/options/protection/shared_exit.py`, `backend/api/routers/worker_execution.py`
and `backend/api/services/protection_runtime.py`.

1. **Real-money coverage is options only.** Options have real-money evidence (15-16 Dec: owner exit, index stop,
   kill switch, time exit, premium stop after restart, premium target, trailing, max loss cap, network drop, token
   expiry, rollback drill). Stocks CNC/MIS and futures are still fake-broker only.
2. **Freeze limits.** The catalog has no freeze quantities. Existing F&O exits and the reduction executor use
   Kite autoslice. The executor stops on a broker slice-count or size refusal.
3. **Option-run Greeks require complete evidence.** The run API reports net delta, gamma, theta and vega
   for owned open legs. Missing or stale leg data makes the aggregate unavailable (§6).
4. **A plain stop leaves positions open.** Owner Flatten closes attributed live books. Account close and the kill
   switch operate on the current system account's supported NSE, BSE, NFO and BFO positions. Holdings, flat CNC
   sell orders and GTTs stay in Kite. Unsupported exchanges are reported. Ambiguous placements need durable
   settlement evidence, and old work may reconcile without starting a new round.
5. **Intraday cadence.** Schedules fire once a day. The run-now loop is unproven. `continuous` is only a label. One
   child per runner. The 1 h CPU limit. Logs only after exit. Execution dies with the attempt.
6. **Market-hours gating is partial.** A live plan that opens or grows exposure is refused while its exchange is
   shut (§5.3), and daily/weekly occurrences on a weekend or NSE holiday are recorded skipped (§4.4). The reduction
   executor gates sends by exchange session. Schedule `at_time` and existing exit surfaces have separate paths.
7. **Relative legs are not part of the frozen plan**, because no `chain_resolver` is injected.
8. **Phase 0 fixed** (2026-09-26): Greeks T in IST; the one weight-sizing rule; the resolver lot size;
   owner-policy rules blocking adjusts; scheduled children reading their occurrence; read-only broker routes; and
   the live resize test flake (chain freshness in the test).
9. **Pre-existing test debt:**
   - `tests/options` is fully green (225 passed) after the Phase 0 test repair (`e4375d9`).
   - `tests/strategies/test_execution_dispatcher.py` fails from event-loop pollution when run with the whole
     directory; the file passes on its own.
10. **Security hygiene:**
    - The raw marketwatch socket is disabled. Internal service authorization needs rollout verification.
    - Postgres and Redis use default credentials on host ports.
    - The MCP HTTP token must be provisioned independently of the worker token.
    - The manual order write routes are off by decision; read-only routes are restored.
11. **UX:**
    - Most trading behaviour lives in env; option-chain runtime behaviour is owner-configurable.
    - Risk policy is API-only.
    - No inbound Telegram commands.
    - The writer enforces shared rolling-minute and IST daily limits. There is no cap per plan.
14. **Host `DOCKER-USER` rules do not block app traffic.** Tailscale's forward chain bypasses `DOCKER-USER`
    iptables rules. Use the app container's network namespace for network-drop tests.

## 13. Corrections to earlier claims (2026-09-26 session)

- **"No relative legs."** Wrong as stated. ATM ± N, ITM/OTM and delta targeting exist as a resolve helper and in
  the SDK. They are only missing *inside* the frozen proposal.
- Weekly and monthly expiry selectors and the governed option roll are available to strategy code.
  The platform handles configured expiry exits. Strategies choose when to roll to another expiry.
- **"Orders capped at 10."** The original reference described a per-second rate. The A1 writer enforces 9/s
  with shared rolling-minute and IST daily budgets (see §3).

## Local essentials changes · 19 December 2026

See the [checks and remaining limits](operations/2026-12-19-essentials-verification.md) before rollout.

- **Settlement and release.** `backend/strategies/reconciliation_service.py` checks the attributed publication
  against current fills and active protection before reporting settlement. `scripts/release.sh` checks for
  outstanding work around the build and runner stop. `supervisor_entrypoint.py` and `compose.supervisor.yml`
  include a gateway health probe. Live restart still needs an isolation proof in the target stack.
- **Hosted Python.** `sdk/python/kite_algo_worker/hosted.py` shares parameter, book, session and request checks
  across the ETF and spread examples. `screening.py` reads an owner-scoped published universe and verified NSE
  sessions via `universes:read` and `market:read`. A verified empty result is distinct from unavailable evidence.
  `backend/screeners/runner.py` and `backend/workflows/universes.py` provide rank and closed-candle evidence.
- **Paper options.** `sdk/python/kite_algo_worker/options/analysis.py` evaluates preview liquidity and sampled
  spot and IV moves. `examples/hosted_platform/options_scale_out.py` uses one structure per worker. Only the worker
  initiates staged profit taking and rolls. Server loss, trailing and time rules remain independent.
- **Execution and Money views.** `backend/api/services/execution_diagnostics.py` supplies available quote,
  timing, per-leg quantity, slippage and charge evidence. `backend/platform/strategy_overview.py` supplies
  attributed units and pending holds. The existing strategy page displays matching-book exposure and labels
  fresh margin at reservation time (`frontend-next/features/strategies/components/hosted-authorization-panel.tsx`).

### Local follow-up · practice, investing and analytics

See [verification and open gates](operations/2026-12-19-practice-investing-analytics.md)
and the [Python walkthroughs](../sdk/python/README.md). These changes require rollout.

- **Release checks.** `scripts/release_authority.sql` checks the writer lock and fingerprints grants
  before and after handover. The supervisor's `--check-isolation` probe runs the gateway check as the
  worker UID inside the sandbox. Namespace denial still blocks live restart.
- **Queued reductions.** `backend/broker_api/orders/{admission,service,exit_preflight}.py` check
  competing claims, the pending request and broker evidence. The reduction executor and staged option
  exits also guard against changed turnover on the same contract. Published peer quantities reserve
  inventory for other setups. Late external changes can still require reconciliation.
- **Practice.** `kite_algo_worker.practice` verifies the recording against the original first.
  `--compare` reuses the recorded observations. `--fault` can interrupt a worker or simulate a
  network failure or rejection. Unsupported branches stop with incomplete coverage. Import trusted
  strategy files only. The CLI does not sandbox user Python.
- **Investing.** `fundamentals/ingestion.py` deduplicates metric keys. `FundamentalsLoader.for_scan`
  in `backend/workflows/fundamentals_context.py` checks the latest fetch or confirmation within 48 hours
  of the scan, including the source scope. This is current snapshot data. It cannot reconstruct history.
  `examples/hosted_platform/autonomy/monthly_rotation.py` requires a pinned scan, complete pool,
  two qualifiers, verified CNC inventory and quotes with receipt and exchange times within five seconds.
  It uses the existing allocation in paper mode only.
- **Journal.** `backend/journaling/strategy_analytics.py` reports net closed-trade P&L divided by
  maximum drawdown in rupees. Zero drawdown leaves the ratio unavailable. The performance and comparison
  views show excluded closures. `frontend-next/features/strategies/components/timeline-feed.tsx`
  offers a warnings filter and starts on the full timeline.

### Reliability checks · 19 December 2026

- `backend/strategies/reconciliation_service.py` checks live protection owners for the bound setup.
  The operator can see option run status, action and publication evidence when a worker says settled
  but the setup still has protection. This check never releases ownership.
- `scripts/release.sh` reads the runner image's revision label and saves the matching Compose inputs
  in `runner-compose.tar` if available. Check for an older health command when rolling back the runner.
  See [the isolated rehearsal and limits](operations/2026-12-19-reliability-followup.md).

## 14. Working conventions

- Testing policy, PostgreSQL rules and never deleting evidence: see `AGENTS.md`. For the repo map and ownership
  lanes, see `CONTRIBUTING.md`.
- Runbooks per live lane: `documents/runbooks/README.md` and `hosted-live-{cnc,mis,futures,options}.md`.
- Plan and progress: `documents/hosted-strategies-production-live-readiness-plan-2026-09-25.md`.
- Competitive plan: `documents/openalgo-competitive-production-plan-2026-09-26.md`.
- Orchestration (Claude plans, Codex implements): `.claude/skills/codex-orchestrate/SKILL.md`.

## Delivery strategies: behaviour fixed on 2026-12-08

- Live funds checks use Kite's `live_balance`, not the opening `cash`. Collateral is not counted.
- A settled live order is no longer reported to the strategy as pending.
- `GET /worker/runs/{id}/positions` rebuilds the strategy's own book when it is stale, and always for paper.
- A held live position that matches the published book does not block the strategy's next run.
- Live Flatten withdraws leftover approvals once the evaluator is proven stopped.
- Live owner Flatten can sell CNC holdings for an attributed strategy. Each send is capped by the freshly
  published strategy book and by Kite's CNC net plus the available holding of the same share. Kite may label an NSE
  purchase as a BSE holding, so the other exchange's row for the symbol is accepted when there is no exact row.
  Availability includes T+1 shares, deducts pledged collateral, and applies the larger of `used_quantity` and
  the negative CNC net as a debit. If Kite already reduced the holding quantity for a sale, this can undercount.
  A verified positive CNC day net can cover the full sell if holdings are unreadable. Other unreadable or
  malformed holdings evidence blocks with `HOLDINGS_UNAVAILABLE`. The writer repeats sizing at the queue head.
  Working orders retain the existing clearance checks. Recovery accounts and republishes
  holding-sale fills, and a negative CNC net never triggers a buy. Account close and the kill switch size from
  positions only (`backend/execution/reduction/{executor,positions}.py`).
- The writer checks hosted CNC sells once at handoff with the same broker availability reader as Flatten.
  All hosted reductions also re-read the attributed quantity at handoff. The order must reduce exposure
  within the frozen target. An insufficient position records a proven unsent claim
  (`backend/strategies/live_adapter.py`, `backend/broker_api/orders/service.py`).
- The CNC claim transaction checks the same strategy and share across NSE and BSE, including Flatten.
  An earlier order blocks while it can still fill, has an unknown outcome, or has fills newer than the
  strategy book's rebuild. An earlier-day placement with an unknown outcome is listed in Safety and still
  requires broker evidence for resolution (`backend/broker_api/orders/admission.py`).
- The writer prices a hosted CNC buy using the fresh quote or, for a staged buy, the same bounded
  limit price used for authorization. The resulting book plus pending buys must fit the effective allocation,
  and the order must fit available cash. MARKET orders retain market protection
  (`backend/strategies/live_adapter.py`).
- A running hosted strategy's live single-instrument MIS reduction queues without owner approval and releases
  on dispatch (`backend/strategies/execution_requests.py`, `backend/strategies/live_sequence.py`). The writer
  checks the newly published strategy book under the existing coordinate claim. Configured protection
  square-off and stale-worker exits share that claim and book check. Operator stop with Flatten still
  uses the reduction executor and the same coordinate claims. A stale size is refused with
  `LIVE_MIS_EXIT_SIZE_CHANGED`.
- Live single-instrument MIS entries are refused at the configured square-off time. Overnight MIS is refused
  at plan validation. Existing steps with the persisted `mis_squareoff` rule retain their original release
  conditions. Paper MIS executes through the paper executor.
- On writer takeover, kite-app polls Kite's order book immediately and reclaims abandoned order processing
  leases. For hosted single-instrument CNC and MIS and CNC portfolios, a uniquely matched write claim
  restores the broker order ID after a lost reply. A definite zero-fill portfolio rejection settles through
  the same outcome consumer as ordinary orders (`backend/strategies/live_recovery.py`).
- A request already reported as `dispatch_unresolved` is settled without replay. For portfolios,
  durable proof of no send releases the scheduled predecessor once the steps and reservation are
  settled. Unknown broker outcomes continue to block it (`backend/strategies/live_recovery.py`).
- An interrupted single-instrument dispatch can requeue when the durable write claim was never committed
  and the attempt and plan still qualify. If those checks fail, the request ends with a named refusal
  and a `not_sent` outcome. A committed claim with no matching order stays fenced and can be resolved
  through Safety. Time alone never clears that claim.
- Go order updates and REST observations feed the same canonical order projection and trade accounting.
  A later OPEN message cannot reopen a completed order. The owner alert listener shares a dedupe key
  across both feeds and app restarts while Redis is available.
- CNC rebalances can use the strategy's allocation for the resulting portfolio. Admission counts other plans'
  outstanding commitments and uses attribution evidence to count published full or partial fills once. The
  reservation ledger repeats the allocation calculation under the account lock. Reduction-only plans bypass the
  allocation ceiling. Live `target_weights` buys wait for their own confirmed sells and recheck admission
  against available cash in the release transaction
  (`backend/strategies/{admission,financing,reservations,live_adapter}.py`). Exact-quantity `intent_bundle`
  remains a paper execution lane.
- `examples/hosted_platform/nifty_trend.py` is the reference one-instrument delivery strategy. Its final-date
  exit needs no index history. `examples/hosted_platform/nifty500_momentum.py` fits whole shares within
  remaining cash and keeps the equal-weight target.

## Strategy MIS-to-CNC conversion

- The owner can preview at `GET /api/strategies/{id}/owner-actions/conversion` and submit at the same path with
  `POST` and an idempotency key (`backend/api/routers/strategy_owner_actions.py:407-435`). The worker SDK's
  `convert_position` uses `POST /api/algo-workers/worker/runs/{id}/conversion` and requires a current autonomous
  grant for the active hosted attempt (`backend/api/routers/worker_executions.py:201-223`,
  `backend/strategies/conversion.py:251-286`). Both paths accept whole long NSE/BSE equity shares bought today
  as MIS. The service checks the exchange session, square-off cutoff, split cases, strategy allocation and
  additional account cash. The cash preview uses the difference between Kite's CNC and MIS margin quotes.
  Paper uses its own margin and funds ledger (`backend/strategies/conversion.py:175-187,309-458,545-607`).
- The Kite writer persists the attempt and its baseline before the conversion call. An outstanding conversion
  fences platform writes for the affected share. A lost reply is recoverable on the same IST day when the MIS
  source is exclusively attributed, the MIS and CNC quantities moved in opposite directions by exactly the
  requested amount, and the broker trade book cannot explain the change. Ambiguous outcomes alert the owner.
  The owner can record a verified broker outcome via
  `POST /api/strategies/{id}/owner-actions/conversion/{conversion_id}/resolve`. This releases the fence without
  another Kite write (`backend/strategies/conversion.py:472-543,609-633,683-718`,
  `backend/api/routers/strategy_owner_actions.py:439-449`, `backend/broker_api/orders/admission.py:131-145`,
  `backend/app/bootstrap.py:465-472`).
- One append-only adjustment moves the units and their average cost between the strategy's MIS and CNC books.
  The adjustment and projection publish atomically. The daily loss and journal replay the transfer without
  recording a fill, and the original journal episode stays open while any converted position remains.
  The intraday stop and square-off cover only the remaining MIS units. The CNC units use the normal delivery
  sell path, including T+1 holdings (`backend/strategies/conversion.py:645-681`,
  `backend/strategies/attribution.py:389-435`, `backend/strategies/daily_loss.py:105-123,162-186`,
  `backend/journaling/repositories/episodes.py:75-154`, `backend/api/services/protection_runtime.py:1565-1594`,
  `backend/execution/reduction/positions.py:125-152`).

## Market data API: `/api/market` (read-only, 13 Dec 2026)

- Package `backend/market/`. Eight shared GET endpoints: `indices`, `candles`, `movers`, `volatility`, `returns`,
  `options-snapshot`, `global`, `calendar`. Owner cookie auth like other `/api/*` UI routes. The same handlers
  are mounted at `/api/algo-workers/worker/market-data/*` with a worker bearer token (`market:read`) for the
  MCP tools `market_indices`, `market_candles`, `market_movers`, `market_volatility`, `market_returns`,
  `market_options_snapshot`, `market_global`, `market_calendar` (`mcp/go/internal/catalog/catalog.json`,
  `dispatch/table.go`). No orders and no writes to trading tables.
- **Owner only · deployed 24 December 2026.** [Market → Events](../frontend-next/features/market/components/events-panel.tsx)
  keeps the IN/US calendar as default. Selecting a [Zerodha source](../backend/market/sources/zerodha.py) reads
  `GET /api/market/zerodha/{feed}` on demand with a 15-minute cache. `india` reads high and medium India events
  from the HTML calendar, dated in IST without a release time. `bulletin`, `circulars` and `disclosures`
  read RSS publication dates and titles with links to Zerodha or exchange originals. Disclosures cover
  past broker incidents. Each view shows up to 30 entries. These four sources do not drive execution or session hours.
  The 24 December release adds loaded-title search, a high-impact filter for India and a 30-second retry delay
  per failed feed per process. A cached response keeps its original time. The app distinguishes stale sources from empty
  results and a prior-day copy cannot establish today's notices.
- [Market movers](../frontend-next/features/market/components/movers-panel.tsx) show the top three stocks'
  share of positive and negative points separately, subject to coverage checks. The [live overlay](../frontend-next/features/market/hooks/use-live-movers.ts)
  waits for the selected index's own daily baseline when changing index or period.
- Every response is `{data, as_of, source: kite|yfinance|biquote|zerodha|derived, stale, warnings}`. `cache.py` is a Redis
  TTL cache (memory fallback) with one in-flight fetch per key. On upstream failure the last good value is
  served with `stale: true`; with none, HTTP 503 `{"code": "MARKET_SOURCE_UNAVAILABLE", "source": ...}`.
- Sources: Kite through the system client (`WorkerMarketDataService._get_system_kite_client`, history via
  `CandleIngestion.fetch_raw_records`), yfinance (lazy import) for US indices, futures, crude, gold, USDINR,
  US10Y, DXY and non-Kite symbols, biquote for the economic calendar.
- Volatility: `sigma_N = std(last 252 daily log returns, ddof=1) * sqrt(N)` plus a `recent` variant using the last
  N returns; levels `price * exp(+-k*sigma)`. It replaces the old std-of-rolling-vol method. `mode=iv` uses the
  nearest-expiry ATM IV from the option chain, falling back to India VIX for NIFTY 50.
- Movers derive daily weight estimates from dated free-float factors and prior closes. Longer period views use current weights. See `backend/market/movers.py:29–115` and `backend/broker_api/instruments/index_ingestion.py:445,707` for full basket validation and point contribution.
  `points = index_prev_close * weight/100 * change_pct/100`, plus sector totals, breadth and residual points.
- Kite quote budget: all market-package `kite.quote` calls share one process-wide batcher (`QuoteBatcher` in
  `sources/kite_source.py`): at most one call per 3 s, concurrent callers merged (max 500 keys). Indices and
  movers TTL 5 s while NSE is open and 10 min otherwise. `backend/market/market_hours.py:19–48` uses verified IST hours, including special sessions, and treats missing coverage as closed. `backend/broker_api/market/nse_calendar_source.py:278` allows scheduled current-year repair while the following year is unpublished. Holiday data alone cannot supply special hours.
- Daily history is cached 1 h per (symbol, lookback) and the last bar is patched with the live LTP; volatility and
  returns cache only the derived result for 60 s.
- `oi_buildup[].oi_change` = OI minus the first OI seen that IST day (Redis baseline per underlying/expiry/strike/type;
  `oi_change_basis: since_first_seen_today`). The chain has no previous-day OI.

### Autonomous execution development • December 2026

- The [offline qualification command](operations/autonomy-qualification.md) checks a redacted evidence bundle by setup, version and permitted action. It cannot grant live authority. See [verification](operations/autonomy-development.md) for the isolated test record.

- Session jobs require verified calendar hours and a pinned schedule revision at launch. Older queued jobs without that revision stop for review. `backend/strategies/supervisor.py` sweeps orphans while siblings run. Cleanup uses bounded retries, with no automatic transfer of live authority. `backend/app/bootstrap.py` checks token changes every five seconds by default and wakes order reconciliation on verified rotation.
- Hosted sessions can opt into the [SDK decision ledger](../sdk/python/README.md#durable-session-decisions). `backend/strategies/session_decisions.py` pins the active run, attempt, nonce and version. A callback may be repeated before commit. Only the committed envelope is delivered, and execution is a separate request. A pending decision blocks newer work. The only version handoff carries completed state between the two [reviewed portfolio sources](../backend/strategies/portfolio_versions.py) in Practice, on a different occurrence after reconciliation and a fresh version-bound grant. Live and unknown versions stay blocked. Apply `20261218_session_decisions` before the new API.

- `backend/strategies/{financing,reservations,live_adapter}.py` check new governed live option exposure at admission, reservation and writer preflight. A competing setup's reservation, unsettled step or published position blocks the same account, exchange, contract and product in either direction. Active option runs are checked separately, including other runs of the same setup. Paper retains its opposite-direction rule. Shared funding in `backend/strategies/shared_options.py` requires a versioned grant with an explicit trading budget, investing reserve and cash buffer. The builder remains excluded from shared funding. Existing grants receive no access by default.
- `KITE_MANUAL_INTERVENTION_ENABLED=1` plus arming one entered generation permits the manual intervention workflow. A verified partial close can start a persisted 60-second deadline. Exit and takeover are scoped to the incident. Resolution requires terminal, reconciled evidence. `backend/api/services/manual_intervention.py` hands off to staged protection only after checking for competing activity.
- `PROTECTION_REST_QUOTES=1` allows a fallback for held options through the shared batcher. `backend/options/protection/quote_fallback.py` validates timestamps, contract and cross-leg skew. Coverage is recorded under `protection_metrics.quote_coverage`. An HTTP mark cannot activate or advance a trailing peak.

- In a [staged option adjustment](../examples/hosted_platform/options_scale_out.py), `residual_mtm` is gross P&L on the remaining lots against priced entry fills after a confirmed proportional resize. `strategy_mtm` includes realized results. Do not rely on a residual mark after a reopen, roll, ambiguous pricing or partial generation. Release of a hedge requires the corresponding quantity of confirmed short buy-backs.
- Hosted delivery sales recheck broker inventory and sell authority in `backend/strategies/delivery.py`. This remains an assisted path. For CNC targets, optional `investment_period` (`YYYY-MM`) reserves the original month on validation, even across new evaluations. `max_turnover_inr` on `target_weights` applies to buys and sales together at frozen reference prices.

- Hosted intraday equity entry uses verified session deadlines. `backend/strategies/mis_squareoff.py` checks MIS quantity again at the writer, independent of the CNC holding. Existing protective schedules remain available on calendar failure. `backend/strategies/{rolls,futures_margin,financing}.py` bind old and replacement contracts and check concurrent funding. Old-contract closes target zero and reject changes in attributable quantity. The live increase gate refuses MCX while tender windows and product authorization remain unverified.

- Hosted `ctx.cadence` supports [clock loops](../examples/hosted_platform/autonomy/session_clock.py), ordered streams and [internal events](../examples/hosted_platform/autonomy/events.md). Gaps stop ordered delivery. `MARKET_RUNTIME_ORDERED_FEED=1` adds bounded reconstruction data. Replay records cannot initiate decisions. `Lookback` verifies completed bar slots against imported hours and reads missing bars from existing history only. Forming daily and MCX daily series are unavailable.
- `HOSTED_SESSION_CAPACITY=1` on the API and supervisor with matching explicit `HOSTED_SUPERVISOR_CONCURRENCY` reserves a slot for finite jobs. Activation can return a capacity conflict. These controls do not certify a deployment. See [latency measurements](operations/autonomy-development.md#capacity-and-protection).

- `HOSTED_PAPER_SESSION_RESTART=1` permits one retry after a proven paper-session child failure with a clean book and a current session. The replacement inherits only a completed checkpoint. Unresolved decisions or work remain fenced. Live restart checks outstanding backup alerts for that setup even on finished runs, before requeue and credential handoff (`backend/strategies/session_restart.py`). See the separate live restrictions below.

- `tests/integration/test_autonomy_trigger_matrix_postgres.py` exercises the 13 trigger kinds against 12 injected failures and a clean control each. Its simulated service boundaries cannot qualify unattended execution. The [development log](operations/autonomy-development.md) separates these checks from the five-session requirement.

- A matching broker net alone cannot establish ownership. `backend/options/protection/shared_exit.py` checks other active runs and published books for staged protection, intervention, governed option reductions, owner reductions and legacy option exit baskets. Unverified staged closes require review. Independent unshared shorts can still close.
- For legacy overlapping spreads only, `OPTION_SHARED_HEDGE_RELEASE_ENABLED=1` allows server protection to verify an initial short buy-back and separately verify hedge release after closure. Default off. Only identical, unchanged paired spreads can qualify. Proof requires fresh complete order and position evidence, no manual residual or unresolved liability, consistent owner bindings and exact per-run trade quantities. It runs again at the stage claim. A partial or failed first buy-back on shared inventory requires owner review before any retry. This exception never authorizes new overlapping entries.

- [Practice and replay](../examples/hosted_platform/autonomy/README.md) support trusted local source and a bounded opt-in `practice_recording` for one finite hosted paper evaluation starting flat. Replays use simulated fills. The job page distinguishes recorded acknowledgement, observed fills and estimated slippage from missing broker send times. It shows up to 20 current-run evaluations via the owner-only `execution-diagnostics` route.
- On the setup page, arming binds the reviewed generation and structure digest. A takeover can be accepted before the incident deadline even during an evidence outage. The shared-funding switch requires explicit confirmation to clear limits and a separate grant. A conflicting active shared grant must be revoked first.

- A linked futures roll must reference the frozen `open_new` acquisition and its matching old-contract peer. A plain futures target or reversed `close_old` cannot open a roll (`backend/strategies/rolls.py`).

- [Owner recovery checks](operations/autonomy-development.md#b--final-owner-interface-checks) reproduce concurrent polling during an exit commit using independent SQLite connections. The production store is unchanged by this test fix.

- The mixed-load [timing breakdown](operations/autonomy-development.md#d3--protection-timing-breakdown) separates wake-up delay from evaluator duration. The release limit applies to total time. Capacity remains unqualified.

- `backend/platform/settings.py` checks `expected_updated_at` under the existing settings write lock. The owner panel supplies the reviewed revision, including a null first write. A loss edit cannot change an existing lane map. Stale revisions return HTTP 409.

- `backend/broker_api/session/restart_probe.py` checks the account profile, holdings, orders, position marks, margin availability and connected stream status for recovery. The API and market runtime compare the system session row version. A rotation invalidates evidence. A verified rotation wakes the order and trade readers. Deployed services must share the current schema and protocol.

- `backend/strategies/live_adapter.py` supplies `before_send` for increasing option steps. `manual_intervention.py` treats a changed digest or generation as unarmed. A clean run can be explicitly armed again. Consent is never copied across a resize.

- The downgrade in `backend/alembic/versions/20261218_session_decisions.py` requires an empty ledger under an exclusive table lock. Keep a compatible reader and writer when decisions exist.

- `backend/options/protection/backup_basket.py` checks qualified short-only baskets and binds exact child order IDs and fill evidence to one generation. A recorded trigger remains a staged exit obligation. Raw Kite has no qualified mapping and cannot create an alert even with the switch on. No automatic re-arm after an adjustment.

- Hosted paper practice supports one bounded session using the SDK ordered tick or built-in clock driver. Replay runs the same Python source and reproduces callback state and complete proposal fingerprints using typed observations and local execution simulation. Feed and clock gaps block completion. Use full-depth streaming for modeled fills and signal-only replay for plans whose protective execution the simulator cannot model. The supervisor enforces a workspace recording quota and retention, preserving active tapes and starting expiry after confirmed process cleanup.

- `backend/market/sources/kite_source.py` resolves queued HTTP fallback quotes at the rate-limit slot. Different client factories retain separate batches under one shared throttle.

- `HOSTED_SUPERVISOR_CHILD_ISOLATION=bwrap` uses `backend/strategies/supervisor_isolation.py` with a dedicated `HOSTED_SUPERVISOR_WORKER_SOCKET`. Missing prerequisites block launch. Requires a clean dedicated runtime, bwrap, socat and a [worker-only gateway](operations/worker-gateway.nginx.conf). The default deployment has none of these guarantees.

- The supervisor overlay places its socket at `/run/kite-worker/endpoint/api.sock`. Only this packaged endpoint directory is mounted read-only in the sandbox. A retry can reach a replacement socket after nginx exits. Custom paths retain a single-file mount and need a fresh worker if the socket is replaced. `worker_gateway_entrypoint.py` guards startup with an exclusive directory lock and removes only an unchanged, gateway-owned socket refusing connections. An interrupted HTTP request or stream still needs the normal reconciliation or replay checks. Drain workers and upgrade the gateway, runner and nginx config together. Preserve the endpoint directory across restarts and verify the existing volume permits the gateway UID and child group to access it.

- The restore probe requires a fresh successfully published receipt from each subscribed connection epoch. Old publications and another shard’s ticks cannot qualify a reconnect. The API also takes a shared lock on the current session row during the final database check.

- `frontend-next/features/strategies/components/hosted-setup-guide.tsx` shows saved source checks and the scheduled occurrence. Its practice launch requires confirmation and is pinned to finite paper mode. Intervention timing uses the API observation instant plus monotonic browser time. The API still enforces the actual deadline.

- Hosted sells require Kite realised_quantity and settled inventory after holds and authorisation checks. Other strategies' units are reserved. Corporate action confirmation must still match the latest verified holding observation, including ISIN, units and cost basis. Older cases without that evidence await a fresh observation. No automatic corporate action classification or entitlement split. Delivery remains assisted.

- The roll watcher flags missing expiry dates and approaching deadlines for owner review. Only successful expiry alerts suppress another attempt that IST day. Roll acquisitions require later replacement expiry, verified venue and exact peer correspondence. No automatic liquidation. No authoritative MCX tender feed or approval, so increases remain blocked. MIS sizing requires the exact instrument token in the strategy and Kite books. No real alerts, broker traffic, funds, live deployment or new flags.

- `backend/options/protection/backup_stop.py` records failed preflight as unsent while holding the run lock. A triggered, still-enabled verified basket must be disarmed before residual reconciliation. Untriggered retirement needs same-day evidence before and after broker reads.

- `backend/strategies/{rolls,expiry_policy}.py` preserve the old-contract close after replacement proof even if warning and proof race. The owner can still stall a roll. `plan_pipeline.py` timestamps live funding at the start of broker reads. Admission, option reservation and staged funding checks reject future dates.

- `documents/operations/worker-gateway.nginx.conf` distinguishes the host forwarding port from the application and the isolated relay. `tests/ops/test_worker_gateway.py` covers the policy with a real temporary nginx process and a synthetic HTTP and WebSocket upstream.

- `backend/strategies/corporate_actions.py` requires matching holdings no more than 120 seconds old for confirming a suspected split or bonus. Missing or invalid rows revoke the latest observation. Failed reads cannot refresh it. Longer polling intervals can temporarily prevent confirmation.

- `backend/strategies/session_restart.py` requires `HOSTED_LIVE_SESSION_RESTART=1`, an exact setup in `HOSTED_LIVE_SESSION_RESTART_STRATEGIES`, live enablement and a current grant. A verified bwrap child exit opens a 45-second reconciliation window. At most three attempts per setup in 15 minutes can resume a flat book after fresh ingestion and a matching stream probe. Unavailable evidence, changed policy and unresolved orders block restart. Probe evidence is process-local. `backend/api/routers/worker_proposals.py` moves proposal work off the event loop with two permits per app and refuses queued decision starts after one second. No new order authority follows from a restart.

- `sdk/python/kite_algo_worker/cadence.py` rechecks selected observations after indicator warm-up and before submitting callback results. A stale claim commits only an unchanged-state no-op. Completed canonical weekly and monthly periods skip without returning an older plan. Calendar warm-up narrows to required verified dates.

- `backend/strategies/{practice_retention,supervisor,supervisor_process}.py` release a paper recording reservation after a proven launch refusal or confirmed process cleanup. Unknown starts stay charged. The retention scan verifies file identity before expiry and skips unmanaged recordings.

- `backend/strategies/setup_loss.py` uses current-day flows and carried quantities, excluding stale closed history. Zero net positions need no current price, but a closed carry still requires verified basis. `setup_loss_monitor.py` alerts outside verified hours and limits automatic reductions to verified MIS obligations.

- `backend/platform/status.py` adds `work_pending` to authenticated watchdog evidence. `scripts/ops/watchdog.py` raises an after-hours incident for outstanding work. Only a fresh known-clear response resolves that incident.

- `backend/api/routers/strategy_option_runs.py` reports `backup_protection` on owner option runs from stored inventory. A triggered alert stays pending through residual exit work. Server-only means there is no confirmed broker backup. The endpoint makes no broker request and gives no assurance about application availability.

- The Setup tab and option cards read the same owner-only backup evidence in `frontend-next/features/strategies/components/{hosted-setup-guide,hosted-options-panel,option-backup-status}.tsx`. Unverified backup inventory never appears as active protection. Paper confirmation explains fill differences.

- `tests/integration/test_setup_load_postgres.py` now measures end-to-end protection and scheduling lag over a configurable duration or a 2× replay of redacted millisecond offsets. The workload has independent event identities. Counters include overdue timer samples through shutdown. `SETUP_LOAD_REQUIRE_BUDGET=1` enforces the original budgets. The [engineering measurements](operations/autonomy-engineering-review.md) still fail qualification.

- `scripts/autonomy_qualification.py` checks the full session and ten-minute replay against the candidate calendar, matched host settings, the consumed recording digest and measured work, timer and latency budgets. See the [evidence guide](operations/autonomy-qualification.md). Its output is for human review only.

- `tests/integration/test_autonomy_milestone_postgres.py` replays `LiveJournalProjector` twice for the recovered ETF entry and checks the worker context and a single owner-scoped trade via `StrategyJournal`. Automatic projection timing and live venue behavior remain unqualified.

- `backend/strategies/execution_snapshot.py` gives pending backup records priority over ordinary finished history on owner reads. Overflow reports unknown coverage. The API requires matching account and environment evidence. This option does not change admission.

- `frontend-next/features/strategies/components/hosted-setup-guide.tsx` reports inventory age for the default execution mode. It checks a 60-second limit on the existing 30-second UI clock, responds to connectivity loss and reuses the owner read on refresh. A record of retired protection is historical.

- When `ALERTS_EMBEDDED=false` and `MARKET_RUNTIME_REQUIRE_AUTH=1`, `backend/app/bootstrap.py` starts the trusted refresh in `backend/workflows/worker_entry.py`. It renews `finance-app-alerts:standalone:` owners from active catalog bindings. An incomplete read cannot renew a cached lease. Monitor subscription refresh and worker activity separately. [Rollout checks](operations/autonomy-access.md) remain required.

### Session recovery update · 18 December 2026

- After confirmed child death, settled work and revoked authority, `backend/strategies/session_restart.py` calls `resolve_retired_delivery` in `session_decisions.py`. The prior receipt is recovered or the undelivered envelope is durably refused. A validated, unrequested plan is retired. A claimed decision with no committed output, contradictory evidence and uncertain broker work remain blockers. No successor submits a retired decision.
- The live recovery clock starts at the first verified restoration and persists through rebind and handoff. The 50-second allowance leaves ten seconds for detection. An extended outage alerts once while checks continue until cutoff, subject to the original grant and retry limits. This is a target awaiting a deployment drill.
- The supervisor overlay packages a private gateway, bubblewrap and socat. `supervisor_entrypoint.py` checks the isolated child path before accepting work with live recovery enabled. See [packaging and host prerequisites](operations/autonomy-engineering-review.md). No production enablement is implied.
- A single-instrument ordered stream can bridge a bounded same-epoch sequence gap with complete history. Use `cadence.stream(callback, rebuild=...)` with a pure state reducer. No proposals on reconstruction or owned fill/position feedback. Missing history, an ambiguous merged order or an epoch change stops recovery. The Go shard binds callbacks to their original connection.
- Fill polling asks for the session history from the last consumed execution with a minute of overlap. A truncated, stale or inconsistent page blocks feedback. The maximum page is 128 entries. Delays beyond the overlap may still require manual reconciliation. Original fill time is in `filled_at`.
- Bound weekly and monthly investment clocks may opt into `Trigger(..., catch_up_seconds=...)` on a clock or fresh quote. The SDK restricts late proposals to CNC single-instrument or target-weight plans. Original period identity survives holiday shifts. Default zero retains previous timing, including explicit missed-slot policies. No cross-session catch-up.

### Grant, funding and loss-stop update · 18 December 2026

- Owner grant requests accept either `shared_options_funding` or `account_funding`. Both pin the same policy version, trading amount, investment reserve and cash buffer for the account and environment. The second additionally requires the setup allocation. An active peer with a different split blocks issuance. Pure CNC uses investing cash above the buffer and its own allocation. The reserve is a protected amount, not an investing ceiling. Legacy grants keep their allocation and must respect reserved cash. They do not acquire shared access or opt into another setup's trading cap. See `execution_authorization.py`, `shared_options.py`, `admission.py` and `reservations.py`.
- New bounded code option grants require explicitly clearing the daily loss field. Existing grants, retries and independent expiry loss limits retain their restrictions. No setup-wide option liquidation was added.
- The MIS loss monitor joins the surviving same-day inventory to executed plans, bindings and the original opted-in grant. Revocation, replacement or expiry can no longer by itself prevent that reduction. Uncertain ownership, mixed grants, outstanding orders and hedged books still require reconciliation. This path covers MIS equity and standalone futures. Entry rights still use current authority. Session restart now selects the exact environment's grant. Shared, uncovered and setup-stop grants retain the existing restart exclusion.
- A released futures roll close can be sized down to a verified same-side remainder. Broker quantity, unsettled orders and attributed ownership are rechecked before live submission. A terminal partial cancellation already requiring repair stays in repair. No automatic resend.

### Protection scheduling and load · 18 December 2026

`ProtectionScheduler` starts the first evaluation immediately. Further ticks in the 250 ms interval coalesce into a trailing pass. Scheduled siblings share one fresh pending-run discovery and the repository fetches active owner run views in a batch. The independent watchdog and per-run lock remain. The claim and timeline commit precede the exit. Only optional UI timeline notifications use a bounded 128-row queue with a 250 ms publish timeout. The writer reserves a preflight slot for reductions. An in-flight call cannot be preempted.

The supervisor overlay enables the same capacity check for API and runner. Three children allow two sessions and one finite job. Twenty simultaneous sessions require at least 21 children and host qualification. No capacity increase was applied. The synthetic exit and timer results in [engineering review](operations/autonomy-engineering-review.md#remediation-4--latency-and-capacity) do not establish production capacity.

### Strategy detail and funding interface · 18 December 2026

The strategy detail page uses active job, schedule and default mode in that order to identify the initial book. Confirmed alternative books are labelled. The option list, run detail, pending work and Flatten carry their environment through the API and query cache. Switching books resets the Flatten dialog. The header Exit now action belongs to the row it describes. The setup guide exposes existing open-run and exit information, distinguishes practice from real money and shows switched-off state. Stop on an entering options job requests worker shutdown and leaves open orders and positions alone. Takeover remains available during the waiting window after disarming, while Exit now still requires armed evidence.

Money can pin the optional account split alongside an individual allocation. The form preserves pinned amounts for same-environment renewal, requires acknowledgement to drop that split, and keeps shared options separate. A saved daily limit on a newly bounded options grant requires an explicit clearing action. Server authorization and budget checks still govern each request.

### Protection under load · 18 December 2026

`WorkerProtectionRuntime` retains the lock of the individual run while giving the evaluation slot back ahead of paced live structure submissions. Up to three live structure calls proceed at once, capped by the configured evaluation concurrency. Paper keeps the existing evaluation bound. The writer retains its admission, rate and final ownership checks. Session decisions use a lighter previous-state read, and no-op commits condition the update on the full binding, trigger and revision. [Qualification measurements](operations/autonomy-engineering-review.md#stage-6a--latency) still fail the timer regression limit.

### Option handoff and action scope · 18 December 2026

- A dependent entry short needs confirmed ledger fills and fresh hedge inventory at writer preflight. The adapter checks the frozen contract, quantities, working orders, prior sales, pending closes, release deadline, exit state and quote freshness. It repeats local entry and quote guards at the writer callback. The final broker read and actual send remain separate operations.
- Governed option reductions check pending orders and fills at handoff. An empty or incomplete inventory cannot by itself prove a short closed, a hedge releasable or a structure flat. Verified manual closure information survives incident refreshes. A replacement lot cannot be used by that old exit. See `entry_abort.py`, `live_adapter.py`, `manual_intervention.py` and `staged_exit.py`.
- `OwnerActionsService.flatten` checks that the requested book matches its pinned account before any job stop, approval withdrawal or durable Flatten operation. Active jobs and approvals are selected by account and environment. The frontend also keeps confirmed books in the loaded job history selectable after the worker ends. The primary view still follows the active job, schedule and default.

### Offline paper rehearsal · 18 December 2026

In `examples/hosted_platform/run_phase5_acceptance.py`, select `--only options_autonomous_restart_hold_close` explicitly for the synthetic paper spread with a pinned grant. The harness checks two worker identities, grant and plan bindings, no approvals, duplicate refusal, protection transfer and one completed exit. The default approval-based restart scenario still requires two approvals. The second child requests the exit. The handover check tests which worker can resolve the structure. It does not fire a live stop. See [the exact offline commands and results](operations/autonomy-engineering-review.md#stage-6c--offline-rehearsal).

### Market arrival capture · 18 December 2026

`scripts/ops/capture_peak_offsets.py` consumes the ordered tick stream through the SDK for a preselected 20-minute window. Its only API request uses `market:stream` (`backend/api/routers/worker_market.py`, `stream_worker_market_ticks`). A trusted operator must supply a market-only credential. It emits relative arrival times for the offline load harness. See [usage, coverage and review requirements](operations/autonomy-qualification.md#capture-a-peak). A valid file alone cannot establish a real or representative peak.

### Protection load diagnostic · 18 December 2026

`tests/integration/test_protection_latency_postgres.py` can add concurrent decision load with `PROTECTION_LATENCY_WITH_DECISIONS=1`. The test counts overlap with claims and simulated sends and checks the corresponding durable decision count. The [measurements and limits](operations/autonomy-engineering-review.md#stage-6g--timing-under-load) leave capacity unqualified. This switch affects only the test.

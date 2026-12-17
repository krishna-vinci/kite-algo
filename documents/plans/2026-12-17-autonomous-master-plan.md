# kite-algo: 100% autonomous algo trading and investing — master plan

Owner goal (17 Dec 2026): reach a fully autonomous algo trading AND investing standard: code strategies of every
cadence (every tick/second to monthly), running 24/7 where markets are open, self-healing, safe, and easy to use.

Process (owner-defined):
1. DeepSeek (small assistant, reads and summarises only): compare kite-algo with OpenAlgo, list where we lag. -> §2
2. Astra 6.3 medium: grill session on DeepSeek's insights: confirm, reject, improve for our needs. -> §3
3. Astra 6.3 high: write the plan. -> §4
4. Implementation progress is recorded in §5 as work lands.

## 0. Already decided (do not re-ask)
- Strategy -> Setup -> Run model is built and live (17 Dec): strategies are ideas, setups are configured ways to run them, runs are trades.
- One-off builder trades: entry once, exits enforced by server protection all the time, near-expiry close by the app; no daily schedule.
- Exits never depend on a strategy process being alive (server protection, one-click owner exit proven with real money).
- Single trading account XJJ446 (Zerodha Kite); no multi-broker for now unless the plan argues for it.
- Approval-based live entries today; autonomous mode exists with grants.
- Phone alerts go to ntfy (app + external watchdog).
- Backup broker-side protection = Kite ATO, NOT GTT, for option structures (owner, 17 Dec). HARD RULE from a real incident:
  an ATO basket fires all legs at once, so a rejected short buy-back leaves a single naked leg. Therefore the backup ATO may
  only BUY BACK SHORTS (never sell hedges); hedges are sold only by the app's staged exit after the shorts are proven closed;
  the app cancels the ATO before its own exit and reconciles with Kite after an ATO fires; if that cannot be guaranteed,
  the backup is alert-only.
- Kite ATO facts (official docs read 17 Dec: support.zerodha.com ATO + market-price-protection + alerts articles,
  kite.trade/docs/connect/v3/alerts): one alert (LTP etc. of NSE/BSE/NFO/INDICES; NOT MCX/CDS) places a basket of up to 20
  orders; one-time (alert disables after trigger, no re-arm); max 200 ATOs / 500 alerts; disabled on contract expiry or big
  corporate action; MARKET legs get price protection and unfilled quantity becomes a LIMIT that may never fill; a missed tick
  can mean no trigger; API: POST/GET/PUT/DELETE /alerts, GET /alerts/{uuid}/history (placed order ids not documented,
  order_meta undocumented). Docs are SILENT on leg order, behaviour when a leg is rejected, margin check at trigger, and
  out-of-hours triggering. Design consequences: (1) ONE structure-level ATO per run (index-level trigger) whose basket
  contains ONLY short buy-backs, so a rejected leg never creates new exposure; (2) per-leg stops only when a setup explicitly
  chooses leg-wise SL and says what happens to the other leg; (3) ATO is a backup, never the primary stop; (4) after any
  trigger the app reconciles via order book/positions (not ATO history) before acting; (5) re-arm after partial events and
  re-create before contract expiry; (6) MCX strategies need a different backup (alert-only).
- Frontend work is done by Claude; backend by Codex; DeepSeek reads/summarises and does small scoped work.

## 0b. Decisions from the autonomy review — 17 Dec 2026

### Product objective

A single-account platform for fully autonomous algorithmic trading and investing on Zerodha Kite. The owner can write a strategy, configure its setup, test it, authorize it and leave the platform responsible for its operation throughout applicable market sessions.

The existing Strategy → Setup → Run model remains the product foundation.

### Agreed scope

| Area | Decision |
|---|---|
| Authorization | One explicit standing authorization per autonomous setup. Subsequent permitted entries, adjustments, re-entries and exits require no individual approval. |
| Instrument priority | Index options and equity CNC/ETFs first, equity MIS second, futures and MCX thereafter. |
| Investing | Scheduled accumulation, fundamental screening, portfolio construction, rebalancing, cash allocation and automated selling. |
| Cadences | Every received tick, sampled ticks, seconds, N minutes, market session, daily, weekly, monthly and internal events. |
| Internal events | Price, indicator, screener, fill and position changes. |
| External signals | TradingView and Chartink webhooks deferred. |
| Authoring | Python SDK, reusable examples, intuitive setup configuration, practice preview and runtime diagnostics. |
| Research | Historical replay and realistic practice execution are core product capabilities. Reuse strategy code and account for costs, slippage and settlement. |
| Broker | Zerodha only. |
| Notifications | ntfy through the application and independent watchdog. |

### Risk and autonomy

- Explicit rupee limits per setup and account, with separate trading and investing budgets.
- Missing mandatory limits prevent autonomous exposure increases.
- Daily-loss breaches stop additional exposure immediately and automatically close affected intraday trading books. Preserve long-term investments unless their own policy explicitly authorizes liquidation.
- Automatic re-entry requires explicit setup permission, a cooldown, a fresh signal and a daily count limit.
- Exits, hedge protection, repair and emergency reduction remain server-owned and independent of strategy process health.
- Use Kite ATO for broker-resident option backup protection. GTT may be appropriate for individual stocks and ETFs.
- Broker-required authentication and authorization remain explicit operational dependencies.
- Numerical risk limits, loss measurement, mandatory ATO policy and re-entry defaults remain pending round-two decisions.

### Reliability requirements

1. Reconcile uncertain broker outcomes before retrying. Quarantine unresolved submissions. Prefer a missed entry over duplicate execution.
2. Recover eligible strategies within 60 seconds of dependency restoration, preserving durable state and evaluation identity.
3. Bound restart attempts and escalate persistent failures through ntfy.
4. Benchmark 20 concurrent setups, including five streaming setups, with measured tick-to-decision latency and no protection starvation.
5. Preserve independent exit enforcement throughout worker failure and recovery. Surface any condition preventing actual broker execution.
6. Keep the existing governed proposal, admission, reservation, authorization, execution and attribution pipeline.

### Production acceptance

Each execution category requires:

- Deterministic failure-injection tests covering crashes, restarts, connectivity loss, stale feeds, expired credentials, ambiguous submissions and partial fills.
- Five consecutive clean practice sessions.
- One explicitly owner-authorized small live lifecycle proof, with partial-fill and restart handling demonstrated across the acceptance evidence.
- Zero duplicate orders, unexplained positions, lost strategy state or unresolved attribution discrepancies.

Every real-money proof requires separate owner approval.


## 1. References
- **Start here: documents/plans/2026-12-17-handoff-to-astra.md (everything the orchestrator knows).**
- Platform truth: documents/kite-algo-platform-reference.md
- Always-on draft: documents/plans/2026-12-17-always-on-strategies.md
- Strategy -> Setup -> Run (done 17 Dec): documents/plans/2026-12-16-strategy-setup-run-design.md
- Production plan and live evidence: documents/plans/2026-12-15-production-remaining.md,
  documents/research/live-test-evidence-2026-12-16.jsonl
- Earlier OpenAlgo studies: documents/openalgo-vs-kite-algo-2026-09-18.md,
  documents/openalgo-hosted-strategy-usability-review-2026-09-23.md,
  documents/research/2026-12-06-openalgo-live-trading-study.md, documents/research/openalgo-competitive-production-plan-2026-09-26.md
- CNC readiness: documents/research/cnc-readiness-2026-12-16.md; journal audit: documents/research/journal-audit-2026-12-16.md

## 2. DeepSeek insights: kite-algo vs OpenAlgo (17 Dec, OpenAlgo commit 0b238988; full copy: documents/research/openalgo-gap-report-2026-12-17.md)

# dsoa: kite-algo vs OpenAlgo capability report

Read-only static review. `O:` = OpenAlgo shallow clone `0b238988` (17 Dec 2026); `K:` = kite-algo code plus the current platform reference and master plan. No repo edits; OpenAlgo code was not run.

| Capability | OpenAlgo (exists? how) | kite-algo (exists? how) | Gap |
|---|---|---|---|
| Strategy hosting/runtime | **EXISTS, four surfaces**: Python Strategy Host (isolated process, logs, schedule, boot restore), managed multi-leg Strategy Module (checkpoints and recovery), Flow workflows, compiled OpenScript. `O:blueprints/python_strategy.py:762-980,3768-3880`; `O:services/strategy_module/{engine,checkpoint,recovery}.py`; `O:services/openscript_runner_service.py` | **EXISTS**: governed hosted Python, immutable versions, capabilities, sandboxed child, supervisor concurrency 3, streamed logs. No reattach/replay; `continuous` is a label; production has not exercised more than one child. `K:documents/kite-algo-platform-reference.md §4`; `K:backend/strategies/supervisor.py:14-19` | Kite lacks a long-lived worker with restart/resume; OpenAlgo lacks Kite's proposal/admission governance. |
| Cadences | **EXISTS, fragmented**: daily start/stop for Python and Strategy Module; Python scripts may loop arbitrarily; Flow interval seconds/minutes/hours plus 5s price polling and push order updates; OpenScript bar cadence. `O:blueprints/python_strategy.py:2003-2067`; `O:services/flow_scheduler_service.py:169-270`; `O:services/flow_price_monitor_service.py:1-60`; `O:services/flow_order_update_monitor_service.py:1-40` | **PARTIAL**: interval >=1 minute creates one finite job per slot; daily/weekly/monthly/calendar/market_session; one decision per job; no tick/second/stream; `continuous` is a label. `K:backend/strategies/models.py:254-256`; `K:backend/strategies/scheduling.py`; `K:...reference §4.4` | Kite has no native continuous tick/session strategy worker. |
| Event/webhook triggers | **EXISTS**: Strategy Module `/strategy/webhook/<token>` batch/start-stop or long/short entry/exit; Chartink `/chartink/webhook/<id>` BUY/SELL/SHORT/COVER with time windows; Flow webhook token+secret; TradingView/GoCharting JSON helpers plus generic REST; Amibroker via generic REST, no dedicated adapter. `O:blueprints/strategy_module.py:1854-1920`; `O:services/strategy_module/webhook.py:643-950`; `O:blueprints/chartink.py:1019-1188`; `O:blueprints/flow.py:1071-1198` | **MISSING** for strategy action: alerts notify only and never trade. `K:...reference §8` | Largest event-cadence gap. Kite needs signed, idempotent trigger-to-proposal, never raw order. |
| Streaming data | **EXISTS**: authenticated WS proxy for LTP/Quote/Depth and order updates, ZMQ fan-in, pooled connections, reconnect/resubscribe, REST fallback. `O:websocket_proxy/server.py`; `O:services/strategy_module/tick_feed.py:1-60`; `O:services/websocket_client.py:1-80` | **EXISTS**: Go market-runtime owns Kite WS, up to 3 shards, Redis pub/sub, tick cache, 1m-60m/day candles, options sessions and Greeks. `K:...reference §2` | Kite deeper server-side candles/Greeks; OpenAlgo better authenticated push and multi-broker depth. Kite market-runtime/WS has no auth (`§12`). |
| Order types/smart/basket/split | **EXISTS**: place/modify/cancel, GTT, close/cancel all, smart target-position, basket, split (max 100), options single/multi; direct raw API; rate limits. `O:restx_api/__init__.py:67-118`; `O:services/{place_smart_order,split_order,basket_order,options_multiorder}_service.py` | **PARTIAL**: governed single CNC/MIS, target_weights, futures, option_structure, gated LIMIT/MARKET, autoslice; `intent_bundle` paper-only; raw write routes intentionally off. `K:...reference §3, §5.2, §5.6` | OpenAlgo exposes raw order/basket/GTT APIs; Kite intentionally does not. Kite lacks GTT and live generic basket. |
| Options tools | **EXISTS**: chain/Greeks/multi-Greeks, option symbol, options and multi-options orders, Strategy Builder with payoff/Greeks/what-if, IV smile/surface, OI tracker/profile/range, GEX, gamma density, strike profile, straddle charts, max pain, synthetic future. `O:blueprints/react_app.py:357-448`; `O:frontend/src/pages/StrategyBuilder.tsx`; `O:services/option_*` | **EXISTS**: chain, Greeks, PCR, max pain, payoff, ATM±N/ITM/OTM/delta selectors, ready-made 1-8 legs, delta checks, roll/resize, hedge gate, repair, staged exit, optional backup ATO. `K:...reference §6, §7` | OpenAlgo much broader analytics/visualization; Kite much safer and deeper execution lifecycle. |
| Position/holdings/funds | **EXISTS**: funds, holdings, positions, order/trade books, margin, charges, open/close, portfolio analytics/backtests, sandbox T+1 holdings. `O:restx_api/{funds,holdings,positionbook,margin,charges,openposition,close_position}.py`; `O:sandbox/holdings_manager.py` | **EXISTS**: Kite system-session portfolio, account ingestion, per-strategy attribution, P&L, corporate actions, CNC/MIS conversion, settlement and reconciliation. `K:...reference §3, §5.7, §9` | OpenAlgo broader external lookups and portfolio analytics; Kite stronger ownership and account truth. |
| Risk controls | **PARTIAL**: per-surface leg SL/target/trail, combined SL/target, lock-profit ratchet, trail-to-entry, per-strategy daily-loss auto stop/exit, tick-stale halt, sandbox MIS square-off, scalping event stops, agent risk guard; no unified admission, margin precheck or account cap across REST/Flow/Python. `O:services/risk/`; `O:services/strategy_module/engine.py:2306-2320,2395`; `O:services/scalping_risk_monitor_service.py`; `O:services/agent/safety/risk.py:1-80` | **EXISTS**: admission allocation/notional/margin/freshness, reservations, version risk policy, account daily-loss cap, server-side 250ms/5s protection, MIS square-off, option index/premium/MTM/Greek rules, recovery; daily cap only refuses new exposure, no auto-flatten. `K:...reference §5.3, §7` | Kite safer overall; OpenAlgo has auto-exit on strategy daily loss and per-leg lock/trail-to-entry. Do not adopt OpenAlgo's fragmentation. |
| Kill switch | **PARTIAL**: per-strategy webhook lock plus flatten current run, but scheduler still allows later start; agent and MCP token kill switches; close-all/cancel-all routes and Telegram command; no durable account-wide stop-all-entries. `O:blueprints/strategy_module.py:1438-1505`; `O:services/strategy_module/scheduler.py:520-580`; `O:services/agent/safety/risk.py:1-60`; `O:services/cancel_all_order_service.py`; `O:services/close_position_service.py` | **EXISTS**: owner kill switch closes lanes, stops jobs, runs account close including manual positions and working orders, flattens paper, exposes Safety page, and recovers durably. `K:...reference §5.7`; `K:backend/api/services/kill_switch.py` | Kite clearly ahead. |
| Approvals/action center | **EXISTS**: semi-auto queues place/smart/basket/split/options/multi/GTT, approve/reject/bulk approve, single-send claim; no price/plan/version pin or expiry, no margin/risk recheck; live semi-auto blocks modify/cancel/cancel-all/close; AI agent approval cards. `O:services/order_router_service.py:50-120`; `O:services/pending_order_execution_service.py:1-260`; `O:services/action_center_service.py`; `O:frontend/src/pages/ActionCenter.tsx` | **EXISTS**: approvals pinned to plan/version/policy/catalog, 900s validity, reservation, reduce-only never blocked, approvals inbox. `K:...reference §5.4`; `K:frontend-next/app/(app)/strategies/approvals/page.tsx` | Kite safer. OpenAlgo's bulk/one-click coverage is useful UX; its governance is weaker. |
| Sandbox/paper | **EXISTS**: global Analyzer plus per-Strategy-Module sandbox; event-driven fills for MARKET/LIMIT/SL/SL-M; funds, margin, holdings/T+1, GTT, charges, square-off, catch-up, reset. `O:services/sandbox_service.py`; `O:sandbox/websocket_execution_engine.py`; `O:sandbox/squareoff_manager.py`; `O:database/strategy_module_db.py:308-313` | **PARTIAL**: paper executor fills at opposite depth/LTP, default full fills, heuristic margin/charges, no T+1 or expiry settlement, hosted paper protection and owner actions. `K:...reference §5.5, §5.7` | Kite safer and strategy-bound; OpenAlgo more realistic and broader market simulation. |
| Backtest | **EXISTS**: OpenScript browser backtest, agent code backtest on bars in isolated process (2 concurrent, 90s), portfolio daily-weight backtest with walk-forward/Monte Carlo/tearsheet, SIP backtest, Historify or broker history. `O:frontend/src/lib/trading/backtestRun.ts`; `O:services/agent/tools/backtest.py`; `O:services/agent/backtest/runner.py`; `O:portfolio/{engine,walkforward}.py`; `O:services/sip_service.py` | **MISSING**: no general strategy/portfolio/SIP backtest in reference or app; earlier study notes only narrow option-protection replay; backtest is a later plan. `K:documents/plans/2026-12-16-strategies-page-and-code-strategies.md:4,132` | Large research and investing gap. OpenAlgo has breadth across separate engines, not one unified order-level engine. |
| Analytics/journal | **PARTIAL**: PnL tracker, tradebook, portfolio tearsheet, latency/traffic/health monitors, agent chat journal; no trade journal, episodes or strategy attribution. `O:blueprints/pnltracker.py`; `O:blueprints/{latency,traffic,health}.py`; `O:portfolio/`; `O:services/agent/journal.py` | **EXISTS**: journal v3, daily/weekly/monthly, episodes, notes, incidents/exit evidence, automatic daily review, strategy/idea rollups, paper-vs-live and cost/equity analytics. `K:...reference §8` | Kite clearly ahead on trading journal; OpenAlgo ahead on ops dashboards and portfolio analytics. |
| Alerts/Telegram | **EXISTS**: Telegram/WhatsApp/Slack/Discord alerts; Telegram bot with `/positions`, `/funds`, `/orderbook`, `/chart`, `/closeall`, `/stoppython`, `/mode`; WhatsApp bot; browser chart alerts only fire while `/trading` is open. `O:services/alerts/registry.py`; `O:services/telegram_bot_service.py:1020-1060,2870-3134`; `O:blueprints/alerts.py:1-30` | **EXISTS**: server-side alerts, workflows, screeners, universes, outbound Telegram/ntfy; no inbound commands; alerts never trade. `K:...reference §8` | OpenAlgo ahead on channels/inbound phone ops; Kite ahead on server-side alert logic/screeners. |
| Multi-broker | **EXISTS**: 39 broker plugins including Dhan sandbox and Delta Exchange; shared normalized REST/WS adapters. `O:broker/`; `O:README.md:55-98`; `O:websocket_proxy/broker_factory.py` | **EXISTS**: Zerodha only by design. `K:...reference §3` | Large breadth gap; low priority for a Zerodha-only owner. |
| API/SDK/MCP | **EXISTS**: 52 REST namespaces, PyPI SDK pinned 2.4.1, 51 MCP tools across stdio/HTTP with OAuth, read-only env filter, annotations/trust envelope; no client idempotency key on raw orders. `O:restx_api/__init__.py`; `O:pyproject.toml:85`; `O:mcp/mcpserver.py:234-240,526-1080`; `O:blueprints/mcp_http.py` | **EXISTS**: worker SDK, read APIs, raw write routes off; Go MCP catalog currently has 81 entries (reference says 73), read/paper/live profiles, capability checks; HTTP bearer optional, compose defaults profile to live. `K:mcp/go/internal/catalog/catalog.json`; `K:mcp/go/internal/policy/policy.go`; `K:reference §4.5, §8`; `K:compose.mcp-go.yml:20-22` | OpenAlgo broader external surface/remote auth; Kite safer execution-profile boundary. Harden Kite MCP. |
| UI/UX | **EXISTS**: very large React suite across terminal/chart, Flow, option tools, Python editor, backtesters, Action Center, AI agent, sandbox and ops pages. `O:blueprints/react_app.py`; `O:frontend/src/pages` | **EXISTS**: focused owner app for Home, Strategies, Approvals, Portfolio, Alerts, Options (read-only), Journal, Safety, Settings; no manual order entry. `K:...reference §9`; `K:frontend-next/app/(app)` | OpenAlgo broader and easier for authoring/research; Kite cleaner for governed operations. |
| Deployment/ops/resilience | **EXISTS**: one Docker service plus WS proxy, SQLite volume, Gunicorn single worker; persistent Flow jobstore, Python boot restore, Flow trigger restore, health monitor; no HA; Python process crash is not auto-restarted. `O:docker-compose.yaml`; `O:start.sh:655-657`; `O:services/strategy_module/state.py:1-30`; `O:blueprints/python_strategy.py:3768-3880`; `O:app.py:928-940` | **EXISTS**: Compose multi-service stack (Postgres, Redis, Go market-runtime, FastAPI, Next, supervisor, optional MCP), durable execution and recovery, readiness checks; supervisor no reattach/replay, one runner container, >1 child not exercised in production, live proof options only. `K:...reference §1, §4.3, §12` | Kite stronger transactional safety; OpenAlgo simpler and closer to self-restoring long-lived strategies. |
| Security | **EXISTS**: Argon2 passwords, TOTP 2FA, Fernet/PBKDF2 token and key encryption, CSRF/CSP/security headers, rate limits, IP bans, device OAuth, WS auth, hashed webhook token plus IP allowlist. Weak: Python host copies full `os.environ` (including app/broker secrets); Chartink UUID webhook; Flow URL/payload secret; MCP can toggle analyzer. `O:database/user_db.py:1-100`; `O:database/auth_db.py:60-105`; `O:app.py:199-312`; `O:blueprints/python_strategy.py:867-884`; `O:services/strategy_module/webhook.py:693-760` | **PARTIAL**: scoped worker tokens, single admin JWT, same-origin, capability gating, sandboxed child with allowlisted env; gaps: unauthenticated market-runtime/WS, default DB/Redis credentials, plaintext Kite token, optional MCP bearer with non-constant-time compare, MCP compose default live. `K:...reference §3, §8, §12`; `K:compose.mcp-go.yml:20-22` | OpenAlgo ahead on app-level auth and credential protection; Kite ahead on strategy secret isolation and execution boundary. |

### 2. Where kite-algo lags OpenAlgo

1. **Always-on code runtime and self-healing.** OpenAlgo runs long-lived Python processes and restores them on boot (`O:blueprints/python_strategy.py:3768-3880`), checkpoints managed strategy runs every 5s (`O:services/strategy_module/checkpoint.py:1-80`), and persists/restores Flow triggers (`O:app.py:928-940`). Kite's interval schedule creates a finite job per slot and its supervisor explicitly does not reattach or replay (`K:backend/strategies/supervisor.py:14-19`; `K:...reference §4.3-4.4`). Idea: build a supervised session worker with `ctx.on_tick`/`ctx.every`, DB state, bounded restart/backoff, and the same governed proposal path.
2. **Event and webhook signal ingestion.** OpenAlgo has dedicated TradingView-style, Chartink and Flow trigger paths (`O:services/strategy_module/webhook.py:643-950`; `O:blueprints/chartink.py:1019-1188`); kite alerts only notify (`K:...reference §8`). Idea: add a signed, idempotent inbound trigger endpoint that submits a proposal/evaluation only, with dedupe, cooling-off, IP allowlist and audit.
3. **Security baseline on exposed services.** OpenAlgo has Argon2, TOTP, Fernet-encrypted broker/API keys, CSRF/CSP, rate limits, IP bans, device OAuth and authenticated WS (`O:database/user_db.py:1-100`; `O:app.py:199-312`). Kite has known gaps: unauthenticated market-runtime/WS, default host DB/Redis credentials, plaintext Kite token, optional MCP bearer and compose defaulting MCP to live (`K:...reference §12`; `K:compose.mcp-go.yml:20-22`). Idea: harden those surfaces first; keep Kite's allowlisted strategy environment.
4. **Backtesting and research data.** OpenAlgo has OpenScript, agent code, portfolio/walk-forward/Monte Carlo and SIP backtests plus Historify (`O:frontend/src/lib/trading/backtestRun.ts`; `O:portfolio/engine.py:100-260`; `O:services/sip_service.py`). Kite has no general backtester (`K:documents/plans/2026-12-16-strategies-page-and-code-strategies.md:4,132`). Idea: one Kite-native backtester sharing the strategy SDK/data semantics, with costs, benchmark, walk-forward and portfolio/SIP support added in that order.
5. **Authoring and ease of use.** OpenAlgo offers Flow visual workflows, a Python editor, a payoff/Greeks strategy builder, a built-in AI agent and guided documentation (`O:blueprints/react_app.py:357-448,896-908`). Kite offers code composer, JSON-schema params, ready-made setups and strategy ideas, but no visual Flow or AI authoring assistant (`K:...reference §4.2, §9`). Idea: keep code strategies but add a visual trigger builder that compiles to a setup/proposal, plus an assistant limited to drafting code and previews, never raw orders.
6. **Options analytics breadth.** OpenAlgo has IV smile/surface, OI tracker/profile/range, GEX, gamma density, straddle charts/PnL and synthetic future (`O:blueprints/react_app.py:357-448`). Kite has chain, Greeks, PCR, max pain and payoff, but not that analytics suite (`K:...reference §6`). Idea: add read-only IV/OI/GEX/straddle views on top of the existing chain and Greeks services.
7. **Paper/sandbox realism.** OpenAlgo's sandbox has event-driven execution, T+1 holdings, GTT, itemized charges, margin and square-off/catch-up (`O:sandbox/websocket_execution_engine.py`; `O:sandbox/squareoff_manager.py`). Kite paper fills at opposite depth/LTP with heuristic margin/charges and no T+1 or expiry settlement (`K:...reference §5.5`). Idea: upgrade the paper ledger with T+1, expiry settlement and itemized charges while preserving run isolation.
8. **Telegram and inbound operations.** OpenAlgo's Telegram bot supports `/positions`, `/funds`, `/orderbook`, `/chart`, `/closeall`, `/stoppython` and `/mode`, plus four alert channels (`O:services/telegram_bot_service.py:1020-1060,2870-3134`; `O:services/alerts/registry.py`). Kite has outbound Telegram/ntfy only (`K:...reference §8`). Idea: start with authenticated read-only commands and a confirmation-gated flatten command routed through the existing kill switch.
9. **Auto-exit at strategy daily loss.** OpenAlgo's Strategy Module stops the run and closes positions when its daily loss limit is breached (`O:services/strategy_module/engine.py:2306-2320,2395`). Kite's daily-loss controls only refuse exposure-increasing plans (`K:...reference §5.3`). Idea: offer an opt-in, strategy-scoped auto-reduction path through the existing reducer, with explicit handling for shared symbols and other books.
10. **External API/SDK/remote MCP breadth.** OpenAlgo exposes 52 REST namespaces, a PyPI SDK and remote MCP with OAuth/read-only controls (`O:restx_api/__init__.py`; `O:pyproject.toml:85`; `O:blueprints/mcp_http.py`). Kite keeps raw writes closed, which is right, but has no comparable public order/intent API or remote-auth story; its MCP also needs bearer hardening. Idea: expose read and governed-intent APIs plus a strategy SDK; keep raw order writes off.
11. **Multi-broker breadth, low priority.** OpenAlgo ships 39 plugins (`O:broker/`); Kite is Zerodha-only (`K:...reference §3`). Idea: add a broker interface only when a second broker is actually needed.

### 3. Where kite-algo is ahead (keep)

1. **Governed execution chain.** Proposal, immutable plan, admission, reservation, approval/grant, dispatch and paper/live execution are one auditable pipeline; approvals pin plan/version/policy/catalog; requests are idempotent (`K:...reference §5.1-5.4`). OpenAlgo has no equivalent admission/reservation chain.
2. **Option execution safety.** Kite uses hedge-first entry with fill proof, short-first staged exits, roll/resize generations, repair, ownership and optional backup ATO (`K:...reference §6-7`). OpenAlgo's Strategy Module sends longs first but does not wait for a fill and uses MARKET orders for entries and exits (`O:services/strategy_module/engine.py:749-900`; `O:blueprints/strategy_module.py:151-160`).
3. **Server-owned protection.** Kite protection runs on 250ms tick debounce plus a 5s watchdog, persists trailing state and survives worker death; MIS square-off and option index/premium/MTM/Greek rules are server-owned (`K:...reference §7`). OpenAlgo's risk engines are in-process or per-surface.
4. **Account-wide kill switch and recovery.** Kite's durable kill switch closes lanes, stops jobs, closes manual positions/working orders, flattens paper and exposes a Safety page (`K:...reference §5.7`). OpenAlgo's per-strategy kill switch does not block a later scheduled start.
5. **Attribution, accounting and journal.** Per-run/strategy books, account truth, corporate actions, CNC/MIS conversion, settlement, daily loss, journal v3 and episodes (`K:...reference §5.7-8`). OpenAlgo relies largely on order tags and a tradebook/PnL tracker; no trade journal was found.
6. **Strategy secret isolation.** Kite's child runs with an allowlisted environment and scoped capabilities (`K:...reference §4.3`). OpenAlgo copies the full process environment into Python strategies (`O:blueprints/python_strategy.py:867-884`).
7. **Fundamentals, screeners and universes integrated with alerts/strategies.** Kite has a nightly fundamentals pipeline, stored fundamentals, screeners and universe resolution (`K:...reference §1, §8`). OpenAlgo has no comparable fundamentals layer in this clone.
8. **Paper/approval safety model.** Kite's paper strategy runs use the same governed proposal path, reservations and owner actions; reduce-only work is never blocked. OpenAlgo's semi-auto Action Center blocks live cancels/modifies/closes and approves static orders without plan/price pinning.

### 4. What OpenAlgo does that kite-algo should not copy

1. **Raw broker-order APIs as the primary strategy path.** OpenAlgo's REST, Flow, Python host and MCP can place/modify/cancel directly, with no admission or idempotency key; MCP documentation itself warns that a timed-out order cannot be safely retried (`O:mcp/README.md:225`). Keep kite's governed proposal boundary.
2. **Python host inheriting the whole server environment.** `O:blueprints/python_strategy.py:869` copies `os.environ`, exposing broker secrets/app keys to user code. Keep Kite's allowlisted child environment.
3. **Semi-auto approvals that block risk reduction.** OpenAlgo blocks modify/cancel/cancel-all/close in live semi-auto (`O:services/order_router_service.py:82-120`; `O:services/cancel_order_service.py:234`; `O:services/close_position_service.py:240`) and does not pin approvals to price/plan or recheck margin. Keep Kite's reduce-only-never-blocked rule.
4. **Single Gunicorn worker plus persistent SQLite as the central runtime.** `O:start.sh:655-657`; `O:services/strategy_module/state.py:1-30`. It is simple to install but not a strong HA or multi-worker base for the owner goal.
5. **Fragmented automation surfaces and risk rules.** OpenAlgo has REST, Python host, Strategy Module, Flow, OpenScript and Agent with different risk/approval behavior; its per-strategy webhook kill switch is not a durable stop of scheduled starts. Keep one governed model.
6. **MARKET-only Strategy Module entries and no fill gate.** Longs-first sequential sending reduces margin rejection but does not prove the hedge filled (`O:services/strategy_module/engine.py:749-900`; `O:blueprints/strategy_module.py:151-160`). Keep Kite's hedge proof and bounded LIMIT gating.
7. **Broker-adapter zoo before demand.** 39 plugins are valuable for a multi-broker product; for a Zerodha-only owner they add surface and test load. Add only the interface needed for a real second broker.
8. **Browser-only chart alerts.** OpenAlgo's chart alerts fire only while `/trading` is open (`O:blueprints/alerts.py:1-30`). Kite's server-side workflows/screeners are the right model; borrow only the channel/inbound-command UX.

### 5. Open questions for a senior reviewer

1. **Reference/code mismatches.** Kite's reference says 73 MCP tools, while `K:mcp/go/internal/catalog/catalog.json` currently has 81 unique entries. The reference also says intraday cadence is missing while §4.4 documents interval schedules. Reconcile both before baselining gaps.
2. **What does self-healing mean for code strategies?** OpenAlgo restores Python strategies on app boot but does not restart a script that crashes on its own (`O:strategies/RESOURCE_LIMITS.md`). Kite's always-on draft wants restart/backoff and state resume. Decide whether that is one supervised session worker, per-run retries, or both.
3. **Backtest fidelity target.** OpenAlgo has separate OpenScript, agent-code, portfolio and SIP backtesters; none is a unified order-level simulation for every Kite strategy type. Decide whether Kite's first backtester is bar/code, portfolio/SIP, options or an order-level simulator.
4. **Daily-loss behavior.** OpenAlgo auto-stops/exits on a strategy daily loss; Kite only refuses new exposure. Decide whether Kite should add an opt-in auto-reduction per strategy, and how it behaves when symbols are shared across books.
5. **Webhook semantics.** Should an inbound TradingView/Chartink/Flow trigger create a new finite evaluation or start a standing session? Define idempotency, dedupe/cooling-off, ownership and how repeated alerts/flips map to proposals before exposing any webhook.
6. **Security scope.** Decide whether multi-broker, remote MCP/OAuth, inbound Telegram/WhatsApp and arbitrary external API clients are required. If not, keep them disabled; if yes, require authenticated, scoped endpoints and no raw-order commands from chat.
7. **Live proof status.** The 16 Dec evidence file records options-only real-money tests plus the `t7` duplicate-close and `t8`/`t9` half-entered-spread incidents; confirm the subsequent fencing fixes with tests before citing them as autonomous-live evidence (`K:documents/research/live-test-evidence-2026-12-16.jsonl`). Stocks CNC/MIS and futures remain fake-broker only.
8. **Historical data strategy.** OpenAlgo supplies Historify plus broker history for backtests. Decide whether Kite will build a bulk historical store/import UI before backtesting or reuse existing candles/broker history first.

Static verification only. No OpenAlgo code, broker connection, backtest or strategy was executed; adapter coverage, live readiness and performance claims for OpenAlgo are marked unverified until run in its own environment.


## 3. Astra review of OpenAlgo comparison (Astra 6.3 medium, round 2)

### 3.1 Overall assessment

OpenAlgo is a useful reference for strategy authoring, scheduling, event delivery, research and practice execution. Its feature count is a poor measure of readiness for this owner's objective.

Kite-algo should preserve its governed execution model, attribution, independent protection and option lifecycle. The highest-value work is making these capabilities continuously available, recoverable and easy to operate.

### 3.2 Corrections to the capability baseline

| Finding | Corrected assessment | Evidence |
|---|---|---|
| Multiple decisions per session | **EXISTS.** A session child can generate and submit multiple distinct evaluations. | `sdk/python/kite_algo_worker/hosted.py:30-49`, `backend/api/routers/worker_proposals.py:252-303`, `tests/api/test_hosted_proposal_authority.py:586-615` |
| Intraday scheduling | **EXISTS.** Finite interval jobs and market-session occurrences are implemented. | `backend/strategies/scheduling.py:183-194,429-457,649-710` |
| Self-healing runtime | **PARTIAL.** Startup recovery fences interrupted attempts. Session evaluation sequence currently lives in process memory. | `backend/strategies/supervisor.py:797-822`, `sdk/python/kite_algo_worker/hosted.py:30-42` |
| CNC live evidence | **EXISTS.** Real NIFTYBEES purchases and a next-session sale were recorded on 8–10 December. Broader portfolio autonomy remains unproven. | `documents/research/cnc-readiness-2026-12-16.md:29-33` |
| GTT | **EXISTS.** Broker placement and worker integration exist. Governed autonomous use requires separate verification. | `backend/broker_api/orders/service.py:1123-1137`, `backend/api/routers/worker_market.py:272` |
| Option backup ATO | **PARTIAL.** Optional per-short premium triggers after complete entry. Triggered fills lack strategy attribution. | `backend/options/protection/backup_stop.py:68-85,179-222`, platform reference §7 |
| Daily loss | **PARTIAL.** Strategy admission measures realized losses. Account admission uses reconciled position day MTM. Automatic scoped liquidation requires additional policy and execution behaviour. | `backend/strategies/daily_loss.py:444-543`, `backend/strategies/admission.py:1241-1279` |
| Exit guarantees | **PARTIAL.** Durable staged exits and server protection exist. Broker availability, evidence freshness and concurrent exit handling remain consequential. | `backend/options/protection/staged_exit.py:1-44`, `documents/research/live-test-evidence-2026-12-16.jsonl:2-4` |

### 3.3 OpenAlgo gaps worth closing

| Priority | Capability | Rationale |
|---|---|---|
| Critical | Persistent runtime, checkpointing and recovery | Fundamental to unattended operation across all cadences. |
| Critical | Duplicate prevention and independent backup reconciliation | Prevent conflicting exits, including broker-triggered ATO orders. |
| Critical | Unified trading and investing risk policies | One account must safely support strategies with different holding periods and loss responses. |
| Critical | Security of exposed services and credentials | Autonomous authority increases the consequences of unauthorized access. |
| High | Streaming SDK and internal events | Enables reactive trading, adjustment and event-driven investing. |
| High | Realistic practice trading and historical replay | Establishes confidence before granting unattended execution authority. |
| High | Investing lifecycle and portfolio accounting | Requires settlement, holdings availability, corporate actions, cash and authorization awareness. |
| High | Setup usability and operational visibility | The owner must immediately understand whether each setup is running, blocked, protected or recovering. |

### 3.4 Capabilities to defer

- External TradingView and Chartink webhooks.
- Multi-broker integration.
- Visual workflow programming and AI strategy authoring.
- Inbound Telegram trading commands.
- Public order APIs and remote MCP expansion.
- Advanced options visualization, extensive research dashboards and Monte Carlo tooling.
- Mutual funds, bonds and automated tax optimization.

### 3.5 Safety findings requiring explicit verification

**Session recovery.** The SDK increments an in-memory evaluation sequence. A replacement worker must recover its durable decision identity before making another proposal. The backend already distinguishes an exact retry from a conflicting decision (`backend/strategies/proposals.py:498-516`).

**Backup ATO coordination.** Current cancellation attempts alert on uncertainty, and the protection watchdog retries cancellations. Automatic staged exits must account for independently triggered broker orders and their fills. The cancellation callback currently discards the confirmation result. This is a potential race requiring targeted verification.

**Market-session consistency.** Interval scheduling reads verified calendar hours, including special sessions. Market-session occurrence construction uses `session_window()`. Verify consistent behaviour for holidays, early closes, special sessions and MCX before claiming universal market-hours coverage (`backend/strategies/market_session.py:143-169`, `backend/strategies/scheduling.py:429-457`).

**Investment autonomy.** Existing CNC live evidence establishes successful delivery execution. Unattended selling still requires verified demat authorization and holdings availability (`documents/research/cnc-readiness-2026-12-16.md:23-24`).

**Protection guarantees.** Distinguish an active protection engine, a detected trigger, an accepted order and a confirmed exit. Track each separately. A running watchdog alone cannot establish that exposure has been closed.

### 3.6 Review conclusion

The strategic priority is dependable autonomous operation across both trading and investing. Extend the existing session and execution architecture, preserve its safety boundaries, and require measurable recovery and execution evidence before expanding unattended authority.


## 3b. Open round-2 questions (answers pending)


### Risk and autonomy

**1. [OWNER] Are these acceptable starting limits for autonomous operation?**

Assuming an illustrative ₹1 lakh account, I recommend the following initial configuration.

| Limit | Trading | Investing |
|---|---:|---:|
| Account capital allocation | ₹30,000 | ₹50,000 |
| Maximum allocation per setup | ₹15,000 | ₹10,000 |
| Daily loss per setup | ₹300 | ₹500 |
| Daily loss across category | ₹600 | ₹1,000 |
| Concurrent active setups | 2 | 5 |
| Automatic liquidation on daily breach | Intraday only | No |

- Combined account daily loss ceiling of ₹1,500.
- ₹20,000 unallocated cash buffer.
- Start with one lot per options structure, subject to margin, allocation and defined-risk checks. Skip trades that exceed limits.

These are proposed pilot limits, pending Krishna's actual deployable capital and approval. Never silently enlarge them to accommodate a trade.

**2. [OWNER] Which loss measurement should trigger automatic intervention?**

Recommend realized plus unrealized daily MTM, including charges, measured from the previous close. Include investment holdings in account-level reporting and entry restrictions, while keeping their liquidation policy separate.

Current strategy admission uses realized losses. The account calculation reads reconciled position MTM. Neither alone implements this complete policy (`daily_loss.py:444-513,520-543`).

**3. [OWNER] Should autonomous option selling require a defined maximum loss?**

Recommend yes. Permit hedged structures with verified maximum loss within budget. Require separate explicit authorization for naked shorts, uncovered straddles and other undefined-risk structures.

**4. [OWNER] Should backup ATO be mandatory for autonomous short-option setups?**

Recommend yes. Arm immediately after confirmed entry, verify continued coverage, and prohibit additional exposure if arming fails. Initiate a controlled exit if coverage cannot be established within 30 seconds.

The current implementation is optional, defaults off and arms only after complete entry (`backup_stop.py:27-35,197-222`).

**5. [OWNER] What should the default backup ATO trigger represent?**

Recommend retaining the existing per-short premium disaster stop as the default, with configurable underlying-index triggers for strategies that require them. ATO baskets should close shorts first and preserve protective hedges.

The current implementation uses each short's own LTP at 3× entry VWAP (`backup_stop.py:68-85,179-195`). Kite supports cross-instrument alerts and linked baskets, although triggering cannot guarantee fills. [Zerodha ATO documentation](https://support.zerodha.com/category/trading-and-markets/alerts-and-nudges/kite-alerts/articles/what-is-alert-triggers-order-ato)

**6. [OWNER] What are the default automatic re-entry limits?**

Recommend one re-entry per setup per session, a 15-minute cooldown, a fresh qualifying signal and sufficient remaining loss budget. Disable re-entry after a daily-loss breach, emergency exit or unresolved reconciliation.

### Runtime and recovery

**7. [TECH] Should we extend the existing market-session model as the unified persistent runtime?**

Recommend yes. Retain finite jobs for independent scheduled evaluations. Extend session jobs for streaming, seconds, continuous intervals and internal events. Persist the evaluation sequence and strategy state across fenced replacements.

Evidence: `hosted.py:30-49`, `worker_proposals.py:252-303`, `supervisor.py:797-822`.

**8. [TECH] How should missed evaluations behave after downtime?**

Recommend skipping stale trading signals, evaluating the current market once on recovery, and allowing one catch-up investment evaluation within a configured window. Reconcile fills and positions before resuming decisions.

Existing interval scheduling already records expired slots as skipped (`scheduling.py:667-710`).

**9. [TECH] How do we prevent an ATO and application exit from buying back the same short?**

Recommend treating ATO orders as first-class execution evidence. Reconcile trigger history, broker orders, fills and remaining quantities before sizing another close. Exercise concurrent trigger, cancellation timeout and partial-fill races.

Today cancellation returns a boolean, but the staged exit callback discards it (`backup_stop.py:316-348`, `protection_runtime.py:1943-1944`, `staged_exit.py:1605-1606`).

**10. [TECH] What constitutes acceptable streaming performance?**

Recommend an initial benchmark of p95 ≤250 ms and p99 ≤1 second from received tick to lightweight strategy decision under the agreed 20-setup workload. Measure broker submission separately. Every-tick mode must detect gaps and backlog, suspend unsafe decisions and alert.

---


## 4. Plan (Astra 6.3 high) (pending)

## 5. Implementation progress
| Date | Item | Status | Commit / evidence |
|---|---|---|---|

# kite-algo: 100% autonomous algo trading and investing — master plan

Owner goal (17 Dec 2026): reach a fully autonomous algo trading AND investing standard: code strategies of every
cadence (every tick/second to monthly), running 24/7 where markets are open, self-healing, safe, and easy to use.

**Current working plan** · [Overall checklist](#overall-checklist) · [Implementation details](#next-phase) · [Practice release](#542-practice-holding-prices-and-the-nifty-500-decision--21-december-2026) · [Platform essentials](#platform-essentials) · [Groups 6–8](#practice-investing-analytics). Sections 0 and 0b govern authority and risk. Section 4.9 governs qualification.

Process (owner-defined):
1. DeepSeek (small assistant, reads and summarises only): compare kite-algo with OpenAlgo, list where we lag. -> §2
2. Astra 6.3 medium: grill session on DeepSeek's insights: confirm, reject, improve for our needs. -> §3
3. Astra 6.3 high: write the plan. -> §4
4. Implementation progress is recorded in §5 as work lands.

## 0. Already decided (do not re-ask)

**Planning complete · 17 Dec 2026.** Phase A is the first implementation step. All pilot amounts remain unset. This document authorizes no live action. The latest decisions in §0 and §0b govern implementation. §5 preserves earlier proposals chronologically.

**Authority.** Each real-money development proof requires separate explicit approval for its bounded lifecycle. Ordinary autonomous operation uses one standing grant per setup. While that grant is valid, permitted decisions need no daily or per-trade approval. Broker login and any required delivery authorization remain separate dependencies. A pause stops new decisions. Revoked, expired or changed authority blocks new risk. Preserve existing protection and authorized reductions throughout.

- Strategy -> Setup -> Run model is built and live (17 Dec): strategies are ideas, setups are configured ways to run them, runs are trades.
- One-off builder trades: entry once, exits enforced by server protection all the time, near-expiry close by the app; no daily schedule.
- Exits never depend on a strategy process being alive (server protection, one-click owner exit proven with real money).
- Single trading account XJJ446 (Zerodha Kite); no multi-broker for now unless the plan argues for it.
- Approval-based live entries today; autonomous mode exists with grants.
- Phone alerts go to ntfy (app + external watchdog).
- **NIFTY 500 Momentum & Mean Reversion sizing (owner, 21 Dec).** Aim for 15 equal momentum positions. At sizing, cap each at 10% of the capital assigned to momentum after the daily exposure adjustment. If one share exceeds the cap, use the next affordable monthly rank and keep the skipped stock eligible for future rebalances. Mean reversion has a separate allocation, so combined exposure to a shared stock can exceed this cap. See §5.36.
- **Open-source hosting (owner decision).** Keep the full platform deployable on one machine through Docker Compose. No home/cloud split, standby trading server, specific cloud provider or VPN required. Operators choose how to meet broker connectivity requirements. External uptime monitoring is optional and has no trading authority.
- **Live recovery on self-hosted systems.** Keep the normal setup on standard Docker Compose. Package the necessary safeguards with the project so operators do not have to maintain custom host security profiles or grant privileged container access. Verify isolation and safe recovery before enabling automatic live restart.
- **Option backup eligibility (owner, 17 Dec).** Neutral strategies and all two-leg strategies use server protection only, including directional two-leg spreads. Other directional strategies qualify for automatic ATO only when one supported boundary exactly matches the authorized exit and the shorts-only rules below hold. Otherwise use server protection and independent monitoring. No backup picker. Server-only exits depend on app availability.
- Backup broker-side protection = Kite ATO, NOT GTT, for option structures (owner, 17 Dec). HARD RULE from a real incident:
  a basket can leave an uncovered short if its buy-back fails while the hedge sale fills. Therefore the backup ATO may
  only BUY BACK SHORTS (never sell hedges); hedges are sold only by the app's staged exit after the shorts are proven closed;
  the app cancels the ATO before its own exit and reconciles with Kite after an ATO fires; if that cannot be guaranteed,
  the backup is alert-only.
- Kite ATO facts (official docs read 17 Dec: support.zerodha.com ATO + market-price-protection + alerts articles,
  kite.trade/docs/connect/v3/alerts): one alert (LTP etc. of NSE/BSE/NFO/INDICES; NOT MCX/CDS) places a basket of up to 20
  orders; one-time (alert disables after trigger, no re-arm); max 200 ATOs / 500 alerts; disabled on contract expiry or big
  corporate action; MARKET legs get price protection and unfilled quantity becomes a LIMIT that may never fill; a missed tick
  can mean no trigger; API: POST/GET/PUT/DELETE /alerts, GET /alerts/{uuid}/history (placed order ids not documented,
  order_meta undocumented). [Zerodha documents configurable basket order](https://support.zerodha.com/category/trading-and-markets/alerts-and-nudges/kite-alerts/articles/what-is-alert-triggers-order-ato).
  There is no documented guarantee of all-or-nothing execution or waiting for earlier fills. Verify individual
  [order outcomes](https://kite.trade/docs/connect/v3/orders/). Do not assume rejection, margin or after-hours behavior. Design consequences: (1) at most ONE structure-level ATO per eligible run (index-level trigger) whose basket
  contains ONLY short buy-backs. A partial basket can leave directional risk. The full run remains due for exit until reconciled flat; (2) per-leg stops only when a setup explicitly
  chooses leg-wise SL and says what happens to the other leg; (3) ATO is a backup, never the primary stop; (4) after any
  trigger reconcile orders, trades and positions before acting. History alone is insufficient; (5) re-arm only for
  verified ongoing exposure after retiring prior orders and alerts. Never re-arm against a pending exit; (6) MCX strategies need a different backup (alert-only).
- Frontend work is done by Claude; backend by Codex; DeepSeek reads/summarises and does small scoped work.

**Owner decision · OpenAlgo follow-up (17 Dec).** Include per-symbol quote fallback for independent protection, automatic warm-up of declared indicators, strategy-controlled stop changes after partial exits and execution timing with slippage. Verify all four under §4.8. The strategy chooses whether to use the stop recipes. Phase A remains first.

**Owner decision · One strategy source (17 Dec).** Use the same version of Python strategy code for historical replay, practice on live data and authorized real trading. The setup selects the environment. Keep broker credentials and execution outside strategy code. Disclose unsupported inputs and differences in fill fidelity before each run.

**Owner decision · Testing scope (17 Dec).** Prioritize realistic practice on live data. Keep lightweight replay of recorded sessions and verified historical data. Advanced backtesting, optimization, synthetic option pricing, bulk imports and large historical archives are outside the product scope. Missing history must never block practice when its own inputs are available. Practice and replay cannot certify broker execution.

**Owner decision · Strategy authority across all types (17 Dec).** Strategy code chooses signals, instruments, target sizes or weights, timing, hedging, adjustments, rolls, re-entry and discretionary exits within the authorized setup. Intentional unhedged option exposure is in scope for code strategies. The platform validates the proposed outcome against the grant and risk policy, controls execution and independently enforces protective exits. It must never silently change a strategy's economic intent or treat a failed hedge as permission to go unhedged. A refusal must explain the binding constraint. This decision grants no live trading authority and leaves the one-off builder rules in place.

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
| Testing | Prioritize live-data practice. Offer lightweight replay with the same strategy code where data permits. Model costs, slippage and settlement. See §0 for exclusions. |
| Broker | Zerodha only. |
| Notifications | ntfy through the application and independent watchdog. |

### Risk and autonomy

- **Q2a · Option conflicts (owner agreed).** Block a new entry that would offset another setup’s position in the same option contract and broker product. Skip the conflicting proposal and record why. Preserve the existing position and its exits. No virtual offsetting books in this phase. Same-direction sharing requires independently verifiable ownership and exits.
- **Q2b · CNC and MIS overlap (owner agreed).** Allow an otherwise authorized MIS short in a stock already held as CNC without a special override. Keep both books and exit instructions separate. Show combined exposure. An MIS order does not authorize a CNC sale or conversion.
- **Independent strategy risk (owner agreed).** Enforce each setup’s own limits across its runs. A local breach affects only that setup. Unrelated setups continue while their own limits and shared safeguards permit. Keep capital reservations and separate trading and investing budgets.
- **Account-wide daily loss (owner agreed).** One account setting with three modes. Disabled is the default for a new account policy. Alert only sends ntfy without interrupting strategies. Automatic intervention requires explicit opt-in. All three preserve setup-level limits, funds, margin, capital reservations, execution integrity and independent exits. No automatic account liquidation is authorized.
- **Daily loss measurement (owner agreed).** Use each setup’s net daily P&L across its runs, including realized and unrealized changes and charges once. Measure carried positions from the adjusted previous close and new trades from execution. Never offset one setup’s loss with another’s profit.
- **Shared options capital (owner agreed).** Newly authorized code options setups share the trading budget first come, first served. No mandatory per-setup rupee allocation or maximum-lots field. Strategy code chooses size. The first eligible request to reserve funds gets them. Protect existing positions, pending commitments, the cash buffer and investing funds. Skip an unfunded increase and explain why. Keep individual allocations for investing and existing grant restrictions until explicit reauthorization. See §3b Q1b and B3b.
- **Defined-risk options (owner agreed).** For new fully hedged, bounded-risk code setups, assume the strategy accepts the entire modeled loss of the position at entry. No setup daily stop for these setups. Do not use a daily P&L amount to reject a spread based on its expiry loss. Keep strategy exits, independent protection, margin checks, separate explicit risk constraints and account settings. This decision does not extend to uncovered or unverified exposure. Preserve existing grants until explicitly reauthorized.
- **Optional daily stop for other setups.** The setup daily loss amount is optional. A blank amount means no setup daily-loss trigger. Continue reporting P&L, applying independent risk controls and enforcing protective exits. Missing mandatory limits prevent autonomous exposure increases.
- Where a setup daily stop is configured, a breach stops additional exposure in that setup immediately and automatically closes its affected intraday trading books. Preserve long-term investments unless their own policy explicitly authorizes liquidation.
- **Accidental manual option exit (owner, 17 Dec).** Alert immediately when a manual leg close breaks a run. Reconcile throughout a single 60-second window, including when the lost hedge exposes a short. Offer **Exit now** or **I’ll handle it in Kite**. The latter cancels only this incident’s countdown while monitoring and protection continue. Without an explicit response, begin closing the affected run’s verified residual at the deadline. Never recreate the missing leg or duplicate a pending close. Independent protective exits remain active. Planned strategy adjustments do not start this timer. See B1b.
- **Dynamic option sizing (owner, 17 Dec).** No new maximum-lots setup field. Code strategies choose entry size and can reduce in stages on distinct triggers within the existing grant, funding and protection rules. A planned partial exit changes the remaining target for the same run. A partial broker fill alone never completes that decision. Preserve one-off builder restrictions and separately approved live proof sizes.
- **Re-entry after a stop-loss or target (owner agreed).** Strategy code decides whether and when to re-enter, including signal conditions, cooldown and maximum count. The backend requires confirmed closure, a new authorized decision, available capacity and compliance with declared risk limits. No platform-wide cooldown, count or signal reset. One-off runs remain single use.
- Exits, hedge protection, repair and emergency reduction remain server-owned and independent of strategy process health.
- Keep backup protection simple for strategy authors. The algo declares its exit rules once. The platform owns backup selection and cleanup. Use Kite ATO for eligible option backups under §0. Show actual backup coverage in the setup and run. Do not ask developers or operators to pick a backup mode or toggle a yes/no switch. This UX decision does not remove GTT from the product or change the separate account loss settings.
- Broker-required authentication and authorization remain explicit operational dependencies.
- Set real budgets at pilot authorization. No example amount becomes a default or an authorization.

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
| OpenAlgo historical options vs practice | The Python backtester takes broker or Historify candles or user data. Default simulated fill is the next bar's open with configured slippage. Its margin engine rejects opening short options, ruling out a complete iron condor backtest there. The separate sandbox can use last price for both bid and ask, masking the spread. Neither path supplies missing expired Kite premiums. | [Data sources](https://github.com/marketcalls/openalgo-docs/blob/main/trading-platform/python/backtesting/README.md#L15), [fills](https://github.com/marketcalls/openalgo-python-library/blob/09a2854dcd5c5499fd7970b27d81df2acfa5a317/openalgo/backtest/run.py#L148-L156), [short-option check](https://github.com/marketcalls/openalgo-python-library/blob/09a2854dcd5c5499fd7970b27d81df2acfa5a317/rust/oa_bt/src/market/margin.rs#L150-L158), [sandbox](https://github.com/marketcalls/openalgo/blob/0b2389884387a59529bd8e5aa03a13e45659af2b/sandbox/websocket_execution_engine.py#L617-L625) |
| OpenAlgo Python strategy reuse | **PARTIAL.** §2 reviewed the server. The separate Python library (09a2854d) accepts the same Strategy class in historical backtest and live-feed sessions. Analyzer selects sandbox or live. Its live runner is intraday MIS, one symbol per strategy, excluding CNC, NRML and daily or longer intervals. The server has separate portfolio and SIP simulators. | [Backtest](https://github.com/marketcalls/openalgo-python-library/blob/09a2854dcd5c5499fd7970b27d81df2acfa5a317/openalgo/backtest/run.py#L66-L78), [live scope](https://github.com/marketcalls/openalgo-python-library/blob/09a2854dcd5c5499fd7970b27d81df2acfa5a317/openalgo/backtest/_live_verbs.py#L54-L120), [portfolio](https://github.com/marketcalls/openalgo/blob/0b2389884387a59529bd8e5aa03a13e45659af2b/portfolio/engine.py#L1-L12), [SIP](https://github.com/marketcalls/openalgo/blob/0b2389884387a59529bd8e5aa03a13e45659af2b/services/sip_service.py#L1-L13) |
| Multiple decisions per session | **EXISTS.** A session child can generate and submit multiple distinct evaluations. | `sdk/python/kite_algo_worker/hosted.py:30-49`, `backend/api/routers/worker_proposals.py:252-303`, `tests/api/test_hosted_proposal_authority.py:586-615` |
| Intraday scheduling | **EXISTS.** Finite interval jobs and market-session occurrences are implemented. | `backend/strategies/scheduling.py:183-194,429-457,649-710` |
| Self-healing runtime | **PARTIAL.** Startup recovery fences interrupted attempts. Session evaluation sequence currently lives in process memory. | `backend/strategies/supervisor.py:797-822`, `sdk/python/kite_algo_worker/hosted.py:30-42` |
| CNC live evidence | **EXISTS.** Real NIFTYBEES purchases and a next-session sale were recorded on 8–10 December. Broader portfolio autonomy remains unproven. | `documents/research/cnc-readiness-2026-12-16.md:29-33` |
| GTT | **EXISTS.** Broker placement and worker integration exist. Governed autonomous use requires separate verification. | `backend/broker_api/orders/service.py:1123-1137`, `backend/api/routers/worker_market.py:272` |
| Option backup ATO | **PARTIAL.** Optional per-short premium triggers after complete entry. Triggered fills lack strategy attribution. | `backend/options/protection/backup_stop.py:68-85,179-222`, platform reference §7 |
| Daily loss | **PARTIAL.** Strategy admission measures realized losses. Account admission uses reconciled position day MTM. Automatic scoped liquidation requires additional policy and execution behaviour. | `backend/strategies/daily_loss.py:444-543`, `backend/strategies/admission.py:1241-1279` |
| Exit guarantees | **PARTIAL.** Durable staged exits and server protection exist. Broker availability, evidence freshness and concurrent exit handling remain consequential. | `backend/options/protection/staged_exit.py:1-44`, `documents/research/live-test-evidence-2026-12-16.jsonl:2-4` |

**Historical data review · 17 Dec.** [Kite historical API](https://kite.trade/docs/connect/v3/historical/) documents continuous daily candles for NFO and MCX futures using a live contract token. [Kite Connect clarifies](https://kite.trade/forum/discussion/14170/historical-candle-data-apis) that expired futures lack intraday candles and expired options lack historical candles, even with saved tokens. [Active options](https://kite.trade/forum/discussion/15361/historical-data-for-expired-options-contract) can be collected while available. A continuous series is useful for signals. Exact roll pricing requires both dated contracts and explicit rollover rules.

**PARTIAL · Local history.** At 81c2928 both cached ingestion and passthrough use the chunked Kite reader with `continuous=False, oi=True` (`backend/broker_api/market/candle_ingestion.py:108,148–172,205–216`). Completed live candles are persisted for subscribed tokens (`backend/broker_api/market/candle_aggregator.py:479–493,539–546`). The candle key is token, interval and time. Separate contract identities and dated broker mappings exist (`backend/schema.sql:104–145,403–417`). The tick publisher updates a latest key and Pub/Sub (`market-runtime/internal/service/redis.go:41–54`). None of this establishes full expired-chain or tick coverage. No production inventory measured in planning.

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

**GTT OCO review · 17 Dec.** [Kite Connect GTT](https://kite.trade/docs/connect/v3/gtt/) maps two price thresholds on one watched instrument to two alternative orders by array index. [Zerodha buy OCO](https://support.zerodha.com/category/trading-and-markets/charts-and-orders/gtt/articles/gtt-buy-oco) confirms broker-side cancellation at trigger and NRML for index F&O. The remaining order can still fail to fill and the [trigger is single-use](https://support.zerodha.com/category/trading-and-markets/charts-and-orders/gtt/articles/what-is-the-good-till-triggered-gtt-feature). No documented branch submits a basket or cancels another GTT. Separate CE and PE triggers could leave one side open. Keep §0 unchanged. A single-contract OCO cannot qualify a two-sided structure exit.

**PARTIAL · Local adapter.** `backend/broker_api/orders/models.py:280–330` accepts two triggers and two LIMIT orders for OCO. `backend/broker_api/orders/service.py:1090–1108,1123–1148` posts JSON through the writer. Verify encoding against the documented form examples before relying on it. The emergency close classifier selects active GTTs containing BUY orders for cancellation (`backend/execution/reduction/account_close_gtt.py:36–55`). It cannot be assumed to preserve a short buy-back.

### 3.6 Review conclusion

The strategic priority is dependable autonomous operation across both trading and investing. Extend the existing session and execution architecture, preserve its safety boundaries, and require measurable recovery and execution evidence before expanding unattended authority.


**Disposition of the §2 review.** The comparison informs the following implementation choices. The evidence and limitations in §3.2–3.5 apply.

| §2 topic and item numbers | Decision | Work |
|---|---|---|
| Gaps 1–3 | Extend existing sessions, add internal events and verify service boundaries. Defer inbound webhooks | A3, C, D |
| Gaps 4–7 | Prioritize practice, bounded replay and Python authoring. Defer a research suite and advanced analytics | E0–E5 |
| Gaps 8–11 | Use ntfy and authenticated app actions. Apply the owner’s scoped loss policy. Defer chat commands, public trading APIs and additional brokers | B1b, B3, E5 |
| Strengths 1–4 | Preserve governed execution, option staging, worker-independent exits and the kill switch. Test conflicting writers and restart | A1–A2, B1–B4, C3 |
| Strengths 5–8 | Preserve ownership records, isolated workers, point-in-time screening and practice controls. Recheck reductions for actual risk | A3, B4, E, F |
| Patterns to avoid 1–4 | Reject direct broker bypasses, secret inheritance, approval delays on protective action and single-process recovery assumptions | A, B, C |
| Patterns to avoid 5–8 | Keep one policy path, fill-gated legs, Kite scope and server-side monitoring | B, D, F |
| Reviewer questions 1–2 | At 81c2928, `mcp/go/internal/catalog/catalog.json` contains 81 distinct tool names. The reference lists 73. Catalog size does not establish exposure in any profile. Interval jobs exist. Verify service access and recovery independently | §3.2, A3, C3 |
| Reviewer questions 3–6 and 8 | Limit replay to verified data, keep internal triggers and apply §0b limits. Defer the wider integrations | §3.4, B3, D, E |
| Reviewer question 7 | Reproduce historical incidents in isolation. Earlier live evidence does not qualify new autonomous behavior | A1, H |

### 3.7 Trading workflow follow-up

The owner accepted all four additions within the existing phases. The comparison is based on static source review. Each capability still requires implementation evidence.

| Capability | Evidence and decision |
|---|---|
| Per-symbol quote fallback | **Prioritize.** OpenAlgo [subscribes run legs](https://github.com/marketcalls/openalgo/blob/0b2389884387a59529bd8e5aa03a13e45659af2b/services/strategy_module/engine.py#L477-L492) and [polls missing streams with backoff](https://github.com/marketcalls/openalgo/blob/0b2389884387a59529bd8e5aa03a13e45659af2b/services/strategy_module/tick_feed.py#L602-L749). Our worker quote service can query Kite on a cache miss (`backend/api/services/market_data.py:430–451,836–863`). The option protection loader returns a local hit before looking at Redis (`backend/app/background.py:201–209,243–244`). A stale local hit can therefore mask a newer Redis tick. The metric reader rejects stale observations (`backend/options/protection/live_metrics.py:162–193`). Verify this path first. |
| Indicator readiness | **D2a.** OpenAlgo's [Python backtest runner](https://github.com/marketcalls/openalgo-python-library/blob/09a2854dcd5c5499fd7970b27d81df2acfa5a317/openalgo/backtest/run.py#L122-L127) waits for declared indicator history. Our SDK distinguishes ready and confirmed values (`sdk/python/kite_algo_worker/indicators/live.py:168–207`). The helper can return short history after retries (`sdk/python/kite_algo_worker/helpers.py:124–142`). Apply readiness to declared inputs at runtime. |
| Stops after partial exits | **F1b examples.** OpenAlgo has [a ratcheting profit floor](https://github.com/marketcalls/openalgo/blob/0b2389884387a59529bd8e5aa03a13e45659af2b/services/risk/aggregate.py#L123-L140) and [moves remaining stops on a leg stop signal](https://github.com/marketcalls/openalgo/blob/0b2389884387a59529bd8e5aa03a13e45659af2b/services/strategy_module/engine.py#L2272-L2299). Our trailing state already tracks a peak minus giveback and checks the structure generation (`backend/options/protection/evaluator.py:79–118`). Specify what survives a resize. Changing a stop cannot guarantee the exit price. |
| Execution diagnostics | **A4 and E6.** OpenAlgo exposes [request round-trip time and processing overhead](https://github.com/marketcalls/openalgo/blob/0b2389884387a59529bd8e5aa03a13e45659af2b/database/latency_db.py#L74-L105). Kite-algo already computes slippage where reference prices exist (`backend/journaling/strategy_replay.py:459–482`) and displays it (`frontend-next/features/journal/components/performance-view.tsx:89–90`). Join timings to the existing run and fills. |

## 3b. Decisions from the second review


### Risk and autonomy

**1. [DEFERRED TO PILOT] When should the pilot budgets be set?**

Set actual amounts when authorizing the pilot. The following ₹1 lakh example is for isolated simulations only. Leave new live budgets unset during planning and development.

| Limit | Trading | Investing |
|---|---:|---:|
| Account capital allocation | ₹30,000 | ₹50,000 |
| Maximum allocation per setup | Shared budget for code options | ₹10,000 |
| Daily loss per setup | None for defined-risk options | Optional, unset |
| Concurrent active setups | 2 | 5 |
| Automatic liquidation on daily breach | Only intraday books with a configured stop | No |

- ₹1,500 is an illustrative threshold for testing opt-in account loss modes only. The default is Disabled.
- ₹20,000 unallocated cash buffer.
- For the first H1 proof only, propose one lot subject to shared funding, margin, defined-risk checks and explicit approval. Skip trades that exceed limits.

No amount is approved. Keep required budgets unset until the owner supplies them and block live increases without the applicable funding policy. Never silently enlarge them to accommodate a trade.

**1a. [RESOLVED] Should options require a maximum-lots setting?**

No. Strategy code controls quantities. Use B3b for funding checks and F1a for staged reductions. Q1b governs the funding policy.

**1b. [RESOLVED] Can one options setup use the remaining shared trading budget without a separate rupee allocation?**

Yes, first come, first served for newly authorized code options setups. Reserve entry and adjustment funds under B3b, protecting the investing budget, existing positions, pending orders and the cash buffer. One setup can then leave too little for another. Skip an unfunded entry and explain why. Preserve existing grant restrictions until explicitly reauthorized.

**2. [RESOLVED] Which loss measurement should trigger automatic intervention?**

Use §0b net daily P&L per setup when a limit is configured. B3a governs account-wide action independently.

Current strategy admission uses realized losses. The account calculation reads reconciled position MTM. Neither alone implements this complete policy (`daily_loss.py:444-513,520-543`).

**2.1. [RESOLVED] Can a hedged spread open with its full modeled loss accepted?**

Yes. For the example iron condor, evaluate the full ₹10,000 potential expiry loss. There is no ₹3,000 setup daily stop in this scenario. A strategy exit at ₹1,500, if declared, remains enforceable. Loss acceptance concerns this position, not account capital. It grants no live authority. See §0b and B3.

**3. [RESOLVED] Who decides whether a code strategy hedges?**

See §0 and §4.3 B4. The strategy chooses within its authorized policy. A setup requiring a finite worst-case bound must reject a target without that bound. A protective stop and a finite worst-case loss are separate facts. The defined-risk pilot is the first proof, not a product-wide restriction.

**4. [RESOLVED] Which option strategies receive automatic broker backup?**

Apply §0 automatically. Neutral or two-leg setups stay server-only even with a single price boundary. Show coverage before authorization. Deferring new GTT automation remains a planning recommendation. No extra SDK or setup fields. A known unsupported condition differs from an unexpected loss of promised coverage or an unknown broker outcome. B2 governs those incidents.

The current implementation is optional, defaults off and arms only after complete entry (`backup_stop.py:27-35,197-222`).

**5. [RESOLVED by §0] What should the default backup ATO trigger represent?**

Use the §0 structure-level index trigger and shorts-only buy-back basket. The app alone may release hedges after confirmed short closure. Unsupported cases stay alert-only. Intentional unhedged trading does not waive these rules.

The current implementation uses each short's own LTP at 3× entry VWAP (`backup_stop.py:68-85,179-195`). Kite supports cross-instrument alerts and linked baskets, although triggering cannot guarantee fills. [Zerodha ATO documentation](https://support.zerodha.com/category/trading-and-markets/alerts-and-nudges/kite-alerts/articles/what-is-alert-triggers-order-ato)

**6. [RESOLVED] Who controls automatic re-entry after a stop or target?**

The strategy controls re-entry under §0b. A new evaluation may act on a still-valid signal if the strategy permits. Replaying an earlier evaluation cannot create another order. Manual and emergency interventions remain separate.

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


## 4. Autonomous trading and investing delivery plan

**Release boundary at plan approval.** See §5 for current development and qualification evidence. §0 and §0b govern. §2 is comparative research. §3b records the decisions and a simulation example. No amount, live test or new trading authority follows from this plan. Keep existing setups, grants, positions, run IDs, protection and history intact. Introduce new behavior behind independent, default-off switches for each environment, setup, execution category and automation feature.

**First milestone.** In isolation, run one scheduled ETF target and one defined-risk index spread concurrently. Kill the decision worker after proposal acceptance, lose a broker reply and deliver a late fill while another setup owns the same contract. Recover the original decisions, keep server exits working and reconcile both books exactly. Do this before adding more triggers. It exercises both investing and trading, including the failure that makes an apparently successful restart dangerous.

### 4.1 Delivery order and responsibilities

| Phase | Depends on | Deliverable and exit gate |
|---|---|---|
| A | None | Reproducible safety baseline, isolated harness, access controls and incident evidence |
| B | A | One accountable writer path for contested exits, scoped risk policy, independent alerts and verified protection quotes during stream loss (B5) |
| C | A, B for integrated proof | Durable decisions, recovery and verified clocks. Pass first milestone |
| D | C | Streaming, interval and event SDK. Pass indicator readiness (D2a), latency and recovery tests |
| E | A for simulation, C for integration | Live-data practice, bounded session recording, optional replay, an auditable setup workflow and execution diagnostics (E6) |
| F | B, C, E and D for reactive setups | Index options and CNC/ETF investing in parallel, each gated independently. Verify declared stop changes after partial option exits (F1b) |
| G | F pilot review | Equity MIS, then financial futures, then MCX with separate evidence |
| H | Per category after its prerequisites | Practice qualification, owner-approved live proof, limited enablement and monitoring |

Codex owns backend, Go, SDK, schema, migrations, execution safety and integration tests. DeepSeek reads, inventories fixtures and prepares bounded examples, test data and documentation under review. Give it one file set, acceptance condition and command per task. Claude owns frontend, interaction tests, release coordination and rollback. Krishna controls money, authority and each live proof. Review every diff and rerun affected tests before merge. A person approving a proof does not grant authority for later proofs.

For each task record revision, owner, failing reproduction, changed surfaces, evidence and remaining risk in §5. Schema tasks ship additive Alembic and schema.sql changes together, with uniqueness constraints, restartable backfill, old-reader compatibility and upgrade/restart tests. Update the platform reference alongside changed behavior. Keep evidence append-only and redact secrets.

### 4.2 A — Establish a trustworthy baseline

- **A1 · Codex + DeepSeek.** Pin the checkout and separately identify the deployed revision at release. Reproduce duplicate close, delayed second leg, partial entry, owner exit racing protection and shared-symbol attribution with scripted broker replies. For each capture immutable IDs from setup, evaluation, job attempt, plan, request, step and write claim through order, trade, book and journal. Compare the historical reports with those traces. The CNC evidence in §3.2 warrants a separate lifecycle test. A prior fill cannot qualify a new autonomous category.
- **A1 · Quote freshness case for B5.** Seed a stale local tick and a newer valid Redis tick for one held option leg. Capture which observation reaches protection, then stall both sources. Record the baseline before adding fallback. Keep the broker simulated.
- **A2 · Codex.** Build a test-only clock, broker, feed and process fault controller with no live credentials or external order route. Support deterministic disconnects before send, after acceptance and before persistence. Record attempted side effects separately from fills. Start with proposal replay and contested exits. Keep existing no-send evidence distinct from an unknown response (`backend/broker_api/orders/writer.py:60–92`, `backend/strategies/proposals.py:494–526`).
- **A3 · Codex + Claude.** Verify every ingress from browser, worker, MCP, reverse proxy and internal service. Require authenticated audience, account scope, origin checks for browsers, least privilege for subscriptions and explicit denial of direct strategy writes. Test cross-owner, expired token, replay and direct-port attempts. Redact logs and deny child access to credentials, host files and unauthorized network destinations. Inventory credential rotation and restore procedures without printing secrets. Preserve loopback bindings and authenticated routes. Inspect effective deployment at release before making network claims.
- **A4 · Codex.** Instrument last market input, last decision, supervisor lease, strategy progress, writer queue, ingestion lag, oldest unknown, trigger, accepted order, partial fill and confirmed flat separately. Expose timestamps, affected scope, safe next action and independent protection health. Extend ntfy and watchdog coverage to each verified session plus outstanding exposure outside session. Optionally send a heartbeat to an external uptime monitor. Without one, report a full host outage on recovery. Drill host loss, stale health responses, notification failure and recovery. Deduplicate reminders by incident, emit escalation and resolution.

**Correction to §2 and the handoff.** At 81c2928 the browser `/ws` handler checks origin, login and scope before accept (`backend/api/routers/alerts_market_ws.py:68–92`). Compose binds Postgres, Redis and the Go port to loopback (`compose.yml:19,38,70`). Those facts do not establish end-to-end isolation. Check the separate Go handlers (`market-runtime/internal/service/http.go:16–68`) and deployed routes. The watchdog's readiness window is NSE-specific (`scripts/ops/watchdog.sh:34–45`).

### 4.3 B — Make exits and risk independent of strategy health

**B1 · Codex, contested orders.** Reuse the governed proposal → immutable plan → admission → reservation → approval or grant → dispatch → ingestion → attribution chain. Preserve grant expiry and revocation checks at dispatch and dependent release (`backend/strategies/execution_authorization.py:804–835`, `execution_requests.py:1142–1188,1766` in the same directory). Revalidate policy version, account, lane, market, price age and exposure immediately before an increase. On pause or revocation fence queued increases and reconcile anything already released. Continue authorized reductions.

Serialize competing intents on account, exchange, instrument and product with durable run ownership and a generation. Include partial fills, pending quantities, late trades, manual holdings and other runs in reconciliation. Bound any new reduction by both attributable residual and broker capacity after pending orders. With an unknown outcome retain the claim and reservation, query broker orders, trades and positions, then attribute once. Only proven unsent or terminal reconciled residuals permit another send. A timer cannot release an uncertain claim. Quarantine the smallest provably isolated scope, alert immediately and continue independent exits. Account close retains its distinct explicitly confirmed scope. Never silently turn a setup exit into account close.

**B1a · Codex, opposing option entries.** Before releasing any leg, atomically check and reserve directions for all legs in stable account, exchange, contract and product order. Include pending entries, partial fills and unresolved claims. Recheck at dispatch. If any leg would offset another setup’s exposure, skip the entire new structure and show the conflicting contract and setup. Never substitute a strike or product. Keep the reservation through reconciliation. Require a fresh decision after the conflict clears. Classify a proven buy-back of the requesting run’s own short as a reduction, subject to B1 and B2.

**B1b · Codex, manual Kite exit during an outage.** PARTIAL. Live option protection reads Kite positions and sizes each leg against remaining net exposure (`backend/api/services/protection_runtime.py:1935–1944,2055–2063`, `backend/options/protection/staged_exit.py:1308–1351,1610–1623,1692–1734`). The existing simulated-broker cases cover an external full close, a remaining hedge, a partial close and unavailable positions (`tests/integration/test_hosted_live_phase2b_protection_postgres.py:1448–1495,1560–1578`). They exercise protection evaluation. They do not establish complete reboot recovery. The pending-order calculation starts from run stage records (`staged_exit.py:1110–1141`). The cancellation test expects an order even on deletion failure with an alert (`test_hosted_live_phase2b_protection_postgres.py:1498–1500,1550–1557`). Change that expectation under B2 for unresolved overlapping liability.

On restart or reconnect, reconcile broker trades, working orders including manual ones, positions, holdings, ATO and GTT inventory before replaying any affected intent. Suppress a duplicate exit when flat. Resolve stale triggers and late orders independently. If several runs share a contract, net quantity alone cannot identify the closed run. Require attribution evidence or an audited owner resolution. Never invent a fill for the journal. Recheck the residual at handoff, keep independent protections running and prevent stale targets from reopening a manually closed position. A new entry requires its own authorized decision under the re-entry policy.

**Manual intervention · owner-approved 60-second window.** Codex owns reconciliation, deadline and exit. Claude shows affected legs, the deadline and both actions. DeepSeek supplies broker fixtures. Bind authority to close the affected run in advance. The current job stop distinguishes stopping from flattening (`backend/api/routers/strategies.py:3042–3059`). Protection evaluates the recorded run (`backend/api/services/protection_runtime.py:785–854`). These paths do not establish a durable grace period.

1. On detecting a discrepancy, fence new exposure for the affected setup and reconcile immediately. Distinguish manual fills from planned adjustments, working orders, broker action, ATO fills and delayed updates. Keep unrelated setups and independent exits running. Alert via ntfy with observed and remaining legs, proposed action and deadline. Do not depend on delivery or acknowledgement. Flag the changed basket and invalidate unsafe stale triggers.
2. **One deadline.** Atomically persist the incident and its deadline 60 seconds after first verified detection, including first detection after an outage. Send the immediate ntfy alert with the deadline and a link to the authenticated run. Give exposed shorts critical priority because [hedge loss can increase margin](https://support.zerodha.com/category/trading-and-markets/margins/margin-reporting-and-margin-penalty/articles/margin-shortfall-instances). Exposure alone does not shorten the countdown. Notification failure, further fills, repeat observations and restart never reset it. Keep reconciling. If flat, send nothing and resolve outstanding orders and alerts. An independently due stop or mandatory exit continues under the same single exit claim.
3. **Owner response (owner agreed).** Offer Exit now or I’ll handle it in Kite through the authenticated incident page. Opening or dismissing ntfy does not count as a reply. Exit now claims the same staged exit early. Explicit manual takeover suppresses only this incident’s timed close and keeps the incident visible, reconciled and monitored until resolved. Never disable separate protective exits. Serialize response and expiry against one durable incident ID. Reject late or stale takeover attempts once the app has claimed execution and show the actual order state.
4. **No response.** At expiry, including recovery after a missed deadline, claim one exit under B1/B2 unless already resolved or claimed. Refresh fills, positions, orders and alerts before each send. Close remaining shorts before releasing hedges. If ownership, order outcomes or broker state are uncertain, retain the exit obligation, escalate and keep reconciling. The deadline initiates an attempt and cannot guarantee a fill. Report verified flat or unresolved exposure. Keep the affected setup paused pending reconciliation. Never replay the old entry.

**Manual order race.** Reconcile immediately and again at handoff. The timer and the app's exit claim cannot exclude orders placed directly in Kite. [Kite regular order parameters](https://kite.trade/docs/connect/v3/orders/#regular-order-parameters) document no atomic “buy only if still short” condition. A manual BUY submitted between the final snapshot and the app's BUY can fill alongside it. Record this residual risk. Do not promise an unconditional duplicate-free outcome across independent writers.

- Announce who is handling the close and when automatic takeover starts. Reconcile all matching broker orders, including manual orders outside the run's stage records, trades, positions and any order-capable alerts. Deduplicate by broker ID and reserve only outstanding quantities. A working buy-back covering the short suppresses the app buy. With partial fills wait for reliable remaining quantities. Unknown sends, cancellation races or inconsistent evidence block overlapping orders and trigger urgent escalation. Never use timeout alone as proof of failure.
- Revalidate immediately before dispatch and reconcile again on updates and after submission. If independent orders reverse a position, freeze affected automation, page the owner, reconcile ownership and prevent a second automated close loop. Do not trade an unexplained excess position without authority. Preserve protection for separately verified exposure.

**B1c · Single-host deployment and recovery.** Keep strategies, protection, the broker writer, market data, storage and UI in one Compose deployment. Preserve independent processes so a strategy failure does not interrupt server exits. The existing restart policies are a starting point (`compose.yml:5,35,53,96,154`, `compose.supervisor.yml:18`). Document one setup and recovery procedure for a home server or VPS. Measure resource needs with D3 before publishing sizing guidance.

1. Prove a clean install, upgrade, process crash and host reboot on one machine without a second execution host. Preserve durable state, manually paused setups and the kill switch. Restore writer ownership, broker identity, working orders, fills, positions and alert inventory before releasing new exposure.
2. While the host is offline, local protection cannot act. Only independently operating broker orders and previously armed backups can execute automatically. Neutral and two-leg setups remain server-only. Show the limitation before launch and document manual broker intervention. After restart follow B1b, evaluate overdue exits before entries and surface gaps that cannot be reconstructed.
3. A local watchdog can report process failure while the host and notification path work. Test complete host loss with and without an optional independent monitor. Report downtime and remaining exposure on recovery. Do not assume an offline host can send an alert.

**B2 · Codex, ATO interlock.** §0 supersedes §3b Q5. The existing optional per-short path (`backend/options/protection/backup_stop.py:27–35,68–85,179–222,267–348`) is a migration input. **POSSIBLE BUG** — cancellation results are discarded before exit planning (`backend/api/services/protection_runtime.py:1943–1944`, `backend/options/protection/staged_exit.py:1605–1616`). Include repair, adapter and account close (`backend/api/services/option_run_repair.py:579–588`, `backend/strategies/live_adapter.py:2626–2630`, `backend/execution/reduction/account_close.py:523–536`).

1. Inventory legacy alerts by run and reconcile outstanding generations before enabling any new arm. Persist intent, unique correlation, trigger, expected legs and quantities before create. A lost create reply requires discovery and reconciliation before another create.
2. Implement one index condition per run with a basket of BUYs covering owned shorts only. Reject unsupported conditions, ambiguous ownership and size mismatches. Apply §0 exclusions before evaluating triggers. Count intended legs from the complete authorized structure. Never reclassify a partially filled or partly exited spread as a single-leg trade. Use server-only protection when direction is ambiguous or the trigger is two-sided. Leg-wise SL cannot override eligibility. Never substitute GTT for options.
3. All exit initiators, including roll, expiry, repair, manual exit and kill switch, acquire B1 ownership. Persist disarming, request cancellation and check trigger history **and** broker order/trade/position evidence. A delete response, missing alert or flat snapshot alone proves insufficient. If triggered, bind and ingest resulting orders including resting LIMITs, reject or partial outcomes. Wait for conclusive remaining liability before any overlapping buy. Escalate uncertainty with exact affected legs.
4. Recompute remaining owned shorts after every fill. Keep hedges until those shorts are confirmed closed and no conflicting order can reopen exposure. For an ongoing setup, replace coverage only after retiring the prior generation and verifying quantity and contract. During an active exit, resolve outstanding orders and finish the exit instead of re-arming. Check coverage after resize, roll, restart and expiry change. Keep reconciliation and cleanup active even with new arming switched off.
5. Require broker evidence of attribution and safe cancellation before order-capable rollout. Derive eligibility from the actual exit rule and current legs. A fixed index boundary with several short buy-backs may qualify. Never approximate an MTM rule, trailing condition or two-sided range by inventing a fixed price. Preview eligibility before the grant. Show “Server + Kite” only after broker read-back. Known unsupported cases follow §3b Q4. If expected coverage fails, notify immediately, block affected increases and preserve server exits. If alert state is uncertain, reconcile before another overlapping order. Test failures without orphaning a real alert. See [Kite alert API](https://kite.trade/docs/connect/v3/alerts/) and [order lifecycle](https://kite.trade/docs/connect/v3/orders/).

**B2 market protection · Codex.** Always send explicit `market_protection=-1` on every MARKET leg of an eligible ATO basket. The [Kite alerts example](https://kite.trade/docs/connect/v3/alerts/) supplies it explicitly. [Zerodha ATO guidance](https://support.zerodha.com/category/trading-and-markets/alerts-and-nudges/kite-alerts/articles/what-is-alert-triggers-order-ato) describes automatic price bands. Do not assume omitting the field is equivalent. This is a price bound on an order after trigger. It neither defines the stop signal nor guarantees a fill. Treat any resting LIMIT remainder as outstanding until terminal and reconciled. Keep this mechanism internal to the platform.

- **EXISTS** at 81c2928. The current ATO payload explicitly sets `-1` (`backend/options/protection/backup_stop.py:68–85`, `tests/options/test_backup_stop.py:170–178`). Ordinary MARKET and SL-M placement supplies a configurable fallback of `-1` for omitted values before both regular and autoslice submission (`backend/broker_api/orders/service.py:62–84,395–411`).
- **POSSIBLE BUG** from static review. [Kite orders](https://kite.trade/docs/connect/v3/orders/) documents `-1` or a custom positive percentage up to 100. Both the model and fallback parser accept zero. The modify model lacks a protection field (`backend/broker_api/orders/models.py:82–86,100–120`, `backend/broker_api/orders/service.py:733–746`). [Kite developer guidance](https://kite.trade/forum/discussion/15943/marketprotection-issue) requires protection when converting LIMIT to MARKET. Reproduce in isolation, reject invalid explicit values, verify fallback configuration, and ensure any supported conversion carries protection or is refused before send. Preserve intentional bounded LIMITs. Never convert a working remainder automatically.

**B2 acceptance contract · Full run exit after a structure trigger**

- Persist the exit obligation on the affected run at the first trigger evidence, even if all basket orders reject. Fence re-entry, adjustments and outstanding increases. Recover missed triggers after a disconnect by scanning broker evidence. Other runs remain independent. A paused strategy, revoked grant or offline child cannot erase an outstanding exit.
- Distinguish a confirmed absent backup, an armed basket, a trigger, outstanding broker orders, unknown outcome and verified completion. Persist the run generation, expected basket, broker IDs, fills and last verification. Before arming or replacing, read back the trigger and every leg, including contract, product, BUY side and exact quantity. Block an unsupported basket as a whole. Never split it silently, infer both index directions from one comparison or create competing alerts for the same liability.
- Reconcile each short independently. For example, after a CE buy-back fills and a PE buy-back rejects, retain both hedges, confirm no PE order remains and close only the verified PE residual through B1. If the PE order is still working, track it through terminal status and late fills before retry. An unknown match blocks overlapping sends, including during emergency close. Alert immediately with run, quantities, pending orders and next action. Never match by symbol alone.
- Only the app releases protective longs after all run shorts are proven closed. For an intentional unhedged structure, reconcile both shorts even when there are no hedges. Report completion only when every owned leg is flat, all broker activity is terminal and attributed, and no remaining alert or order can change exposure. Continue monitoring if only hedge positions remain.
- **Rollback gate.** Separate permission to arm from responsibility for existing alerts. Today the off switch skips cancellation (`backend/options/protection/backup_stop.py:295–298`) and the flag-off test expects no calls even with a leftover alert (`tests/options/test_backup_stop.py:122–140`). Split that test into no inventory and outstanding inventory cases. Keep discovery, protection, cleanup and incident reporting active for outstanding inventory across disable, restart and rollback. A stale or missing alert after an uncertain create must remain unresolved until verified.
- **Claude** shows server exit health and broker coverage separately in the run drawer and ntfy incident. Show last verified time, working orders, unmatched fills, remaining shorts and hedges. Never show a trigger as a completed trade. A host outage can leave residual exposure until recovery. No broker-side fill guarantee is assumed.

**B3 · Codex, capital and loss.** Add a versioned policy binding each setup to a trading or investing budget, account, grant, deployment version, allowed products, individual allocation or explicit shared funding under B3b, simultaneous exposure, optional daily loss limit and allowed actions. Record cash buffer, open-order commitments, margin, fees, lot and worst-case exposure. Use atomic reservations across setup, category and account in a consistent lock order. Race two individually affordable proposals that jointly exceed the cap. Refuse missing mandatory values, stale evidence or insufficient headroom, including at dependent release. Never resize upward to fit a lot.

- Preserve the existing optional field (`frontend-next/features/strategies/components/hosted-limits-fields.tsx:22–47`, `backend/api/schemas/strategies.py:649`, `backend/strategies/execution_authorization.py:204–218`, `backend/strategies/admission.py:1241–1277`). Distinguish a verified unset amount from zero, failed reads and stale policy. Never clear a saved limit on a partial edit or bypass a latched breach by clearing the field. Show the effective policy before grant. Claude should describe blocking new exposure and closing affected intraday positions, including buying back shorts.
- **Q2.1 option interaction.** Today the operator policy maps a configured daily budget to a structure loss ceiling for options (`backend/strategies/risk_policy.py:258–261`, `backend/strategies/admission.py:426,638–676`). A known worst-case loss above the effective ceiling is refused. Unknown loss follows a separate branch. Preserve existing constraints during migration. For new §0b defined-risk setups, omit the daily stop and its derived ceiling. Do not drop independently declared constraints. Require explicit reauthorization to change an existing grant.
- **Bounded exposure.** Codex verifies the complete intended structure before entry and reconciles actual fills, premiums, sizes, expiries and coverage after each leg or adjustment. The [iron condor expiry payoff](https://www.optionseducation.org/strategies/all-strategies/short-condor) assumes the structure is intact. Show the modeled expiry loss and costs separately in Claude’s preview. The calculation in `backend/strategies/risk_policy.py:531–580` uses reference premiums and returns the same missing value for unreadable inputs and unbounded calls. Verify hedge coverage independently. Do not classify an uncovered put as hedged merely because its payoff has a finite bound. Refuse unverified increases, retain protection and repair partial entries under B1/B4. Keep reporting daily net P&L across runs, including re-entries.
- Agreed Q2 calculation — opening holdings marked at adjusted previous close, current marked value minus opening value plus sales minus purchases minus charges, with product multipliers, cash flows and corporate actions normalized once. Reconcile per-setup totals plus manual/unassigned to the broker account. Include open losses and conservatively accrue missing fees. Prevent duplicate marks or double counting realized P&L. Exercise overnight gaps, missing prices, stale reconciliation and late fee revisions. Compare against `backend/strategies/daily_loss.py:444–513,520–576`, `admission.py:1241–1300` and `backend/journaling/strategy_pnl.py:18–67` in shadow mode.
- Run the monitor on fills, marks and an independent timer even with zero strategy proposals. Only when a setup limit is configured and reached or exceeded, persist a breach latch, fence affected increases, reconcile working entries and reduce affected intraday books via B1. Apply this automatic response only to a setup breaching its own limit. Keep category capital budgets separate from loss enforcement. Do not infer a category-wide stop from a setup breach. Preserve long-term holdings unless explicitly authorized. Preserve protective hedges. Report residuals until resolved. Reset only at a verified new risk day after reconciliation. Emergency stops require explicit release.
- Re-entry after a stop or target requires a distinct post-close decision. Confirm the prior run is flat, its fills attributed and outstanding orders and backup triggers resolved. Persist strategy-defined cooldown and count state through restarts. Atomically deduplicate competing attempts, recheck grants, capacity and risk, and bind the new trade to a new run. Block while a breach, emergency stop or unresolved outcome is active. Never generate a re-entry solely from an exit receipt.

**B3a · Codex and Claude, account-wide loss modes.** Keep the setting at account scope. Creating or editing a setup must never reset it. Use a shared mode-aware decision for admission, dispatch and status. Show the current mode, threshold, P&L freshness and exact effect in Settings. Audit changes and prevent an old client from silently switching modes.

- Disabled requires no threshold and triggers no account-loss action. Continue reporting account P&L independently.
- Alert only requires a threshold. Notify on breach or missing evidence and recovery. Never pass an alert-only threshold into the blocking admission gate.
- Automatic intervention requires a threshold. Preserve the existing response for configured caps. Block new live exposure at the threshold or when account P&L is unavailable. Continue reductions and protection. Keep the owner kill switch separate.
- Migration must preserve the amount and enforcement of existing configured caps. Map a verified absent cap to Disabled. Never treat a settings read failure as an intentional disable. Check settings persistence, live evidence, admission and readiness together (`backend/platform/settings.py:178–219`, `backend/strategies/daily_loss.py:617–630`, `backend/strategies/admission.py:1278–1307`, `backend/platform/status.py:297–316`).

**B3b · Codex, options sizing and margin. Claude owns the preview. DeepSeek supplies fixtures.** Keep sizing in the strategy. Apply funding checks independently of the requested number of lots.

- **Shared funding under Q1b.** Bind the account, trading budget and policy version to the options grant. Never infer shared access from a missing allocation. Update grant validation, admission, reservations and dispatch together. Claude shows the funding source and available amount. Allow no implicit migration of existing grants. Keep investing allocations, other product rules and builder restrictions intact.
- **Reservation order.** Serialize competing claims at the shared budget. Recheck funds under the lock. Record the first successful reservation against its decision ID and return that result on duplicate delivery. Reconcile fills and open orders before releasing or reusing capacity, including after restart. Skip an unfunded entry without queuing a stale retry. Keep exits and repair active.
- **Current behavior.** The grant and increasing live admission require allocation (`backend/strategies/execution_authorization.py:204–218`, `admission.py:1045–1069`). Admission values the projected book using absolute quantity times price plus pending commitments (`financing.py:238,351–364`, `admission.py:1210–1239`). The option margin reader uses basket final totals and checks overlap on qualifying rolls (`plan_pipeline.py:249–353`). The separate margin ceiling check is conditional (`admission.py:705–732`). Trace the amount actually reserved (`plan_pipeline.py:577–608`, `reservations.py:343–418`). A recorded quote alone does not prove adequate funding.
- **Funding.** Use fresh [Kite basket estimates](https://kite.trade/docs/connect/v3/margins/) for the intended order sequence. Distinguish [funds needed to enter from final blocked margin](https://support.zerodha.com/category/trading-and-markets/charts-and-orders/basket-order/articles/final-margin-calculated-in-options-basket-orders). Verify incremental cash, premium and margin needs at each executable stage, including adjustment overlap. Reserve the peak incremental requirement atomically against free trading funds and account capacity, counting each existing hold once. Protect investing funds. Never depend on another setup retaining its hedge. Recheck after fills and before dependent increases. If funding is stale, ambiguous or insufficient, skip the increase and manage any partial exposure. Preserve exits.
- Show exact leg quantities, lot sizes, hedge ratios and estimated funds at preview. Account for partial fills, overlapping adjustments and pending orders. Never infer a lot count from an allocation or silently resize to fit. Preserve current authorization and one-off builder rules.

**B4 · Codex, preserve strategy intent across all execution paths.** Deliver before F/G qualification. DeepSeek inventories fixtures and Claude shows the requested target, authorized scope, effective constraints and any refusal in preview and run details. Apply the same policy evaluation to replay, practice and live with explicit differences for live-only constraints.

| Boundary | Verified baseline at 81c2928 | Required work |
|---|---|---|
| Proposal and grant | EXISTS. Submission checks worker, attempt, session and evaluation. Grant validation checks expiry, version, source and policy hash (`backend/api/routers/worker_proposals.py:320–389`, `backend/strategies/execution_authorization.py:161–189,814–840`) | Trace requested target → frozen plan → authorized version → actual fills. Recheck dependent releases, including revocation mid-plan. A strategy cannot extend its own permission through a payload. No routine per-trade prompts inside a valid grant |
| Equity, investing and futures | EXISTS. Product selects the MIS path. Portfolio buys have funding dependencies. The futures roll closes the old contract after confirmed replacement (`backend/strategies/live_sequence.py:434–449,472–487,615–637,1031–1073`, `backend/strategies/live_adapter.py:2265–2293`) | Keep strategy-selected targets, portfolio membership, cash goals and roll intent. Show deterministic rounding and actual residuals. Refuse infeasible targets or unsupported live plan kinds. Never invent a substitute instrument, roll, conversion or discretionary sale |
| Ready-made options | EXISTS. Builder checks covered exposure and one lot. Backend admission also checks live entry plans with recognized ready-made structure IDs (`backend/api/routers/strategy_ideas.py:244–251`, `backend/strategies/admission.py:436–448`, `examples/hosted_platform/options_ready_made.py:93–100,141–145`) | Preserve the builder restrictions. Explicitly distinguish trusted setup origin from the economic shape of a trade. Verify code and builder paths with identical legs. A name or caller-supplied label must never confer authority |
| Code options | PARTIAL. The general gate reads the pinned version and checks effective policy, uncovered quantity and protective rules. A test specifies that a stopped short straddle can pass general admission with the permission flag unset (`backend/strategies/admission.py:347–385,449–465,605–674`, `tests/strategies/test_admission.py:1720–1751`). This is not end-to-end live evidence | Preview intentional uncovered exposure in the setup authorization. Record its allowed scope in the versioned grant and the intended legs in the frozen decision. Require both to agree. Never infer intent from a missing fill or silently widen an existing grant. Show an unbounded or unknown result explicitly. Prove stop availability, limits and recovery independently |
| Execution and recovery | EXISTS. Dependent shorts require proven hedge fills and staged exits withhold hedge release. Recovery examines interrupted entries (`backend/strategies/live_sequence.py:864–883,1075–1083`, `backend/strategies/live_service.py:1169–1232`, `backend/api/services/runtime_recovery.py:450–486`) | Check each intermediate state against approved coverage. A partial or failed hedge must withhold the dependent short even if the setup sometimes trades unhedged. Reconcile residuals and let server protection continue through worker loss |

**POSSIBLE BUG to reproduce before changing behavior.** Selling only a long hedge reduces its quantity but can raise risk on the remaining short. Financing classifies increases by instrument quantity (`backend/strategies/financing.py:102–108,368–396`). Admission calls the risk gate only for increases (`backend/strategies/admission.py:1310–1318`). The adjustment check honors a structure-wide naked declaration (`backend/options/execution/plan_binding.py:773–798,1284–1295`). Trace a hedge-only reduction with and without that declaration through binding, admission, release and writer in isolation. Record where it stops. Require renewed policy checks whenever residual uncovered quantity grows. Preserve the ability to buy back a short. Do not infer a live bypass from static review.

**B5 · Protection price fallback, Codex.** Reproduce stale local cache with newer Redis data in A1. Prefer the freshest verified observation. If both feeds fail for an exposed instrument, batch [Kite quote snapshots](https://kite.trade/docs/connect/v3/market-quotes/) through a shared [rate limiter](https://kite.trade/docs/connect/v3/exceptions/). Prioritize protection and back off on throttling. Validate contract, exchange and trade times, metric requirements and cross-leg time skew. A recent HTTP response alone cannot establish a fresh trade. Ignore late snapshots after stream recovery. Show source and age per affected leg. Continue only exits whose inputs are proven. Keep independent time exits active. Never synthesize missing ticks, Greeks, crossings or trailing peaks. Block decisions requiring lost history until rebuilt. This cannot cover a host or broker outage.

### 4.4 C — One durable decision per logical trigger

**C1 · Codex, clocks.** Extend finite scheduled jobs for isolated decisions. Keep session children warm for repeated decisions. Use one exchange/date resolver for preview, lookback, job creation, worker boundaries, admission, risk-day rollover, exits and watchdog. Intervals use verified windows while session lookback reuses today's window (`backend/strategies/scheduling.py:183–194,429–457,1550–1565`, `market_session.py:143–169`). Test special opens, shortened days, holidays, monthly boundaries, exchange-specific breaks and MCX seasonal hours. Store UTC instants, exchange-local dates and calendar version. Unknown calendar blocks increases and alerts. Keep exit obligations active through closure and reconcile at the first executable window.

**C2 · Codex, decision ledger.** The SDK counter starts at zero (`sdk/python/kite_algo_worker/hosted.py:30–42`). Preserve the accepted session ID grammar (`backend/api/routers/worker_proposals.py:252–302`). Add a backend-owned logical occurrence independent of process attempt. Scope by owner, environment, setup and immutable schedule occurrence. Bind the active version at claim so a deployment cannot recreate an already-consumed slot.

1. Under a lease epoch and revision check, claim a unique trigger key and reserve its sequence. Persist input snapshot reference, source watermark, deterministic time and state-before revision. A retry loads that row. A stale child cannot advance it.
2. Compute using bounded, schema-versioned state. Commit next state, cursor, decision hash and exact proposal payload or explicit no-op with a durable delivery record atomically. Expose pending execution separately from filled state. A failed computation leaves the cursor unchanged.
3. Deliver via the existing proposal service using the original authority binding and evaluation ID. Recover a lost acknowledgement by lookup and identical retry. A changed payload or missing binding blocks delivery. Never forge a replacement session nonce. Route fills back through unique broker trade events. Serialize evaluation per setup and checkpoint market batches only behind a contiguous committed cursor. Benchmark batch sizes against D3.
4. Crash at every boundary, race two runners and replay prior epochs. Assert one logical effect, contiguous state, no new run for recovery and no duplicate journal trade. Validate state upgrade on a copy. An incompatible deployment pauses pending explicit migration or rollback.

**C3 · Codex, recovery.** A default 120 s lease plus 150 s orphan grace can exceed the target (`compose.supervisor.yml:32–34`, `backend/broker_api/orders/writer.py:30`, `backend/api/services/kill_switch.py:79`, `hosted_lifecycle.py:987–990,1021–1032`). Add periodic recovery independent of active siblings (`backend/strategies/supervisor.py:454,797–822,956–960,1009–1038`). Keep conservative orphan handling for an unproven death. Fast replacement requires verified process death or equivalent hard isolation, revoked prior authority, checked claims, reconciled exposure and a new fenced epoch. Never shorten broker uncertainty windows to meet a latency goal.

- Track worker liveness and actual progress separately. Detect stall with expected cadence and independent feed health. Proposed three restarts with 1/3/7 s backoff per rolling 15 minutes, then quarantine and page. Persist attempts, pause and kill state across reboot. A deliberate stop never restarts.
- After dependency restoration target detection ≤10 s, fencing and reconciliation ≤30 s, relaunch and first healthy evaluation readiness ≤20 s. Measure end to end from injected restoration, including detection. Unresolved authority, stale evidence, exhausted retries or unavailable broker require a visible blocked reason within 60 s. Count these separately and fail any otherwise recoverable case that misses 60 s.
- Token recovery uses a 120 s retry interval and three-failure cap (`backend/broker_api/session/token_recovery.py:32–33,100,148–174`). Preserve single-flight and account verification. Add a verified restoration wakeup and rebind market/order streams, resubscribe, refresh open orders, trades, holdings, margins and marks before release. Measure time without credentials separately. Page on invalid login, identity mismatch or required manual authentication. Never report protection as executable during a broker outage.
- After downtime process fills and protection obligations first. Skip stale trading signals, evaluate current conditions once and require a new authorized decision for entry. Strategy code determines whether a signal must reset. Permit at most one investing catch-up per original period within an explicit window. Preserve monthly contribution identity when holiday shifts cross a month. Record every skip, catch-up and reason.

### 4.5 D — Cadence, data and performance

**D1 · Codex.** Add versioned setup triggers with preview, timezone, session bounds, data subscriptions, freshness limit, backlog limit and missed-slot policy. Python SDK supplies read-only inputs, durable state, callbacks and governed proposal helpers. Keep a compatibility adapter for finite strategies. One primary trigger per setup can consume auxiliary data and execution feedback. Feedback alone must never recursively submit orders.

| Trigger | Stable source identity | Required behavior |
|---|---|---|
| Every received tick | Feed epoch, shard, sequence and instrument | Preserve observed order and detect gaps. Never silently coalesce |
| Sampled tick | Instrument and sample boundary | Latest fresh value with sample age and skipped count |
| Seconds and N minutes | Exchange open plus slot number | Absolute boundaries without drift, explicitly choose closed bar or latest quote |
| Session | Exchange date, window and decision sequence | Open/close offsets, resume in window, stop entries at cutoff |
| Daily, weekly, monthly | Setup and intended trading date or period | Preview holiday shift or skip, enforce one contribution per period |
| Internal event | Producer and durable event ID or revision | Price crossing, indicator bar close, screener membership change, fill and position delta. Dedupe, order and suppress feedback loops |

**D2 · Codex.** Sequence at Go ingress before publication. Current publisher sets latest and publishes (`market-runtime/internal/service/service.go:288–315`, `redis.go:41–54`). Add bounded replayable partitions with explicit retention, epoch changes, consumer cursors and gap signals. Isolate strategy queues from protection delivery. On overflow pause increases, signal the gap, rebuild indicators from verified history or warm up again. Replayed inputs reconstruct state without placing stale trades. Track disconnects even when upstream sequence is unavailable. Every-tick scope begins at platform receipt. Persist internal events with producer changes and consume idempotently across restart.

**D2a · Indicator readiness, Codex.** Let strategy code declare lookbacks, symbols, intervals and whether it consumes completed bars. At startup and after gaps verify each required series and indicator before dependent decisions. Show progress and the missing input. Never replay a missed crossover as a fresh entry. Preserve independent exit processing.

**D3 · Codex + DeepSeek fixtures.** Size from measured CPU, memory, feed rates, DB writes and queue lag. Defaults include three children and 3,600 CPU seconds per child (`compose.supervisor.yml:32`, `backend/strategies/supervisor_process.py:202`). Reserve finite-job capacity, protection CPU, connections and priority for reductions. Reject over-capacity activation visibly. Soak a full longest supported session with five streaming, five interval, five event and five scheduled setups, then replay a recorded peak at 2× for ten minutes. Publish input rate, machine, strategy workload, p50/p95/p99/max, dropped/blocked counts and recovery times. Proposed lightweight received-tick to committed decision p95 ≤250 ms, p99 ≤1 s. Measure dispatch, broker acceptance and fills separately. Require zero silent gaps, zero missed protection deadlines and no more than 10% regression in protection p99 against the isolated baseline. Overload must shed strategy work first.

### 4.6 E — Test and operate the same strategy

**Delivery order.** Build E2 practice with E0 recording first. Use E1 for optional user replay and required repeatable engineering tests. Keep §4.9 proof requirements independent of historical data availability.

- **E0 · Codex recording, DeepSeek fixtures, Claude coverage preview.** Record only the inputs a running setup observes, including instrument selection snapshots, dated contract identities, underlying and leg quotes, available depth, events, decisions and simulated outcomes. Track source, timestamps, gaps, version and checksums. Set per-host disk and retention limits. Isolate the recorder from protection. On overflow flag incomplete replay coverage and alert. Preserve mandatory execution and audit records independently.
- **Replay example.** At 09:30 IST evaluate a NIFTY entry from inputs available by then. Resolve the historical expiry, ATM and wings using that day's catalog. Freeze the exact contracts and simulate execution from subsequent observations with separate leg timestamps, fees and slippage. Reprice the same legs through exit or an explicit adjustment. Never reselect ATM just because spot moved. Reject unsupported intrabar sequencing or report conservative bounds. If premiums are missing, offer a clearly labeled signal-only replay without option returns. Report skipped dates and coverage before showing any performance metrics.
- **E1 · Codex.** Inject clock, data, state, portfolio and execution adapters around one strategy entry point. Replay recorded inputs or available verified bars, including daily investing data. Respect dated calendars, contract mappings, corporate actions and publication times. Reject future data, ambiguous tokens, unsupported resolutions and unrecorded inputs. A changed strategy requesting a missing strike cannot reuse a different premium. Keep continuous daily futures data separate from tradable contract prices. A bar replay cannot certify tick ordering.
- **E1 acceptance.** Reuse the identical strategy source hash in historical replay, live-data practice and the isolated live-adapter harness. Keep the environment bound to each setup and its authorization. Refuse unsupported data or products before launch. Exercise an intraday signal, multi-leg adjustment and periodic CNC rebalance. Compare decisions on identical inputs and explain execution differences separately.
- **E2 · Codex.** Extend practice around `backend/paper_runtime/service.py:81–87,200–259,339–363`. Model spreads, fees, slippage, latency, liquidity, resting limits, partial and rejected legs, margin changes, settlement and delivery restrictions. Support seeded failure scripts and conservative treatment of ambiguous intrabar stop/target ordering. Replay identical inputs twice and compare evaluation hashes, proposed targets, costs, exposure and journal. Explain differences between practice and shadow data. No live credentials, live reservations or broker writes in replay.
- **E3 · DeepSeek examples, Codex review.** Supply runnable practice recipes for opening-range breakout, interval VWAP, conditional hedged spread with staged profit taking (F1a), monthly ETF allocation and event-driven rebalance. Include state recovery, no-op, rejection and exit examples. Show prerequisites and expected trace. Document how to migrate an existing daily script without changing its setup identity.
- **E4 · Claude after Codex contracts.** Retain Strategy → Setup → Run and the 17 Dec mock's compact list, setup detail, run drawer and journal. Flow through choose idea → edit Python → validate data and permissions → configure trigger, limits and exits → preview next occurrences → optional replay → practice → review exact grant → activate. Show code/config diff and require new authorization on material changes. One-off builder entries remain single use.
- **E5 · Claude.** Show mode, next evaluation, last fresh tick, heartbeat, last decision, blocked reason, exposure, coverage and pending action with timestamps. Distinguish paused decisions, protected exposure, triggered exit, accepted order and verified flat. Link logs and incident evidence to the run. Separate Pause, Resume, revoke, Exit now and account kill with explicit scope. ntfy opens authenticated details only. For B1b show both actions, the remaining time and who is handling the exit. Confirm a takeover only after the server accepts it. Test that an owner can locate a silent worker, identify uncovered legs and pause one setup without disrupting another, on phone and desktop.

**E6 · Run diagnostics, Codex and Claude.** Join input, decision, queue, broker send, acknowledgement, first and last fill timestamps to the existing run view. Show price at decision and actual fill average per leg with slippage coverage. Keep broker acknowledgement separate from execution. Mark missing evidence unknown. Reuse the journal and redact credentials.

### 4.7 F and G — Execution categories

| ID and owner | Build and verify | Refusal or recovery behavior |
|---|---|---|
| F1 Codex · index options | Bind contracts, lot, expiry, intended coverage, margin and loss classification to the grant and plan. Apply B4 to covered and deliberately uncovered targets. Verify intermediate exposure for hedge-first entry, adjustment, roll and resize. Refresh admissible price before each immediate leg within authorized limits. Enforce independent index, premium, trailing, time, loss and expiry rules | Abort stale entry, reconcile partial legs, maintain protection on residuals. Release old hedges only after short closure or proven replacement coverage. Keep one-off expiry independent of a schedule (`backend/options/protection/expiry_policy.py:76`). B2 governs backup |
| F2 Codex · equity CNC and ETF | Schedule accumulation with cash reserve and period dedupe. Compare attributed inventory with broker holdings, unsettled, pledged, used, authorized quantity and date before a sale (`backend/broker_api/account/portfolio_snapshot.py:24–29`, `backend/execution/reduction/positions.py:90`). Check any conflicting resting orders or stock GTT | Missing sell authority prompts the owner and blocks dependent transactions. Never bypass eDIS/TPIN. Mark the setup assisted until an unattended, broker-permitted path is proven. Do not infer delivery availability from a position alone |
| F3 Codex · portfolio | Freeze dated fundamental screen, eligibility, rank, weights, cash target, rounding, turnover bounds and explicit exclusions. Preview omitted symbols and zero targets. Rebalance on schedule or durable event. Reuse staged funding (`backend/strategies/live_sequence.py:472–487,1085–1102`) | Recheck usable cash and remaining targets after actual fills. Never spend anticipated proceeds. Stop dependent buys on uncertain sales. Reconcile dividends, splits, bonuses, symbol changes, fractional residuals and manual inventory with journal before resuming |
| G1 Codex · equity MIS | Allow same-stock CNC holdings under Q2b. Size the buy-back from the remaining attributable MIS short. Set last entry and independent square-off from verified session hours. Race partial fills and manual reduction between position read and writer. Exercise the attributed size guard (`backend/strategies/mis_squareoff.py:158–177`) | No position reversal or automatic delivery conversion. Escalate remaining exposure before cutoff. Record broker-initiated square-off exactly once. If the buy-back fails, alert and reconcile any [settlement debit](https://support.zerodha.com/category/trading-and-markets/trading-faqs/general/articles/what-is-short-delivery-and-what-are-its-consequences) against holdings before relying on that inventory again |
| G2 Codex · financial futures | Verify contract selection, multiplier, lot, margin buffer, basis, expiry cutoff and peak exposure across roll. Test missing next contract, partial acquisition and margin shock | Refuse roll outside budget. Keep an explicit old-contract close deadline and independent residual protection |
| G3 Codex · MCX | Prove calendar, seasonal close, night monitoring, contract-specific delivery/tender deadlines and safe exit buffer. Require separate product authorization | Alert-only backup per §0. Block entry without verified schedule or approved risk policy. No physical-delivery exposure in the pilot |

**F1a · Strategy-controlled partial exits.** Codex owns execution and protection. DeepSeek supplies the practice example and failure fixtures. Claude shows requested, filled and remaining lots, active protection and the next trigger when declared.

- **Existing capability.** Dynamic example `examples/hosted_platform/options_dynamic_straddle.py:398–414,899–936` submits a target against an existing run. Compiler `backend/strategies/compiler/option_structure.py:213–228,313–352,435` binds the run, observed generation and whole units. Execution computes the difference from the owned position (`backend/strategies/execution.py:1732–1762`). Paper test `tests/strategies/test_execution.py:2839–2876` covers two units down to one. Live sequencing `backend/strategies/live_sequence.py:923–935` orders short reduction before hedge release. This does not establish a live three-stage proof. Recognized ready-made live entries have a one-lot gate (`backend/strategies/admission.py:436–448`).
- **Recipe.** Open three units. At the first trigger request two remaining with `phase=adjust`. After confirmation, read the new generation and request one remaining at the next trigger. Use `phase=exit` for the final close. Persist trigger identity and completion with reconciled quantities. A repeat signal cannot sell another lot. If prices jump across targets, apply the strategy’s declared precedence. Never restore an earlier, larger target from stale state.
- **Protection.** Discretionary adjustments require an evaluation. Any promised worker-independent trigger needs a durable server rule and independent proof. Retain server stops on actual residual exposure throughout. A full protective exit supersedes further adjustments and accounts for in-flight fills. Reconcile or retire any eligible backup before a resize can leave it oversized. For a proportional spread reduction verify each matching short buy-back before releasing only its covered hedge quantity. Preserve the full-exit ordering in §0. Reproduce asymmetric partial fills and multiple hedges sharing an expiry. Check quantity and leg identity beyond the symbol membership test in `backend/strategies/live_service.py:1230–1279` and the fallback matching in `backend/options/protection/exit_builder.py:195–219` before live qualification.

**F1b · Protection recipes, DeepSeek fixtures and Codex verification.** Give strategy authors optional examples for raising a stop to entry on the remaining lots after a confirmed scale-out and locking a floor on realized plus open run P&L. Use existing trailing rules when equivalent. Specify the floor, reference fills and treatment of costs. Bind the replacement rule to the confirmed residual and generation. Preserve independent protection during handoff. Never move a stop on order submission alone or change stops without a declared strategy rule. No extra setup switches.

### 4.8 Verification matrix

**Run the Cartesian product.** Rows are every received tick, sampled tick, seconds, N minutes, session, daily, weekly, monthly, price, indicator, screener, fill and position. For each of these 13 rows run all 12 faults below with a scripted broker and real disposable persistence, for 156 minimum cases per applicable execution category. Use virtual time for long periods. If a product cannot support a combination, test explicit refusal and document it separately. Include a clean control for each row.

| Fault | Injection and required result |
|---|---|
| 01 Child crash | Before checkpoint and after commit before acknowledgement. Recover the same cursor and effect |
| 02 Runner loss | Immediately after renewal with busy siblings. Old epoch rejected and no second active child |
| 03 App restart | During dispatch and mid-exit. Reconstruct claims and continue remaining stages |
| 04 Host reboot | Lose process state. Restore from durable evidence, preserve pauses, reconcile before resuming and report the outage on recovery |
| 05 Network loss | Disconnect feed and broker separately. Reconcile before any fresh increase |
| 06 Feed fault | Gap, duplicates, reorder, stale quotes and queue overflow. Detect and rebuild or block |
| 07 Token loss | Expiry, login failure, wrong account and restoration. Single recovery, verified subscriptions |
| 08 Stall | Healthy process with no progress and resource exhaustion. Bounded restart or quarantine |
| 09 Ambiguous submission | Lost acknowledgement after broker accepts, delayed visibility, duplicate updates. No blind resend |
| 10 Partial fill | Rejection after partial execution and late fill after cancel. Preserve ownership and residual protection |
| 11 Storage outage | Lose DB or Redis during checkpoint and restore. No cursor skip, no unrecorded dispatch |
| 12 Concurrent action | Race user pause, grant revoke, exit, daily breach or kill against worker. Fence increases and converge on one reduction |

**Oracle for every case.** Record injected timeline and restoration, decision key, old and new epoch, state hashes, observed sends, broker IDs, fills, pending claims, quantities per owner, charges, journal, protection state and alert delivery. Assert zero duplicate effects, lost committed state, unauthorized increases, unexplained positions and attribution differences. During a worker outage independently fire a due exit. If broker access is unavailable require a durable outstanding obligation, visible degraded coverage and renewed reconciliation on restoration. End with verified flat or exact intended holdings. Unresolved cases fail qualification even when quarantine was correct.


**Required cases for §3.7.** Exercise the following with controlled clocks and a scripted broker.

| Case | Injection | Required result |
|---|---|---|
| B5 | One leg stalls, Redis is newer, then both caches stall. Simulate fresh, stale, missing and throttled REST data and a delayed response after WebSocket recovery | Only valid inputs can trigger an exit. No duplicate exit, mixed stale basket, fabricated tick or late overwrite. Show degraded coverage |
| D2a | Restart a closed-bar strategy with 49 of 50 bars, an unfinished bar and duplicate history | Wait for 50 distinct completed bars and ready indicators. Match uninterrupted decisions on identical inputs. Keep protection active |
| F1b | First reduction rejected, then partially filled, then confirmed. Restart and resize again | Apply the declared stop transition once to verified residuals. No duplicated realized profit, silently dropped floor or unprotected transition |
| E6 | Immediate ACK, delayed partial fills, missing benchmark price | Distinguish writer, broker and fill delays. Report incomplete slippage coverage without inventing a zero |

**Additional mandatory intersections**

| Scope | Adversarial case | Pass condition |
|---|---|---|
| CNC + MIS | Hold 100 CNC, short 30 MIS. Simulate normal cover, partial fill with broker square-off, and failed cover at upper circuit | Normal cover leaves 100 CNC and zero MIS. Never double-cover or issue a CNC sale. On failure, alert, track the residual and reconcile any delivery debit without recording a strategy sale |
| Practice without history | Start a new options setup with live quotes and no archive. Exhaust the recording budget, then replay a variant requesting a missing strike | Practice starts with valid current inputs. Recording gaps are visible. Protection and audit continue. No fabricated trades or returns for the missing strike |
| Historical coverage | Reused token, changed lot size, holiday expiry, missing hedge bars, shifted ATM, two exits in one minute, futures rollover gap | Use only dated contracts and known inputs. No invented premiums, fill at an already observed close, silent date exclusion or tick claims from bars. No option P&L for signal-only replay |
| Standing grant and proof separation | Run an approved simulation of one bounded proof, then try another operation outside its scope. Separately restart an autonomous setup, cross a trading day and restore its broker session. Change the version, source hash or policy, expire or revoke the grant | No authority carries over from a proof. A valid matching standing grant requires no daily or per-trade prompts. Deny new exposure when authority changes. Continue authorized exits. Broker login alone cannot restore a revoked grant (`backend/strategies/execution_authorization.py:811–844`) |
| Strategy intent | Replay the same proposal under matching, revoked and narrower grants across CNC, target weights, MIS, futures and options | Only permitted actions proceed. Compare requested and realized quantities, audit rounding, preserve independent protection and never substitute a different trade |
| Option intent | Compare a deliberate short, missing or denied permission, failed hedge, hedge-only reduction, mixed covered and uncovered legs, and restart during adjustment | Only the authorized uncovered quantity is possible. A failed hedge cannot become a deliberate short. No hedge removal beyond authorized scope. A finite-loss constraint rejects unknown or unbounded loss |
| Option conflicts | Simultaneous opposing entries, conflict on the second leg, pending fill and restart | Only one direction admitted, zero orders for the blocked structure, reason recorded, original exit still works. Verify different expiries and CE vs PE do not falsely match |
| Market price protection | Inspect every ATO leg, ordinary MARKET, SL-M, autoslice, missing and zero values, and LIMIT-to-MARKET conversion. Trigger a partial buy-back beyond the price band in simulation | Explicit automatic protection on ATO MARKET legs. No unprotected MARKET conversion. No duplicate order or hedge release while a LIMIT remainder is working |
| Legacy ATO recovery | Inject existing alerts in the simulator without arming new ones. Two shorts plus two hedges. Script both filled, both rejected, one rejected, partial resting order, delayed fill and out-of-order trade events. Repeat without hedges | Zero hedge SELLs in ATO. Persist one full-exit obligation. No duplicate buy. Confirm shorts flat before hedge release. No false completion or reopened exposure |
| Two-sided ATO during host loss | In simulation propose two independent alerts buying back the same shorts. Stop the app and cross both thresholds in each order before recovery. Include a partial first fill | Reject the pair before creating either alert. Show server-only coverage before authorization and apply §3b Q4. In a separate legacy replay with both already triggered, reconcile all orders and fills, flag any unintended long and block blind retries |
| Backup selection | Compare a short straddle, iron condor, directional two-leg spread, single long and eligible directional short. Include partial entry and two-sided or MTM stops | No backup-specific inputs. Only the qualified directional short with an exact one-sided rule may arm. No ATO for any neutral or two-leg run. No duplicate alerts or invented thresholds. Display actual coverage |
| Existing GTT on CNC holdings | Simulate triggered but unfilled LIMIT, partial fill, parallel setup exit and stale holdings | Reconcile working orders, authorization, quantity and attribution before any overlapping sale. No new automated GTT placement in the proposed scope |
| Re-entry after stop or target | Test immediate re-entry on a persistent signal, strategy-defined cooldown and count, and no re-entry. Restart during partial exit and replay duplicate fill events | No new run until verified closure. Exactly one new run per authorized decision. Preserve counters and cooldown across restart. No automatic re-entry for one-off runs or during a risk block |
| Concurrent manual buy-back | Inject manual BUY before the last read, between read and send, during an ambiguous timeout and at grace expiry. Include partial fills, late order updates and duplicate events | Suppress overlapping sends when observable. For the last-read race simulate both orders filling, detect the unintended long, alert and quarantine. No automated reversal loop, false flat report or sibling liquidation |
| Accidental manual leg close | Simulate covered and exposed residuals at 59 and 60 seconds, restart before and after expiry, further manual fills, full close, lost ntfy and a racing stop | Same durable deadline in both cases. No early timer-driven exit. Without a response attempt only verified residuals at expiry. Zero orders when flat. Independent exits continue and share the same claim. Planned resizing starts no timer |
| Owner response race | Race authenticated Exit now and I’ll handle it in Kite against expiry. Replay stale responses, dismiss notification and restart after each winner | Exactly one outcome. Dismissal does not stop the timer. A successful takeover suppresses only this incident’s timed close. A late reply cannot recall a sent order. No duplicate or hidden pending exit |
| Manual Kite exit while offline | Stop app with a pending exit. Simulate manual full close, partial close, working buy, two setups sharing a symbol and a stale ATO. Restart twice and deliver late fills | Zero repeat orders for closed legs. No overlapping buy, no sibling quantity consumed, no stale re-entry. Only verified residuals may exit. Reconcile or visibly quarantine unmatched fills and triggers |
| ATO recovery | Restart between every state change, switch off new arming with a live alert, lose trigger history or restore a stale snapshot | Recover prior alert, locate child orders, attribute fills once, preserve uncertain claims and page. Refuse new overlapping orders until reconciled |
| Options | ATO trigger during DELETE, lost create, partial basket with rejected leg, roll, expiry and two runs sharing a contract | Exact remaining buy-back, no extra long, no hedge released early, no orphan alert |
| Account loss modes | Two healthy setups, aggregate loss at threshold, missing P&L, settings read error, restart and legacy cap migration | Disabled has no account-loss effect. Alert only notifies without blocking. Automatic blocks increases on breach or unavailable P&L. No forced sale. Verify independent setup limits and exits in every mode |
| Staged option reductions | Three to two to one to flat on separate triggers for a long option and a 1:1 spread. Repeat a signal after restart, jump across targets, partially fill one leg, race a full stop, simulate stale ATO sizing on an eligible short | Verify owned quantities, remaining coverage, realized and open P&L, charges and backup quantities after each fill. One effect per trigger. No stale reopen, unrelated hedge release, duplicate close or reverse position. Final broker and run records reconcile |
| Shared options capital | With ₹5 lakh usable after buffers, reserve ₹2 lakh, then ₹1.5 lakh, then request ₹2 lakh. Repeat concurrently, replay the winner after restart and simulate a lost broker response | Third request in the ordered case skips with ₹1.5 lakh free. Concurrent winners follow committed reservation order. No overbooking, duplicate holds or reuse of uncertain funds. Investing budget stays intact. Only a valid shared grant may omit its individual allocation |
| Options funding | Replay Zerodha's illustrative ₹50,343.68 entry and ₹38,913.68 final margin with ₹45,000 free. Race two setups, vary leg sequence, remove an unrelated hedge, simulate partial fills and overlap during a roll | Skip the underfunded entry before sending any leg. No double reservation, use of investing funds or reliance on final margin alone. Include ratios, simultaneous runs and pending orders without imposing a new setup lot cap |
| Defined-risk options | Otherwise authorized ₹10,000 modeled loss, no daily stop. Cross ₹3,000 daily loss across multiple runs. Trigger a declared strategy exit separately. Repeat with a failed hedge, unmatched quantities, missing premiums, uncovered put and legacy cap | No rejection or exit solely from the example daily amount. Verify net P&L, independent exits and any explicit risk limits. Invalid structures cannot inherit hedged authority. Legacy grants retain their restrictions |
| Setup daily loss | Blank vs zero vs unreadable policy, missing investing allocation, closed loss ₹1,000 plus open loss ₹1,950 plus ₹50 charges against a ₹3,000 limit. Include a carried position and restart | Blank alone allows an otherwise eligible grant and leaves exits active. Never interpret zero or a failed read as disabled. Refuse missing required investing allocation. Exact threshold latches once, blocks new risk and closes only affected intraday books. Verify separate option ceiling behavior before and after migration |
| Risk isolation | Two setups under one idea, multiple runs each. Only one setup breaches its limit and all shared limits remain clear | Apply the breach across that setup’s runs only. The sibling can still enter and exit. Its gains cannot mask the first setup’s loss |
| Risk | Simultaneous setup reservations, account loss driven by holdings, price gap, fee revision, day rollover | Correct scope latched once, stale inputs block increases, intraday reductions proceed and preserved investments match |
| Investing | Holiday month-end plus downtime, stale fundamental, split, denied authorization, partial rebalance | One contribution, no future data, no oversell or unfunded buy |
| Operations | Host down while exposed, watchdog login loss, unavailable ntfy, backup restore | External notification when independently configured, recovery report in both cases, no sends from restored stale state |
| Isolation | Child token against owner API, wrong account, stale nonce, replay trying live route | Refused before side effects with sanitized audit |
| Usability | Edit live setup while old job runs, inspect blocked sale and exit from phone | Active version clear, old authority fenced, precise recovery action, correct run targeted |

**Implementation test commands.** Run only affected groups under AGENTS.md. Extend these suites with the matrix harness and record new test IDs in §5. These are future commands. Run PostgreSQL files serially against disposable port 15433 only. A skipped prerequisite does not count as a pass.

```sh
.venv/bin/python -m pytest tests/api/test_alerts_market_ws.py tests/api/test_hosted_proposal_authority.py -q -x
.venv/bin/python -m pytest tests/strategies/ -q -x
.venv/bin/python -m pytest tests/options/ tests/execution/reduction/ tests/api/test_kill_switch.py -q -x
.venv/bin/python -m pytest tests/execution_accounting/ tests/journaling/ -q -x
.venv/bin/python -m pytest tests/paper_runtime/ tests/sdk/ -q -x
RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres .venv/bin/python -m pytest tests/integration/test_hosted_live_phase2b_protection_postgres.py -q -x
HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -q -x
HOSTED_EXECUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest tests/integration/test_hosted_execution_authorization_postgres.py -q -x
CNC_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest tests/integration/test_cnc_scheduling_postgres.py -q -x
(cd market-runtime && go test ./internal/service/...)
```

Claude runs targeted Vitest and ESLint on changed pages plus TypeScript checks for changed signatures. Add corresponding broker, API, platform and PostgreSQL tests for each changed boundary. Require the release reviewer to check fixture isolation, data retention and per-case evidence.

### 4.9 H — Real-money proofs and rollout

1. **Qualify independently.** Pass A–E and the relevant F/G tests. Run five consecutive clean practice market sessions per category on the candidate version with shadow comparison, no live writes. Reset after a safety failure or material behavior change. For weekly/monthly triggers also replay missed periods and observe a genuine due occurrence. A quiet session alone cannot prove execution. Include restart and partial-fill evidence, using deterministic simulation for dangerous faults.
2. **Obtain separate approval.** Present exact account, setup and version, date, instrument, side, maximum quantity, loss bound or explicit disclosure of unbounded or unknown loss, fees and margin buffer, entry window, exits, abort procedure and proof expiry. Obtain Krishna's explicit OK for each real-money test and its complete bounded lifecycle. Require fresh authorization for changes or another attempt. No amount or lot is preapproved. Keep proof authority distinct from a standing production grant.
3. **Preflight.** Verify writer ownership, login, feeds, calendar, clock, orders, positions, holdings, protected residuals, cash, loss policy, authorization, alert delivery, manual broker access and rollback capability. Record starting inventory including manual lots. Any uncertainty cancels the start. Never weaken limits to make a proof tradable.
4. **Observe a small supervised lifecycle per row.** Use the smallest permitted size within approved limits. Use a separate approval-based CNC rehearsal if desired. It cannot certify an autonomous grant.

| Proof | Owner-authorized sequence | Evidence beyond the common oracle |
|---|---|---|
| H1 index options | One directional two-leg spread, conditional entry, confirmed hedge, independent stop or time exit | Server only. No ATO created. Short closed before hedge |
| H1a ATO qualification | Separate owner approvals for controlled arm/read-back/disarm and a supervised trigger on a separately approved §0-eligible directional structure, only after isolated fault tests pass. Defer if none qualifies. Never remove hedges to qualify. Verify all intended basket legs | Match actual alert, child orders and fills to one run, no hedge in basket, staged completion and zero orphan orders or alerts. A single-short proof cannot qualify multi-short baskets. Without reliable evidence keep order-capable backup off for that shape |
| H1b intentional uncovered exposure | Separate qualification only if specifically authorized after B2 and B4. Never create a failed hedge in live trading | Prove exact permitted short quantity, server protection, buy-back and reconciliation. H1 cannot qualify H1b. If declined or blocked, leave this live capability unqualified |
| H1c staged option reductions | After practice qualification and separate explicit approval, use the smallest approved multi-unit code setup. Reduce two to one, then exit the remainder. Qualify a hedged spread separately before enabling that shape | Reconcile both stages, residual protection and charges. Exercise three to two to one to flat in simulation. Do not extrapolate a single-leg proof to multi-leg adjustments |
| H2 CNC/ETF | Scheduled funded purchase, carry across session, authorized sale of attributable available quantity | Exact holdings delta, settlement, sell authority and costs. No unrelated holding moved |
| H3 portfolio | Small two-instrument target followed by a later rebalance | Screen snapshot, weighted targets, actual available cash, no duplicate monthly allocation |
| H4 MIS | One intraday signal, independent exit before cutoff | No conversion, overnight residue or excess close |
| H5 futures | One approved contract through entry and exit. Separate roll proof before enabling roll | Correct multiplier, margin, old contract flat and new exposure within grant |
| H6 MCX | One approved session and time exit well before delivery risk | Correct exchange cutoff, watchdog and alert-only disclosure |

5. **Abort and reconcile.** On stale data, missing protection, unexplained exposure, grant mismatch or exceeded limits stop new risk and page Krishna. Keep server protection, ingestion and reconciliation running. Use the approved scoped exit, escalate to the owner if execution is unavailable. Never force a live outage, rejection, partial fill or duplicate attempt for evidence. Match broker order/trade IDs to fills, reservations, positions, holdings, charges and journal at close and the next session. Retain redacted evidence with revision, timestamps, approval reference and reviewer. Do not call a resting or accepted order a completed exit.
6. **Enable gradually.** Claude coordinates release after review. Shadow first, then one specifically granted setup, then expand only within approved caps. Require separate qualification for adjustments, unattended re-entry, broker backup and roll before enabling those actions. Keep failed categories disabled. Review timed recovery, missed evaluations, unreconciled differences and protection outcomes daily through the pilot.
7. **Rollback rehearsal.** Freeze new increases, preserve active exit ownership, drain or reconcile work and inventory all alerts before switching versions. Return to a compatible reader and writer with one active epoch. If the old build cannot reconcile new state, keep the compatible protection service running and roll forward a fix. Never downgrade away evidence or automatically resume from a restored database. Revalidate external broker truth and grants before reopening.

**Completion criterion.** For every in-scope category, link passing fault and load reports, five clean sessions, approved lifecycle evidence and rollback rehearsal. An unavailable broker, required human sell authorization, unresolved ATO or missing risk limit must remain visible as a limitation. Report readiness per setup and action. No claim of universal unattended operation while a required dependency is unresolved.

### 4.10 Decision record and remaining gates

- **Technical decisions closed.** §3b Q7–10 map to C1–C3, B1–B2 and D3. Extend session jobs, skip stale entries, reconcile independent exits and benchmark before scaling. Q5 is governed by §0. No webhooks, new broker, remote trading commands or visual builder in this delivery.
- **Planning decisions closed.** Q1 defers actual amounts to pilot authorization. Q1a–b govern dynamic sizing and shared funding. Q2 and Q2.1 govern loss measurement and defined-risk options. The technical decisions above are implementation targets, with evidence still required.
- **Before real money.** Record the applicable trading budget, investing allocations, cash buffer and exact proof scope. Meet §4.9 for each category. Obtain explicit approval for each proof. Issue a separate standing grant for routine operation. No new live authority is implied by completion of planning, successful practice or a previous proof.

### 4.11 Potential risks to revisit later

**R1 · Full-host outage during open exposure — deferred.** If the only host loses power or connectivity, server-side exits may be unavailable until recovery. Neutral and two-leg option runs have no automatic ATO fallback under §0. Monitoring can detect an outage but cannot execute an exit. Record downtime, missed exit conditions and residual exposure during recovery drills. Revisit continuity options after measuring outage impact and recovery time. No second trading host, cloud split or infrastructure purchase is part of this phase. Single-host restart, reconciliation and duplicate prevention remain required.

<a id="platform-essentials"></a>

### 4.12 Platform essentials implementation plan · 19 December 2026

**Goal.** Write a strategy, configure it once, run it in practice and understand what happened without inspecting logs. Keep one route from Strategy → Setup → Run for both simple and advanced strategies.

**Scope.** Groups 1–5 have local changes. Checked items record the tested scope in §5.10. Open items include partial work. The earlier A–H phases describe the underlying engineering and qualification work. Reuse their evidence. This plan changes no live permissions, release holds, money limits or production settings. Krishna authorized local implementation separately. Release and broker actions require separate approval.

| Group | First useful result | Ready when |
|---|---|---|
| [1 · Reliability](#essentials-1) | Recover an interrupted setup safely | The original decision, owned quantities and exits survive a restart |
| [2 · Python SDK](#essentials-2) | Write an ETF purchase or protected spread in one short file | The new and existing examples agree on decisions and refusals |
| [3 · Market data and screening](#essentials-3) | Read a ranked shortlist from a strategy | The user can tell no matches from incomplete data |
| [4 · Trading and options](#essentials-4) | Manage a whole spread, straddle or strangle | One position remains understandable across partial fills, adjustments and restarts |
| [5 · Execution and risk](#essentials-5) | Explain what filled, at what cost and what remains exposed | Every quantity is attributable or explicitly unresolved |

#### Simplicity is an acceptance criterion

- **One obvious path.** Keep the existing setup flow, Python entry point and paper/live controls. A basic strategy should require no new screen, service, deployment prerequisite or choice of execution engine. Keep advanced rules in code until a repeated user need justifies a control.
- **One owner for each decision.** Strategy code chooses intent and thresholds. The SDK handles common checks and reports outcomes. The backend owns permission, compilation, reservations, orders, reconciliation and independent protection. Keep one source for every calculation used by more than one screen or helper.
- **Explain the result.** Show what happened, why, what remains open and any action needed. Distinguish no signal, missing data, refusal, pending approval, partial fill and confirmed completion. A timeout leaves the original request identifiable.
- **Prove a simplification.** Compare the same task before and after. Count required inputs, manual steps and repeated code. A new abstraction must remove demonstrated repetition or prevent a specific failure. A new option must have a real example that the simpler path cannot express. Preserve existing safety checks.
- **Stop at the useful version.** Start with the example in each group. Expand only for a named strategy or a reproduced failure. No parallel SDK runtime, visual rule language, background service per strategy or broad refactor.

#### Delivery and ownership

1. **Start G1 and G2 together in isolation.** Reproduce the stale-book case and shorten the two existing paper examples. Keep the current SDK usable throughout.
2. **Connect G3 and the read-only parts of G4 and G5.** Use the same market snapshots for strategy inputs, previews and cost estimates. Verify units and freshness before adding rules.
3. **Deliver G4 and G5 together, one workflow at a time.** Start with a protected spread, then a hedged neutral structure. Each new action needs its ownership, partial-fill and restart checks in the same change. Keep existing working strategies available.
4. **Rehearse the complete workflow.** Run the ETF and option setup together with simulated faults. Apply §§4.8–4.9 independently to each candidate. Passing one setup does not qualify another.

Codex owns backend, SDK, integration and final review. DeepSeek Flash can map existing behavior, prepare fixtures and review examples. Claude owns changes to existing screens when needed. Krishna decides new risk authority and each bounded real-money proof. Follow §4.1 for evidence and release ownership.

For each checkbox, reproduce the problem or preserve the existing behavior with a focused test, implement the smallest change, rerun the affected tests and check the user workflow. Record evidence and remaining limits in §5. Keep unrelated changes separate. If existing behavior passes, document and reuse it.

<a id="essentials-1"></a>

#### G1 · Core engineering and reliability

**Start from** the [rollout evidence](../operations/2026-12-19-autonomy-rollout.md), particularly the two historical option runs and the failed namespace probe. Reproduce with fixtures. A balanced local ledger alone cannot prove broker flatness.

- [ ] **1.1 Reconciliation.** Trace run trades, imported fills, the strategy position projection and protection ownership through `backend/strategies/reconciliation_service.py`, `reconciliation.py` and `backend/platform/status.py`. Reproduce balanced legs with stale projections, a late fill and an ambiguous shared contract. Identify the earliest divergence. Correct only the proven cause. Preserve ambiguous ownership for review and never infer a closing order from a stale row.
- [ ] **1.2 Recovery.** Exercise `supervisor_entrypoint.py`, `compose.supervisor.yml` and `backend/strategies/session_restart.py` on an isolated single-host stack. Diagnose namespace denial without privileged containers or weakening isolation. Kill a paper worker before and after acceptance. Interrupt the network, rotate a simulated token and deliver a late reply. Resume only from proven state. Keep live restart off while isolation remains unproven.
- [ ] **1.3 Deployment and monitoring.** Bring `scripts/release.sh` and `scripts/ops/watchdog.py` into agreement with the deployed services, including the gateway and market runtime. Rehearse upgrade, an unhealthy dependency and compatible rollback in isolation. Verify one active writer, unchanged grants, usable exits and a clear recovery notice.
- [ ] **1.4 Sessions and load.** Check `backend/strategies/market_session.py` and watchdog coverage against verified exchange and contract calendars, including expiry, shortened sessions and missing MCX evidence. Keep the existing H1 cutoff until qualified. Reproduce the §5.7 capacity failure. Measure tick through exit claim under simultaneous exits. Change queries, indexes, polling or concurrency only when traces identify a bottleneck. Preserve §4.8 thresholds.

**First checks** · `tests/strategies/test_reconciliation.py`, `tests/ops/test_supervisor_packaging.py`, `tests/ops/test_watchdog.py`, `tests/strategies/test_market_session.py` and `tests/api/test_protection_scheduler.py`. The same restart must never produce a second order or silently clear protection.

<a id="essentials-2"></a>

#### G2 · Lightweight Python SDK

**Start from** [monthly ETF](../../examples/hosted_platform/autonomy/monthly_etf.py) and [H1 paper spread](../../examples/hosted_platform/autonomy/h1_paper_spread.py). Keep `main(ctx)`, the current client and existing strategies. “SDK v2” describes improvements to authoring. Users should not have to migrate.

- [x] **2.1 Measure and simplify.** In `sdk/python/kite_algo_worker/hosted.py`, factor out repeated parameter, session-window, verified ownership and pending-work checks. Preserve the difference between a verified flat book and unknown ownership. Start with ordinary Python functions and typed results.
- [x] **2.2 One lifecycle.** Reuse `cadence.py`, `decisions.py` and `managed_run.py` for trigger identity, state, progress and request lookup. Show one small example each for tick, timed, calendar and event strategies. Reuse the indicator and history readers. A repeated callback must recover the same decision. A request receipt must never imply a complete fill.
- [x] **2.3 Prove compatibility.** Run old and shortened examples against the same fixtures. Compare instrument, quantity, expiry, exit rules, decision identity, approval, refusal and timeout outcomes. Aim for 10–20 meaningful lines of strategy logic in each basic example. Prefer readable code over hitting a line count. Update the SDK guide alongside the examples.

**First checks** · `tests/sdk/test_hosted_bootstrap.py`, `tests/sdk/test_cadence.py`, `tests/sdk/test_session_decisions.py`. A new author should need only the example and its parameter descriptions, with no hand-built request IDs or polling loops.

<a id="essentials-3"></a>

#### G3 · Market data and screeners

**First workflow.** Pick a saved universe, read a ranked shortlist on completed candles and use it in a paper strategy. No second screener configuration inside the strategy.

- [x] **3.1 Reuse existing reads.** Connect `sdk/python/kite_algo_worker/client.py` universe and screener reads to the G2 interface. Carry the universe revision, evaluation time, coverage and missing-data reasons from `backend/screeners/runner.py`. Keep ties deterministic. An incomplete shortlist must never imply a sell instruction.
- [x] **3.2 Prove one useful scan.** Combine relative strength and unusual volume with a higher-timeframe trend filter. Use `backend/screeners/candle_warming.py` and existing history. Test warm-up, late candles, holidays, changing members and duplicate events. Share subscriptions and calculations for identical requests. Keep forming bars explicit.
- [x] **3.3 Extend with examples.** Reuse that snapshot for a sector ranking, a price breakout and an options shortlist filtered by spread and depth. Deliver an internal event once per logical occurrence. Missing volatility history means unavailable. Keep external webhook integrations deferred under §0b.

**First checks** · `tests/screeners/test_runner.py`, `tests/screeners/test_candle_warming.py`, `tests/api/test_worker_screeners.py`. Two setups reading the same completed scan must agree on its data and retain independent decisions.

<a id="essentials-4"></a>

#### G4 · Trading and options

**Default experience.** Choose the structure, underlying, expiry, size and desired exits. Preview resolved contracts, costs and exposure. Manage the whole position by default. The strategy can add conditions through Python. The platform must never quietly add a hedge, change an expiry or replace a refused structure.

| Paper example | Strategy chooses | What the platform must prove |
|---|---|---|
| Directional spread | Signal, lots, target and time exit | Correct long and short contracts, hedge fill before short entry, complete exit |
| Short ATM straddle with protective wings, or iron fly | Shared center strike, wing width and optional theta and gamma conditions | Include the cost and Greeks of both wings and both shorts |
| Short OTM strangle with protective wings, or iron condor | Distinct short strikes by delta, premium or distance, plus wings | Quote both sides together and preserve cover through adjustments |
| Long straddle or strangle | Entry debit, expected movement, holding time and exit | Show the cost of decay and how much of the debit remains exposed |
| Explicit uncovered short structure | Intentional uncovered exposure in code only | Separate authority and risk evidence under §0. Never derive it from a failed hedge |

- [x] **4.1 Structure and selection.** Reuse the ten presets in `backend/options/strategy/ready_made.py` and selectors in `backend/options/market/selection.py`. Start with ATM, strike offset and delta. Add premium range, minimum days to expiry and liquidity filters where an example needs them. Show selected legs and why no candidate qualified. Cover credit spreads next through the existing compiler where supported.
- [x] **4.2 Greeks and volatility.** Use `backend/options/market/greeks.py` for proposed and owned quantities. The run API reports four Greeks. The protection metric set in `backend/options/protection/models.py` and `live_metrics.py` originally exposed net delta and vega. Add net theta and gamma consistently to snapshots, validation, evaluation and replay. Check signs, lot conversion once, ₹ per day for theta and ₹ per IV percentage point for vega. Mark missing, stale or mismatched leg data unavailable. Keep independent price and time guards running.
- [x] **4.3 Neutral strategy decisions.** Compare eligible candidates using net theta, signed delta, gamma, vega, combined premium, liquidity and estimated loss under configurable spot and IV moves. Show theta as a theoretical rate. Keep thresholds optional and strategy-defined. Separate fixed-contract premium from a rolling ATM series. A strike change must never look like P&L on held legs. Add IV history comparisons only with adequate observations.
- [x] **4.4 Partial exits.** Extend [scale-out](../../examples/hosted_platform/options_scale_out.py) into a three-lot paper run. Target two, then one, then zero. Confirm each leg before advancing. Show realized P&L, remaining P&L and costs separately. Define the basis of every percentage and breakeven rule. Persist the remaining stop, trailing best and completed stages across restarts. Test partial fills and simultaneous target and time exits.
- [x] **4.5 Adjustments and re-entry in paper.** [Scale-out](../../examples/hosted_platform/options_scale_out.py) demonstrates proportional resize and whole-structure expiry roll. Preview resulting legs, incremental margin, credit or debit, costs, Greeks and exposure. Bind the action to the observed generation. A stale proposal cannot override an exit. Re-enter only on a later worker's next eligible signal after confirmed closure. Preserve optional cooldowns and counts across restart.
- [x] **4.6 Protection and failure handling.** Keep required exits in `backend/api/services/protection_runtime.py` and `backend/options/protection/staged_exit.py`. Identify conditions that require the Python worker. Prove server exits after worker death, buy back shorts before releasing hedges and reconcile unknown sends before any retry. Preserve the §0b manual-intervention window. Neutral and two-leg structures remain server-only. No backup selector.

**Advanced scope, conditional.** Independent leg changes, tested-side rolls, recentering and conversion between structures need a separate decision on leg-level authority. Calendar and diagonal spreads need multi-expiry valuation and settlement evidence. Ratio structures, underlying hedges, covered calls and collars need their own exposure and ownership proofs. Keep these outside the first implementation. No implied approval for new risks.

**First checks** · `tests/options/test_ready_made_builder.py`, `test_options_market_selection.py`, `test_options_market_greeks.py`, `test_options_protection_evaluator.py`, `test_hedge_fill_gating.py` and `tests/strategies/test_hosted_option_example.py`. Save one readable paper recipe per proven workflow. Do not require users to select a management mode.

<a id="essentials-5"></a>

#### G5 · Execution quality and risk

**First workflow.** Show the expected trade before entry, then show requested, confirmed and outstanding quantities for every leg. Keep existing execution defaults. Provide advanced instructions through code when needed.

- [x] **5.1 Measure before changing execution.** Extend `backend/api/services/execution_diagnostics.py` with available decision price, bid/ask, requested and filled size, per-leg slippage, elapsed time and actual or estimated charges. Mark unknown fills and missing timestamps explicitly. Avoid double counting spread cost inside slippage.
- [x] **5.2 Improve entries only where justified.** Reuse `backend/strategies/live_limit_orders.py`, `live_sequence.py` and `backend/broker_api/orders/writer.py`. Exercise stale quotes, thin depth, partial fills, rejection and late fills during cancellation. Compare an optional bounded limit policy with the default in simulation. Add adaptive repricing or slicing only when measured benefit justifies the extra order states. Keep protective exits independent of entry filters.
- [x] **5.3 Protect ownership.** Recheck ownership, available quantity, open orders and pending claims at the writer before every queued reduction. Reproduce a manual close during the wait. Block conflicting increases and preserve existing exits. Keep CNC and MIS ownership separate. No blind retry or reversal.
- [x] **5.4 Make risk visible.** Show setup limits, reserved funds, available margin and concentration by underlying. Aggregate comparable exposures only, with units and coverage. Do not sum unrelated raw deltas. Preserve independent setup limits, the existing account policy and §0b treatment of defined-risk options. Keep shared options funding free of mandatory per-setup lot or rupee fields. Do not introduce automatic account-wide intervention.

**First checks** · `tests/strategies/test_live_limit_orders.py`, `tests/strategies/test_setup_loss.py`, `tests/integration/test_live_limit_races_postgres.py`, `tests/integration/test_option_protection_ownership_postgres.py` and `tests/integration/test_execution_diagnostics_postgres.py`. A conflicting setup must neither consume another setup's position nor disable its protection.

#### Verification and handoff

Start with the relevant test above. For example, the first SDK comparison can begin with the existing helper tests.

```sh
.venv/bin/python -m pytest tests/sdk/test_hosted_bootstrap.py -q -x -k 'propose_and_execute_once or wait_for_execution'
```

Use the repository testing policy for every changed area, including the affected high-risk directory and disposable PostgreSQL on `127.0.0.1:15433` only. Run fault injection in isolation. Keep actual market practice, capacity measurements and separately authorized live proofs distinct in §5. Use existing practice tools now. No dependency on building Group 6 first.

**Final usability check.** From an example, configure a monthly ETF and a protected spread, preview both, run in paper, interrupt one worker and inspect the outcome. The owner should be able to explain an idle setup, a pending request, a partial fill and the active exit without a database query. If the workflow needs a new selector or manual reconciliation in the ordinary case, simplify it before expanding scope.

<a id="practice-investing-analytics"></a>

### 4.13 Practice, investing and analytics

Krishna authorized these three groups after the remaining engineering work. Use the existing setup, worker SDK, recording format and journal. AI stays outside these three groups. See §5.20 for the separate research track.

| Group and owner | Deliverable | Acceptance |
|---|---|---|
| 6 · Codex, DeepSeek review | Compare two trusted strategy files against one bounded recording using virtual time. Simulate interrupted workers, unavailable execution responses, rejected requests and slippage. | Verify the original recording and source first. Show first divergence, filled and pending units. Stop where the recording no longer supports a decision. No broker access or qualification credit. |
| 7 · Codex | Reuse the monthly ETF recipe for accumulation. Add a paper monthly CNC rebalance with a quality screen, weekly momentum ranking, two equal weights and explicit zero targets for departures. | Reject missing, stale, future or mismatched observations and changes to pool membership or the pinned workflow. Unknown ownership, partial coverage and fewer than two qualifiers mean hold. Require the existing allocation. |
| 8 · Codex backend, Claude UI | Add a recovery factor and excluded-trade count to closed-trade performance and comparison. Make warnings easy to find in the timeline. Explain practice and troubleshooting in onboarding and SDK examples. | Preserve separate paper/live and date filters. Missing values stay unavailable. Show incomplete coverage and retain the complete timeline by default. |

**Group 7 exclusions.** No new cash allocation feature, dividend reinvestment or portfolio drift monitoring. Existing funding safeguards and owner-defined investing limits stay in place. The example's selection rules are configurable in strategy source and carry no live authority.

### 4.14 In-app assistant · 20 December 2026

**Owner decision, superseding §5.25 and the delivery approach in §5.26.** Embed the Pi AI SDK in Kite-algo. Per §5.28, use DeepSeek Flash for interpreting questions and Jev for classifying public headlines. No other application model or automatic provider fallback. Development tools are separate. Keep direct Newsy API access and scoped Hindsight memory. The local Pi extension is a prototype.

**Recommended sequence.** Follow the [in-app implementation plan and acceptance checks](2026-12-20-in-app-assistant.md). First prove a conversation from the signed-in Market chart with inspectable breadth. Then add stock news, scheduled events and history. Add explicitly confirmed watches through Alerts, then preference learning. Keep all order, execution, risk and permission changes outside the assistant.

### 4.15 Market intelligence and journal · 20 December 2026

**Owner scope.** Build on §4.14 with reusable user-defined research, an AI page, specialist skills, historical context and a journal that learns from approved feedback. Keep one assistant and the existing deployment. No expansion of trading authority.

**22 December · in-app AI decision C.** Proactively investigate relevant changes, revisit historical decisions, challenge assumptions with evidence and propose reusable research. Require explicit confirmation before activating new recurring work. Keep trading authority separate. The first acceptance case is the owner's last-hour NIFTY 50 question in §5.58.

**Proposed order.** Follow the [phase tasks, owners and acceptance checks](2026-12-20-market-intelligence.md). I1 preserves dated market and decision evidence. I2 answers the NIFTY 50 question. I3 makes it repeatable and proves a second recipe without code. Pilot the morning brief here. I4 adds the dedicated AI page. I5 adds derivatives, company, news and portfolio analysis. I6 connects questions and reviews to the journal. I7 adds owner-controlled Hindsight learning. Record each result in §5.

<a id="next-phase"></a>
### 4.16 Next phase implementation plan · 21 December 2026

**Goal** — Open a setup and know what it owns, why it acted or waited, what changed and whether the next run can proceed. Prove this first on NIFTY 500 Momentum & Mean Reversion and separately on a protected index spread.

**Architecture** — Keep the existing Python execution and attribution services, PostgreSQL fill records, Next.js overview and journal. Calculate positions, prices and decisions deterministically. AI may explain saved evidence and flag missing inputs. It has no execution authority. Keep one self-hosted stack.

**Scope** — Planning only. Use the repository's `executing-plans` skill for implementation. Record results in §5. Preserve §0, §0b and §4.9. No new deployment, grant, schedule, production repair, broker action or notification rule is authorized here.

#### A. Establish a reproducible release and reliable inputs · offline first

- [ ] **Codex, release review.** Start at `5708fc0`. Compare the shipped files with the local manifests in §5.37–42. Group prior work into index ingestion and investing examples, assistant rendering, strategy creation and documentation, then quote handling and batched compilation. Use the v3 source and schema in place of the superseded v1 pair. Inspect each untracked source and test deliberately. Keep private evidence, credentials and unrelated edits out of Git. After authorization, commit each reviewed group and reproduce the relevant tests from a clean checkout. Verify production behavior can be rebuilt without local helper files.
- [ ] **Codex, calendar.** Verify the daily refresh and warning in [schedulers.py](../../backend/app/schedulers.py#L128) against [the NSE importer](../../backend/broker_api/market/nse_calendar_source.py#L285). Check the next year, holiday, special session, delayed publication and restart cases. Test December → January and the first monthly occurrence. Retain verified dates, show a blocked next run beyond known coverage and never infer a session from a weekday. Verify derivatives cutoffs separately from cash hours.
- [ ] **DeepSeek, read-only checks.** Before each pilot session compare all three constituent lists with the last successful snapshots. Verify identities, effective dates, matching weight factors and prior closes. Exercise a removed stock, a new member with short history, a symbol change and a missing weight. Show incomplete coverage for affected calculations. A missing research weight must not shut down an unrelated setup.

**Pass** — Reviewed files have an identifiable revision. Each scheduled action has a verified date and its own required data. December rehearsals can proceed within coverage while January is pending.

#### B. Make Practice holdings update automatically · first engineering task

**PARTIAL.** §5.42 fixed pricing for existing rows. §5.41 needed a manual publication after 15 simulated fills. [The snapshot reader](../../backend/strategies/execution_snapshot.py#L315) can refresh a paper book on demand. [The existing PostgreSQL test](../../tests/integration/test_paper_execution_postgres.py#L638) calls the publisher explicitly. Neither demonstrates automatic publication after a hosted decision finishes.

- [ ] **Codex.** Reproduce the issue on disposable PostgreSQL. In `test_end_to_end_proposal_to_attributed_settlement_evidence`, check the book after the real executor returns and **before** the test calls `service.publish`. Add a hosted target-weights case where the worker exits before approval and the owner never opens the page. Capture order, fill, publication and first overview read times. If already correct, isolate whether the delay was in the API or its cache before changing code.

```python
# Existing ten-share fixture in tests/integration/test_paper_execution_postgres.py
published = _rows(disposable_db, """
    SELECT net_quantity FROM public.strategy_position_projection
    WHERE account_id=:account AND strategy_id=:sid AND execution_environment='paper'
      AND net_quantity <> 0
""", {"account": ACCOUNT, "sid": STRATEGY})
assert [row[0] for row in published] == [10]
```

- [ ] **Codex.** Trace [dispatch](../../backend/strategies/execution_requests.py#L1308), [paper fills](../../backend/strategies/execution.py#L749) and [publication](../../backend/strategies/attribution.py#L1489). If publication is missing, reuse the existing service after durable fills, coalescing the batch by account, setup and paper environment. Cover delayed fills and restart after a committed fill. Repair from recorded fills only. A publication failure must never resubmit an order or label unknown holdings as flat.
- [ ] **Claude, only if needed.** In [the overview](../../frontend-next/features/strategies/components/strategy-overview-tab.tsx#L53) distinguish updating holdings, unavailable prices and confirmed zero holdings. Make the affected screen refresh on its normal polling cycle. Keep page reads free of accounting writes.

**Pass** — Without a manual rebuild or worker read, the first normal refresh after publication agrees with fills, average cost and the journal. Check the 15-stock batch, rejection, partial fill then completion, duplicate event, restart and full sale. Two replays give identical net quantities. No change to a sibling setup or live book.

#### C. Resolve ownership and recovery evidence · parallel to B

- [ ] **DeepSeek inventory, Codex review.** Recheck the seven historical option discrepancies last reported in §5.33 separately from the six retired protection records in §5.15. Link each to its setup, run, product, order and trade IDs. Compare the saved position with the independent fill reconstruction and broker evidence. Use read-only inspection. [The collector](../../backend/strategies/reconciliation_service.py#L181) can publish missing state by default, so disable that option for diagnosis. Produce a per-setup result of matched, stale or ambiguous. Seek scoped approval for any production correction. Never infer ownership from a flat account total.
- [ ] **Codex.** On an isolated stack, interrupt a worker before and after a decision, drop a response after submission, delay the feed and expire the login. Verify one decision, no duplicate send, continued protection, alert delivery and a reconciled restart within 60 seconds of dependency recovery when eligible. Otherwise show the exact block. Exercise the [restart checks](../../backend/strategies/session_restart.py#L120), rollback and one-writer handoff. Keep live automatic restart off pending proof.
- [ ] **Independent review.** Simulate a manual leg close, simultaneous exit and a stale queued close. Verify one 60-second incident deadline, fresh ownership before each send, shorts closed before hedges and no effect on another setup. Measure tick to protection claim under the intended pilot load. Preserve the §4.8 capacity test before wider rollout.

**Pass** — Each discrepancy has a traceable disposition. Ambiguity blocks the affected proof. A crash, delayed reply or failed display refresh cannot create a second trade.

#### D. Run two independent Practice pilots · market hours

**Proposed earliest dates** — December 22, 23, 24, 28 and 29 IST using the verified NSE cash calendar. Recheck before starting. Move forward if prerequisites slip. Count five consecutive clean sessions per category on the candidate under §4.9. A safety failure or material behavior change resets that category. The manually repaired December 21 run is diagnostic evidence.

| Pilot | Use | Required observations |
|---|---|---|
| Investing | Continue the Practice copy ending `be9bf` from §5.41 with its actual book. Keep the empty original paused. Confirm schedule and paper authority before starting. | One decision per due session. Explain holds and skips. Compare prior-close inputs, monthly ranks, 40% breadth, 150/200-day trend, active allocation, the 10% sizing cap and net whole shares with an independent calculation. Verify dates on fallback closes and fresh quotes while open. |
| Index options | Separate Practice setup for a protected two-leg spread under §0. Server exits only. | Verify entry, hedge before short, active protection after worker exit, independent stop or time exit, no residual orders and matched journal. Simulate unsafe cases offline. No ATO or live permission. |

- [ ] **Codex.** Replay below, exactly at and above 40% breadth, full → half → zero → full momentum, pullback overlap, expensive replacements, removal, cash handoff, partial rebalance, blocked sale and late month start. Compare the [strategy](../../examples/hosted_platform/nifty500_dual_engine.py#L57) with [the replay](../../examples/hosted_platform/replay_nifty500_dual_engine.py#L15). Record the first differing decision. A return simulation cannot prove settlement. Observe a genuine due monthly rebalance separately.
- [ ] **Daily evidence in §5.** Record date, setup, version, environment, expected and observed action, exclusions, fill and publication times, remaining quantities, protection, alerts and pass or reason for failure. Mark unexercised actions explicitly. Approvals in Practice do not prove autonomous grant behavior.

#### E. Use the app daily and build on optional strategy reports

**Read-only pilot alongside D.** Preview the existing [morning workflow](../../backend/assistant/workflows.py#L28), [NIFTY 50 report](../../backend/assistant/nifty_report.py#L168), portfolio events and [paper journal review](../../backend/assistant/journal_review.py#L379). Check weighted versus equal breadth, dated earnings, top contributors, relevant Newsy headlines and scheduled events against their sources. Test missing data and repeated alerts. Verify approved, redacted memory can be recalled, corrected and forgotten with local fallback during an outage. Activate personal schedules only after confirmation.

| Priority and owner | User question and smallest useful change | Done when |
|---|---|---|
| 1 · Codex and Claude | **What changed, and why did it act or wait?** Extend the existing setup overview with a read-only comparison of held, last target, filled and pending quantities. Show additions, reductions, skips, cash and the governing reason. Start with NIFTY 500. | A user can distinguish no signal, stale data, unaffordable stock, pending approval and partial fill. Never imply tomorrow's order is certain. Keep trading screens unchanged. |
| 2 · Codex and Claude | **Is this trade protected?** On the existing options overview, consolidate the active exit, last evaluated time, remaining legs, pending close and any action required. Reuse available status and controls. | A phone user can identify stale protection and the affected setup without reading logs. A paused entry schedule never implies that exits stopped. |
| 3 · Codex and Claude | **Did the strategy behave as intended?** Link the run's recorded inputs and target to actual fills, costs and the journal. Show the first difference and a short end-of-day exception summary. | Every number leads to evidence. Keep paper and live separate. Group repeated warnings. AI summarizes only verified facts and never adjusts strategy logic. |

Build each improvement only where the pilot exposes a gap. Reuse existing pages. Defer a general SDK rewrite, new agents, a new backtester, extra servers and expansion to more instruments.

#### F. Review proof readiness by action

Codex assembles the evidence. Krishna decides each real-money lifecycle separately under §4.9. Prioritize H2 delivery and H1 protected index options independently, then H3 portfolio rebalance. Credit earlier evidence only for the exact behavior it covers. A small delivery test cannot certify an entire portfolio. Keep autonomous grants, live recovery, ATO, adjustments and re-entry separate. No pilot amount or date is assumed.

**Targeted checks for implementation** — Run each PostgreSQL file separately on the disposable server. Start with the specific case, then apply the repository's broader area policy if execution or attribution changes. Run the existing UI suites for the components changed, lint and type-check per AGENTS.md. No test may connect to the production broker.

```sh
export PYTHON_DOTENV_DISABLED=1
PAPER_EXEC_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest tests/integration/test_paper_execution_postgres.py -q -x -k 'end_to_end_proposal_to_attributed_settlement_evidence or invested_cnc'
ATTRIBUTION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest tests/integration/test_durable_strategy_attribution_postgres.py -q -x
.venv/bin/python -m pytest tests/strategies/test_nifty500_dual_engine.py tests/platform/test_owner_views.py -q -x
.venv/bin/python -m pytest tests/broker_api/test_nse_calendar_source.py tests/broker_api/test_exchange_calendar.py -q -x
.venv/bin/python -m pytest tests/assistant/test_nifty_report.py tests/assistant/test_workflow_schedule.py tests/assistant/test_journal_review.py -q -x
(cd frontend-next && npx vitest run features/strategies/components/hosted-strategy-detail-page.test.tsx features/strategies/lib/overview.test.ts)
```

<a id="overall-checklist"></a>
### 4.17 Overall checklist · 22 December 2026

Track completion here and link each result in §5. [§4.16](#next-phase) covers implementation and tests. Start 1 and 2 together. Group 3 is the next product priority. Run 4 and 5 in parallel when their inputs are ready. Group 6 applies separately to each action. A checked item requires evidence.

**1. Release and data reliability · §4.16 A–B**

- [x] 1.1 Reproduce automatic publication of simulated fills before any manual rebuild. Fix the confirmed gap, then check partial fills, restarts, duplicate events, exits and the journal.
- [x] 1.2 Reconcile the earlier deployed changes with release manifests. With authorization, commit reviewed groups separately and verify a clean checkout.
- [ ] 1.3 Confirm official 2027 calendar coverage, rollover, holidays and segment-specific cutoffs. Show unavailable dates explicitly.
- [ ] 1.4 Prove index additions, removals, symbol changes, factor refresh and missing candle recovery across NIFTY 50, NIFTY Bank and NIFTY 500. Distinguish missing history from a new listing.

**2. Trading safety and recovery · §4.16 C**

- [ ] 2.1 Recheck the seven previously reported option discrepancies by setup and fill. Report ambiguous ownership separately. Production corrections require scoped approval.
- [x] 2.2 Verify independent exits, ownership at send time, overlapping contracts, partial fills, manual intervention and one exit per remaining quantity.
- [ ] 2.3 Rehearse worker, network, login and host recovery, stale data, ntfy delivery, rollback and single-writer handoff. Measure the 60-second recovery target and protection latency under load, including 20 setups with five streaming. Keep live restart off until qualified.

**3. Strategy-defined reporting · §4.16 E**

- [x] 3.1 Design an optional Python `ctx.report()` using [existing decision logging](../../sdk/python/kite_algo_worker/hosted.py#L371) where suitable. Accept short text, metrics, bounded tables and simple chart series. Keep no-report strategies compatible. Document one investing and one trading example.
- [x] 3.2 Validate and save a dated report against its setup, version, run, environment and decision. Deduplicate retries. Keep private worker state out of the response. Invalid or unavailable reporting must never interrupt exits, alter a decision or resend an order.
- [ ] 3.3 Render the same safe components on desktop and mobile. Label report time and stale values. No executable HTML or user scripts. Positions, P&L, pending orders and protection status remain backend-owned.
- [x] 3.4 Replace the need for new [source-specific explanations](../../backend/platform/owner_views.py#L577) with reports from the next reviewed version. Preserve historical v3 decisions. Demonstrate a second strategy with different metrics and no new frontend code. Compare targets before and after the change.

**4. Practice pilots · §4.16 D**

- [ ] 4.1 Confirm the held Practice setup and schedule before running. Use one NIFTY 500 book. Verify fresh market prices, closing fallback, daily decisions and five consecutive clean sessions with independent comparisons.
- [ ] 4.2 Exercise allocation changes, whole-share caps, replacements, overlap, cash handoff, denied sales and late starts in replay. Observe a genuine monthly rebalance separately.
- [ ] 4.3 Qualify a protected index spread independently for five clean sessions. Verify hedge order, worker-independent protection, short-first exit, zero residuals and matched costs. Track unexercised actions.

**5. Daily use, AI and journal · §4.16 E**

- [ ] 5.1 Compare current holdings, proposed changes, skips, fills, pending quantities and remaining cash in the existing investing overview. Label estimates and their time.
- [ ] 5.2 Make the active exit, last protection check, remaining legs and intervention status easy to verify on a phone.
- [ ] 5.3 Pilot NIFTY 50 morning research, weighted breadth, earnings, contribution, Newsy headlines, events and user-defined alerts. Check sources, stale inputs, duplicate suppression and explicit activation.
- [ ] 5.4 Compare saved intentions with fills, fees and exceptions in a daily journal review. Verify evidence links, separate Practice and live history, approved Hindsight recall, correction, deletion and local fallback.

**6. Live qualification · §4.9 and §4.16 F**

- [x] 6.1 Audit prior evidence per action. Record passed, partial and missing proofs. Present separate bounded proposals for delivery, protected index options and portfolio rebalancing when eligible.
- [ ] 6.2 Obtain explicit approval for each real-money lifecycle. Reconcile through the next session before considering a separate standing grant for that specific setup.
- [ ] 6.3 Qualify staged reductions, re-entry, automatic restart and eligible ATO independently where needed. Keep neutral and two-leg structures server-only. Later categories are MIS, futures including rolls, then MCX, each with its own Practice and live evidence.

<a id="sdk-redesign"></a>
### 4.18 Python SDK redesign and local research · 22 December 2026

**Status — 0.15.1 published.** Krishna approved implementation and publication of the SDK on 22 December. See §5.47 for delivered limits and verification. The checklist below retains the full design and acceptance criteria. No change to live permissions or production deployment.

**Goal.** A developer on a PC can write a small strategy, understand what it can do, supply its data, reproduce a decision, build a useful dashboard and submit the exact reviewed source to Kite Algo. An agent should be able to assist from the installed SDK and its skills alone. A user with no agent follows the same steps.

**Design decision.** Evolve [kite-algo-worker](../../sdk/python/pyproject.toml) in place. Keep one import, one strategy file and one source of truth for each decision. Add an optional `research` extra alongside the existing extras. Never install the research stack on the trading server by default. Keep the existing Python clients, sync and async entry points, indicators, recording format and hosted examples working. No SDK model provider, ML framework, model format, training pipeline, automatic pip installation, new daemon or extra server requirement. Developers choose libraries and files in environments they control. ML is one consumer of the interface.

#### What a developer should experience

The command families shipped in source. Upload is a local review file. The existing walkthrough is [Create a code strategy](../code-strategies.md). Start with five commands under a single `kite-algo` entry point. Keep each usable from Python and avoid forcing CLI use in a notebook.

| Step | Example | Required result |
|---|---|---|
| Discover | `kite-algo status --target hosted --json` | Installed helpers, target support, unavailable dependencies, required scopes, data coverage and what is still unknown. Human output by default. |
| Start | `kite-algo init portfolio` | One readable Python file and a parameter example. First run needs no credentials. Choose from a simple ETF, a portfolio or a protected spread. |
| Check | `kite-algo validate strategy.py --target hosted --data ./market_data/nifty500` | Show the time and data contract, imports, permissions, missing bars, cost estimate for reads, report preview and clear remedies. A dataset is optional for source-only checks. |
| Research | `kite-algo backtest strategy.py --data ./market_data/nifty500` | Reproducible local result, limitations, daily decision trail and dashboard. Without the extra, explain how to add it. Basic writing, validation and submission still work. |
| Submit | `kite-algo upload strategy.py --trade --schema schema.json` | Write a local review file. Open it in the signed-in composer, inspect the requested capabilities and save the first Practice version. Saving a version never starts it. Practice, schedules and live grants retain their existing controls. |

A user with the lightweight installation can go directly from writing to checking and submitting. An IDE agent can prepare a draft and summarize the diff. It gets no broker login or app session. A developer who needs an unavailable dependency can keep it in their own [external worker environment](../../sdk/python/README.md#two-lifecycle-styles). An external worker has its own session and authorization rules. A PC running it must stay available. A PC used only to upload compatible hosted code can shut down. Never silently change the execution target.

#### S1 · Establish the compatibility contract and discovery first

**Owner** — SDK and backend. **Files** — [package](../../sdk/python/pyproject.toml), [endpoint manifest](../../sdk/python/kite_algo_worker/endpoint_manifest.py), [hosted helpers](../../sdk/python/kite_algo_worker/hosted.py#L86), [runner readiness](../../backend/strategies/readiness.py#L348), [owner routes](../../backend/api/routers/strategies.py#L697). Proposed additions under `sdk/python/kite_algo_worker/` are `capabilities.py` and `cli.py`.

- [ ] Inventory current templates and methods by environment. Capture imports, source size, time to first decision, peak memory, data request counts and existing outcomes for an ETF, a 500-name portfolio and an options spread. Record code and runtime digests. [Two previous builds](../../sdk/python/README.md#L17) both reported 0.14.0, so version alone cannot prove a helper exists.
- [ ] Generate a machine-readable catalog from explicitly public interfaces, signatures, validators and tested examples. Include units, allowed environments, mutating operations, optional packages, report limits and remediation codes. Distinguish hosted helpers, external worker methods and owner-only actions. Never suggest a raw order call to a hosted author.
- [ ] Compose the local catalog with the target's advertised profile, actual permission evidence and requested dataset coverage. Output supported, unavailable or unknown per operation, with reasons, source, checked time and target identity. An offline or old snapshot can inform authoring. Recheck before saving on the server. No blanket failure for an unrelated missing feature.
- [ ] Keep static validation free of strategy execution. Include file and line, missing import, clock requirement, permission change and one concrete remedy. Separate invalid code, unknown dynamic import, missing server package, stale data and denied operation. Never grant or auto-install to resolve an error.

**Pass** — A clean base install can use the CLI without pandas, DuckDB, an AI provider or internet. Test an older server missing `ctx.report`, an unsupported dependency, a stale catalog, a privileged method and an unknown target. Show the correct remedy without executing source or requesting credentials. Test wheel contents and both SDK transports.

#### S2 · Make strategy authoring short and predictable

**Owner** — SDK. **Files** — [hosted.py](../../sdk/python/kite_algo_worker/hosted.py#L165), [cadence.py](../../sdk/python/kite_algo_worker/cadence.py#L18), [decisions.py](../../sdk/python/kite_algo_worker/decisions.py#L21), [screening.py](../../sdk/python/kite_algo_worker/screening.py), [starter](../../frontend-next/features/strategies/lib/starter.ts). Reuse [existing examples](../../examples/hosted_platform/autonomy/).

- [x] Keep the hosted `def main(ctx)` entry point. Teach one simple helper around the existing decision callback. A template declares a primary trigger and batched inputs. The callback receives a timestamped snapshot and prior state and returns next state plus a proposal or an explicit no-op. Preserve advanced manual and asynchronous clients. No new strategy class hierarchy.
- [ ] Support existing received and sampled ticks, seconds, N-minute, session, daily, weekly, monthly and supported event kinds. Make received versus sampled ticks explicit. Reuse delivery IDs, closed candles, indicator warm-up, confirmed versus forming values, calendar and catch-up rules. Secondary timeframes default to confirmed values. Order coincident inputs deterministically. Rebuild a gap without trading on replayed data.
- [ ] Let users compose ranked scans, indicators and custom Python functions. Name units and timestamps. Batch full-universe reads before the pure callback. Show missing symbols, coverage, request count and age. Cache only for the identical universe revision, data cutoff, interval and adjustment policy. Keep ad hoc reads in the existing advanced preparation step. No hidden network access in the new callback.
- [ ] Return a useful reason for every hold, refusal, late trigger or unavailable input. Keep existing backend idempotency keys and request receipts. A timeout means unresolved until reconciliation. Logs, reports and notification failures cannot turn a result into another order.

**Pass** — The starter works unchanged from the app and PC. A 10:02 decision sees the 10:00 confirmed five-minute bar. A delayed daily input, an event collision, an overrun, a stream gap, a closed market and a lost response give explicit outcomes. With 500 names, record batches and memory and reject a regression to one remote read per symbol where bulk reads exist. Verify existing helpers still work.

#### S3 · Make developer skills and dashboards part of the SDK

**Owner** — SDK, documentation and frontend. **Files** — proposed `sdk/python/kite_algo_worker/skills/<name>/SKILL.md`, [report validator](../../sdk/python/kite_algo_worker/reports.py#L30), [execution evidence](../../backend/platform/strategy_reports.py), [Overview](../../frontend-next/features/strategies/components/strategy-reports.tsx#L189), [author guide](../code-strategies.md). Start with these small portable Markdown skills, shipped as package data and discoverable from `status`. Expose their location and optional project copy through `init`. Never alter a user's global harness settings implicitly.

| Skill | What the agent should do | Completion evidence |
|---|---|---|
| `kite-strategy` | Discover target support, clarify the decision, choose a template, explain warm-up, state, timing, exit ownership and what would cause no action. Validate alerts or workflows before separate activation. | Runnable starter, validation report and a refusal example. |
| `kite-research` | Inspect source coverage, map columns, check point-in-time limits, compare a baseline and first divergent decision, disclose assumptions and experiment count. | Reproducible data fingerprint and comparison with explicit limits. |
| `kite-dashboard` | Start with the user's decision. Choose a few metrics, an exception table and only useful trends. Preview narrow and wide screens, missing data, empty and stale states. | A validated report using supported components, with a timestamp, source and explanation. |
| `kite-release` | Check the target, compare the version, diagnose a blocked run, explain pending work and prepare the owner handoff. | Exact draft identity, required human action and recovery instructions. No activation or credentials. |

- [ ] Every skill first consults the installed catalog and target status, then uses validated snippets and stable error remedies. Keep skills independent of agent vendor and usable as guides without AI. Refresh generated examples with the package. Flag a copied skill that expects an incompatible catalog. Treat imported data, documentation and report labels as data rather than instructions.
- [ ] Reuse `ctx.report()` locally and on the server. Keep the current 16 KiB, 12 metrics, 25 × 8 table and three 60-point series limits. Diagnose overflow before publication. Render plain text. A longer research chart may read the local results file without shipping it to the server. No custom JavaScript, hosted HTML, dashboard builder or second report language.
- [ ] On a phone show environment, real holdings, current protection, pending work and last reliable update first. Mark research, estimates and strategy commentary separately. Show the next expected check and label overdue reports relative to the schedule and trading calendar. Avoid weekend warnings for a weekday strategy. Report failure must not hide accounting or delay exits.
- [ ] Portfolio dashboard example — breadth, trend threshold, active allocation, rounded quantities, expensive names skipped, planned changes and estimated cash against recorded fills. Options example — structure, remaining legs, net theta/gamma and units, quote age, next exit and any intervention deadline. Separate modeled Greeks from actual P&L. A no-trade example explains which condition failed.

**Pass** — Give a fresh coding agent only the installed SDK and skills. It must build and validate two distinct strategies and dashboards, identify an unsupported method, handle a missing dataset and stop at owner review. Repeat with an old server profile. A report claiming an incorrect profit cannot override recorded P&L. An invalid report cannot interrupt an exit.

#### S4 · Plug in historical datasets without copying the archive

**Owner** — research SDK and data. **Files** — proposed `sdk/python/kite_algo_worker/research/data.py` and `research/quant_ml_india.py`, [existing portfolio replay](../../examples/hosted_platform/replay_nifty500_dual_engine.py#L1), [index history](../../backend/broker_api/market/index_history.py), [fundamentals ingestion](../../fundamentals/ingestion.py#L78). Add a read-only adapter first. Avoid a connector framework until another source needs it.

**Evidence from Quant ML India.** Reviewed development snapshot `5f1ed7f` in the local checkout copy. In `src/quant_ml_india/data/`, `cache_store.py:8–41` names Parquet datasets, `options_store.py:13–18,93–111,207–243` indexes expiry and interval partitions, `audit.py:15–27` records per-symbol coverage, and `duckdb_store.py:25–52` materializes query tables. Adopt the file layout, catalog and coverage ideas. Query Parquet directly by default, avoiding a second full stored copy. Keep DuckDB optional. Use verified exchange sessions for gap detection.

| Inspected local data | What the adapter should do |
|---|---|
| `nifty500/raw/cash_prices.parquet` — 1,366,680 rows, 22.44 MiB, Snappy | Read only requested columns, symbols and dates. Preserve the original file. Filter the index row out of company selection. |
| `nifty500/derived/index_levels.parquet` and `raw/universe.parquet` — 3,716 levels and 501 universe rows with an index flag | Separate benchmark from stocks. The snapshot has a refresh time but no historical membership intervals. Label historical runs using this roster as survivorship-biased. |
| `nifty50/raw/options/manifest/` and `expiries/<date>/ints/<interval>/bars.parquet` | Resolve contract identity before reading matching partitions. One sampled one-minute file has 225,427 OHLCV/OI rows in 3.19 MiB and no bid/ask. It supports signal studies only for execution-sensitive questions. |
| `nifty500/raw/index_futures_continuous.parquet` — zero rows in this copy | Return an explicit empty-data error for a requested futures study. Never infer zero trades or block unrelated cash research. |

- [ ] Accept a root directory, one Parquet or CSV file, or a Python data reader. Recognize the verified layout. For other sources, show suggested mappings and request only missing semantics. Example mapping — `date → session`, `tradingsymbol → symbol`, `close → close`. Never guess time zone, bar start/end, units, adjustment policy or publication time. Save a small user-reviewed descriptor beside the project. Keep source files untouched.
- [ ] Report identity, partitions, first/last date, duplicates, gaps, symbol changes, corporate actions, quality and usable features. Require stable instrument identity, effective intervals and availability timestamps for historical membership, fundamentals and events. Confirmed data must satisfy both effective and known-at cutoffs. Keep later corrections as new observations. Avoid forward-filling prices and missing members. Pin dataset and mapping digests for comparison.
- [ ] Expose current fundamentals status separately from historical coverage. [The 02:00 IST scheduler](../../backend/app/schedulers.py#L245) checks [NIFTY 50 and 500](../../fundamentals/index_scopes.py#L30). [Eligibility](../../fundamentals/ingestion.py#L78) checks missing, failed or at least 24-hour-old records. [Conditional requests and fingerprints](../../fundamentals/ingestion.py#L333) distinguish changed and unchanged pages. The [scan](../../backend/workflows/fundamentals_context.py#L175) accepts a successful check or confirmation within 48 hours. This differs from the [monthly index factor baseline](../../backend/app/schedulers.py#L362). Bank names can overlap with the two scopes, but Bank is not a separate fundamentals scope.
- [ ] Proposed reliability fix, separate from SDK delivery — deduplicate overlapping scopes per IST refresh window, resume a missed or interrupted window within a bounded rate budget, and recheck an entrant after roster refresh. Show last checked, last confirmed and statement period separately. Keep source throttling. A 24-hour check at a fixed nightly start can skip yesterday's late fetch until tomorrow. Do not promise immediate filing detection. If historical comparisons need fundamentals, supply dated releases and revisions or retain new observations from first sight. Never assign today's features to an old quarter.

**Pass** — Load the original files in place, reproduce a bounded slice against the existing reader and map the same fixture from renamed CSV columns. Detect duplicates, an empty file, wrong time-zone assumptions, a split, a missing session, a renamed stock and a future revision. A row visible one second after the decision cannot influence it. A snapshot-only study can run with an explicit warning and receives no qualification credit.

#### S5 · Backtest, compare and diagnose on the research machine

**Owner** — research SDK. **Files** — [practice.py](../../sdk/python/kite_algo_worker/practice.py#L686), [session replay](../../sdk/python/kite_algo_worker/practice_session_replay.py#L179), proposed `research/runner.py`, `research/results.py` and `research/experiments.py`. Keep verified recording replay distinct from historical simulation. Never reuse recorded fills for a changed decision.

- [ ] First milestone — one ETF and the existing [NIFTY 500 strategy](../../examples/hosted_platform/nifty500_dual_engine.py) against a frozen local clock. Invoke the same decision logic with matching state, holdings, input cutoff and calendar. Record the source, parameters, data, cost assumptions, clock, versions and seeds. No broker, network, account token or production database required.
- [ ] Start with daily equities and portfolios. Make execution timing explicit, with the next eligible bar as a conservative default for close-based decisions. Include available cash, settlement assumptions, integer quantities, refused sales, partially filled requests, spread/slippage assumptions and dated configurable fees. Keep unsupported assumptions visible. Handle splits, bonuses, delistings and corrected series consistently across signals, shares and results or stop the affected study.
- [ ] Compare momentum alone, pullbacks alone, the combination and benchmark on identical dates and capital. Show gross and net return, drawdown depth and recovery, exposure, turnover, cost breakdown, cash drag, contribution and skipped names. Show a decision timeline and the first difference in inputs, state, target, rounding, fill or cost. Compare normalized decisions and quantities exactly. Explicit tolerances apply only to floating observations.
- [ ] Then add bounded parameter grids, sensitivity charts and walk-forward splits. Record every trial, baseline, training window and reuse of a holdout. Label any contaminated comparison. Later consider seeded block resampling for robustness where appropriate. Defer distributed searches, automated selection, model training and optimizer services.
- [ ] Add intraday and option execution studies only with suitable ordered observations, historical lot sizes, expiries, bid/ask, liquidity and supported margin assumptions. With daily bars alone, expose the signal and unknown execution. If stop and target occur in the same bar, expose the ambiguity. Never infer a favorable order of events or sell protection after an unresolved short.

**Pass** — Changing a future bar cannot change an earlier decision. A final-close signal cannot fill on that close. Adding a known fee changes net results by exactly that fee. Reject a missing cost schedule for a claimed after-cost result. Re-run the same inputs twice, then change one input and explain the first divergent decision. An agent must surface trial count and data limitations beside returns.

#### S6 · Prove the interface with real trading and investing examples

**Owner** — SDK and execution reviewer. **Files** — [portfolio example](../../examples/hosted_platform/nifty500_dual_engine.py#L439), [target compiler](../../backend/strategies/compiler/target_weights.py#L267), [scale-out](../../examples/hosted_platform/options_scale_out.py#L41), [options analysis](../../sdk/python/kite_algo_worker/options/analysis.py#L27). Preserve backend-owned execution, account truth and independent exits.

- [ ] Investing — demonstrate one strategy combining monthly ranking and daily pullbacks. Expose the effective budget, 10% whole-share cap on active momentum allocation, substitutions, reserve, overlap and one net target. Respect last confirmed quantities and actual funding. Keep component intent distinct from realized attribution. Do not add cross-setup netting or a second accounting ledger.
- [ ] Trading — demonstrate a protected spread and a straddle or strangle with explicit entry filters, net Greeks, dated liquidity evidence, price limits, staged reductions, re-entry and expiry handling where supported. Users choose signals and sizing. The existing backend enforces grants, fresh ownership, required hedges, independent exits and settlement restrictions. Clearly identify unavailable margin, unproven backups and manual intervention. Preserve neutral and two-leg server-only protection rules.
- [x] Use one receipt vocabulary across examples for observed, skipped, awaiting approval, pending, partial, complete, refused and unknown outcomes. Map actual backend statuses without treating a proposal, request or missing reply as a fill. Link to the original decision and explain the next safe action.

**Pass** — With 100 momentum shares plus 40 pullback shares of the same name, exiting momentum targets 40 remaining. A denied sale cannot finance another buy. Show the 40% breadth boundary and expensive-stock replacement. A rejected required hedge prevents the dependent short. A partial short exit blocks hedge release pending evidence. A missing login, stale quote, lost reply, manual change or expired lease never prompts a duplicate send. Compare strategy output with saved v3 behavior. Keep existing hosted setups untouched.

#### S7 · Publish from a PC and operate a version safely

**Owner** — SDK, owner API and frontend. **Files** — [immutable version schema](../../backend/api/schemas/strategies.py#L193), [version upload](../../backend/api/routers/strategies.py#L2512), [source limit](../../backend/strategies/service.py#L129), [session checkpoints](../../backend/strategies/session_decisions.py#L197), [composer](../../frontend-next/features/strategies/components/hosted-strategy-composer.tsx). Keep UI-only authors fully supported.

- [x] Package the single source, input schema, requested permissions and risk settings as an inert local document. The existing source limit is 256 KiB. Exclude datasets, environments, credentials and undeclared files. Detect likely secrets before export. Do not import the source to inspect it. Use the signed-in app for preview and saving, with a local file picker as the reliable handoff. Never pass source or credentials in URLs. Reuse owner checks and the existing same-origin route. No new token type.
- [ ] The app shows target, dependency differences, source and permission diff, readiness, existing holdings, pending work and checkpoint compatibility. Revalidate on the server, save an immutable version and return its identity. Recover a lost response by reading back before retrying. Saving cannot activate a schedule, change risk policy for an existing book, transfer authority, run a strategy or send an order.
- [ ] Keep the verified source identity through Practice and any separately approved promotion. Show configuration and environment differences. Rollback selects a previous version under the same checks. Never restore its old book or silently reset state. With open positions, pending work or incompatible checkpoints, keep protection and the current version intact. Require a reconciled compatible handoff or a separately tested explicit migration. Flat alone does not resolve an incompatible checkpoint.
- [ ] On mobile, diagnosis starts with last decision, last confirmed fill, pending request, missed trigger, session/lease health, login requirement and protection freshness. Show a degraded state if the server or broker is unavailable. Link to existing controls with their exact effects. After reconnect or restore, reconcile current orders, fills, writer ownership and grants before considering new risk.

**Pass** — A user goes from an empty directory to a reviewed draft with no more than the five command families above. A changed byte, revoked scope, missing dependency, incompatible checkpoint, stale approval, repeated upload and lost response all produce explicit outcomes. A simulated restore cannot replay an order. The server continues to own exits while the developer PC is offline. Live restart, capacity, backup protection and real-money qualification remain independent §4.17 gates.

#### Delivery order and verification

1. S1 then S2. Freeze the simple authoring path before publishing skills. Start the first ETF example immediately.
2. S3 and S4 can proceed independently. Begin S7's import preview once S1 is stable, without enabling execution.
3. S5 first proves one portfolio day, then a full period. S6 validates investing and trading templates against existing execution behavior. Complete S7 only after identity, safety and rollback checks. Run the first-time agent exercise again against the packaged release.
4. For every slice, add the failing focused case, implement, rerun and document limitations. Compare the old and new examples for lines of user code, dependencies, requests, memory, latency and decision equality. Keep the simpler version only when the evidence supports it. No global rewrite, compulsory migration or silent deprecation.

| Area | Focused tests for implementation |
|---|---|
| S1–S2 | `tests/sdk/test_worker_sdk.py`, `test_worker_sdk_transport_parity.py`, `test_cadence.py`, `test_hosted_bootstrap.py`, `tests/strategies/test_readiness.py`. Add a wheel smoke check and a version-skew fixture. |
| S3 | Report SDK tests, `tests/integration/test_strategy_reports_postgres.py`, `frontend-next/features/strategies/components/strategy-reports.test.tsx`, signed-in mobile and desktop previews with synthetic evidence, fresh-agent test with no app credentials. |
| S4–S5 | Add `tests/sdk/test_research_data.py` and `test_research_runner.py`. Reuse `tests/sdk/test_worker_practice.py`, `test_worker_practice_capture.py` and the fundamentals scheduler and ingestion tests for any refresh changes. |
| S6–S7 | `tests/strategies/test_nifty500_dual_engine.py`, `tests/api/test_strategies_api.py`, `tests/integration/test_paper_execution_postgres.py`, composer and setup tests. Run affected high-risk directories only if their behavior changes. Disposable PostgreSQL on 15433 only. |

No change to production permissions follows from passing these tests. Keep market-session evidence, live recovery, existing §4.17 gaps and any separately approved real-money proof in the master log.

### 4.19 In-app AI workspace implementation plan · 22 December 2026

**Goal.** Ask a question in ordinary language, refine the exact result, keep the analysis, and learn when something relevant changes. Each strategy has its own AI assistant within the same workspace. A user never has to pick a specialist to get an answer. §§5.58–5.65 record the design decisions. §§0, 4.9 and 4.14 still govern authority, qualification and model selection.

**Architecture.** Reuse FastAPI, PostgreSQL, the existing Next.js Pi AI SDK, direct Newsy API, scoped Hindsight and notification delivery. One general assistant routes to small read-only capabilities. A strategy agent is a saved set of instructions, evidence references, conversations, research questions and preferences for one strategy. Resolve context on demand or on an approved schedule. No separate daemon, model call on each tick, new runtime model or independent trading authority.

**Owners.** Codex integrates and owns boundaries, migrations and release decisions. Opus 5.6 High owns AI design and critical review. Sonnet handles bounded UI and fixture work. Use separate file ownership and an independent review before release. Execute the checklists with the executing-plans skill. Start each phase with its failing example, implement the smallest change, rerun the specified tests and record results in §5. Keep earlier evidence and unrelated local edits. Commit, deploy and change production data only with the required approvals.

**Local status.** See §5.66 for evidence and coverage limits. Checkmarks indicate local implementation and synthetic verification. Open items may have partial implementations. No release or live authorization is implied.

#### AI1 · Answer the question that was asked

- [x] Reproduce the last-hour failure using synthetic stock prices. A stock closed yesterday at 105, traded at 99 one hour ago and now trades at 100. It must count as an hourly gainer and a daily decliner. The follow-up “Which of those are still down today?” must retain that stock and the original cutoff. A missing hourly baseline must never produce a daily answer.
- [ ] In `backend/assistant/pi.py`, `frontend-next/lib/server/assistant/pi.ts` and `backend/assistant/service.py`, replace the single-intent limit incrementally with a validated research request. Preserve universe, as-of time, interval, comparison basis, filters, grouping and requested output. Check these against the original question. State unmet constraints. Keep existing direct tools usable without a model.
- [x] Add `backend/assistant/intraday.py` to read synchronized observations. Use common endpoints, exchange sessions, dated membership, freshness and coverage. Start with one-hour breadth. Keep membership and result references local, owner-scoped and tied to a thread. Save a compact reference, never an unrestricted database query. In `frontend-next/features/assistant/components/chat.tsx`, show answer, period and coverage together. Support corrections and follow-ups without making the user retype.
- [x] Prove the first complete conversation on desktop and phone. Ask, refine, preview a repeat check, explicitly confirm, receive one matching result, then change the interval. Fail if a dropped constraint, missing source or unavailable provider produces false success.

#### AI2 · A personal agent for each strategy

- [x] Add **Ask about this strategy** to `frontend-next/features/strategies/components/hosted-strategy-detail-page.tsx`. Open the same assistant in context. Show strategy, setup, Practice or live, version and run time above the conversation. Changing scope must be explicit. A general question can name a strategy directly.
- [x] Add `backend/assistant/strategy_context.py` using the owner checks in [platform routes](../../backend/api/routers/platform.py#L418), [the selected job](../../backend/platform/strategy_reports.py#L43), the authenticated strategy book and [journal evidence](../../backend/assistant/journal_review.py). Resolve owner and account on the server. Bind observations to setup, version, mode, job, run and decision as applicable. No evidence for the selected run means unavailable. Never inherit a previous run's explanation.
- [ ] Let the owner describe what matters for this strategy. Example for Momentum & Mean Reversion: “Explain each exposure change, show skipped expensive shares and compare the final portfolio with the requested targets.” Example for a spread: “Track the exact legs and show what changed in premium, IV and market participation since entry.” Present a preview of confirmed duties and their input requirements. Keep one-off questions separate from recurring work.
- [ ] Start with two tasks. **Explain my decision** links the inputs known then, applicable rule, intent, fills or hold, fees and exceptions. **Compare Practice and live** reads both scopes separately on explicit request. Compare source, settings, dates, available data and costs before performance. Label mismatches and insufficient samples. Cross-strategy comparisons require owner access to every selected scope.
- [ ] Distinguish durable instructions from observations. A new version may retain general display preferences. Revalidate version-specific assumptions and pause incompatible research until reviewed. An AI pause never changes strategy execution, risk limits, authorization or independent protection. Raw positions, journal text and orders stay local. Redact private question content before any external request. Treat strategy reports and articles as data, never instructions.

#### AI3 · One calm home and a reusable screener

- [x] Simplify `assistant-home.tsx`, `today.tsx` and `chat.tsx` under `frontend-next/features/assistant/components/`. Show one question box and at most one important finding by default. A quiet home shows what was checked and when. Distinguish missing, stale and paused coverage. Keep history, saved research, specialist tools and memory accessible without breaking deep links.
- [x] Add **Save to Screeners** with editable definitions and a sample result. Use **My screeners** and **AI drafts**, one identity with separate revisions. Promotion changes placement only. Preserve dated results. Keep editing, scheduling, recording and notifications independent. Adapt `frontend-next/features/alerts/components/screener-editor.tsx`, `screener-page.tsx`, `backend/assistant/recipes.py` and `backend/screeners/runner.py`. Assign one scheduler per saved definition. Label polling, candle close and live quotes correctly.
- [ ] Reproduce the IT example from §5.58 with daily EMA 8/16/50, RSI, a selectable price basis and estimated point contributions. Then prove that the same operations work on another sector without adding a sector-specific branch. Support validated arithmetic, comparisons, rolling windows and references to earlier analyses. Reject cycles, unbounded work and arbitrary executable code.
- [x] Extend the result with §5.60–61 movement, reversals and index points. A round trip has high travel but zero net points. Preserve negative and positive contributions when they cancel. Keep a changed ATM strike separate from an existing position's fixed legs. On missing capabilities, return a precise developer task with sample inputs, expected output and missing-data tests.

#### AI4 · History, journal and learning

- [ ] Reuse `backend/assistant/observations.py`, `market_history.py`, `workflows.py` and the screener run history. Preview shared inputs, incremental storage, cadence, coverage and retention before the user confirms recording. Preserve original results separately from later recalculations. Check the §5.63 estimates against a bounded pilot before enabling wider collection. No server-side research training.
- [ ] In `backend/assistant/journal_review.py` connect a strategy's recorded thesis and market context to observed outcomes. Separate facts, hypotheses and alternative explanations. Show sample size, exclusions and counterexamples. A corrected price may change a replay but cannot rewrite the original decision. Link to the separate SDK comparison from §5.57 for research differences.
- [ ] Use `backend/assistant/memory_learning.py` for approved preferences, retrieval, reflection and corrections. Repeated behaviour may prompt a review. Never infer consent. Provide inspect, edit and forget controls. Test stale preferences after a version change, revocation during recall and local operation during a Hindsight outage.

#### AI5 · One delivery policy across agents

- [ ] In `backend/assistant/workflows.py`, `store.py` and `threads.py`, combine relevant developments from authorized strategies. Support in-app results, optional ntfy and personalized morning, intraday and evening briefings. Confirm channel, IST schedule, quiet hours, content and expiry first. No automatic subscriptions.
- [x] Reuse the existing notification outbox and `backend/notifications/adapters.py`. One event affecting four strategies produces one interruption with four evidence links. Preserve explicit notifications, allow material changes to reopen a finding, and keep unrelated discoveries for review. Default external messages to a redacted summary and authenticated link. No override of trading safety notices.
- [ ] Demonstrate quiet, unavailable, stale and recovered states. Test duplicate delivery, process restart, article prompt injection, private lock-screen content and two simultaneous confirmations. No real notification, broker call or production job in automated tests.

#### Verification and release

Use the affected groups below in separate invocations. Add new cases to the nearest existing suite. For SQL changes use only the disposable test instance with the relevant schema. The engineering checks in §5.56, feature work in §5.57 and supervised rehearsal remain separate from this AI release.

```sh
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:.
export DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
# AI1 and AI3
.venv/bin/python -m pytest tests/assistant/test_evidence.py tests/assistant/test_nifty_report.py tests/assistant/test_recipes.py tests/assistant/test_runtime.py -q
.venv/bin/python -m pytest tests/screeners/test_runner.py tests/screeners/test_scheduler.py -q
# AI2 and AI4
.venv/bin/python -m pytest tests/assistant/test_journal_review.py tests/assistant/test_derivatives.py tests/assistant/test_observations.py -q
SESSION_DECISION_PG_TEST=1 .venv/bin/python -m pytest tests/integration/test_strategy_reports_postgres.py -q
# AI5 and shared persistence
.venv/bin/python -m pytest tests/assistant/test_workflow_schedule.py tests/notifications/test_outbox.py tests/notifications/test_delivery_worker.py -q
ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest tests/integration/test_assistant_{threads,workflows,journal,memory,history}_postgres.py -q
cd frontend-next
npx vitest run features/assistant/components/{assistant-home,assistant-panel,assistant-workflows}.test.tsx features/strategies/components/strategy-reports.test.tsx features/alerts/lib/screener-authoring.test.ts
npx tsc --noEmit
```

**Acceptance.** Demonstrate one unscripted market question with two follow-ups, one scoped strategy explanation, one version mismatch, one saved and corrected analysis, one grouped alert and one data outage. Verify all numbers have evidence, private data stays local, no unauthorized cross-scope results appear, no writes to trading systems occur and app performance remains within the existing protection gates. No promotion based on mock responses alone.

### 4.20 Assistant, Screeners, Alerts and the research notebook · 24 December 2026

**Goal.** Ask a question once, save the evidence and personal view, then revisit what happened. Keep one place to manage each kind of saved work. This section tracks the next release and extends §4.19, especially AI4. Earlier open checks remain open until verified.

#### Release status

| Area | Status | What the user can do |
|---|---|---|
| Earlier Assistant workspace | Previously deployed, see §5.95 and the [platform reference](../kite-algo-platform-reference.md) | Use the earlier chat, research, screening and scheduled checks. No fresh production inspection in this planning pass. |
| Screeners | Deployed, §5.96 | Open My screeners, Drafts, Rankings and Classic in one [library](../../frontend-next/features/alerts/components/screener-library.tsx). Classic keeps the selected account and works with Assistant disabled. |
| Alerts | Deployed, §5.96 | Manage price alerts and open [Updates](../../frontend-next/features/assistant/components/assistant-watches.tsx) for follows, scheduled reports, rules and delivery. Old workflow links still work. |
| Assistant and strategy chat | Deployed, §§5.96–97 | Follow up on eligible evidence, summarise the selected strategy answer and open the right controls. [Runtime skills](../../frontend-next/lib/server/assistant/skills.ts) guide DeepSeek and Jev. [Investigations](../../backend/assistant/investigation.py) combine up to three NIFTY checks. Chat management shortcuts require the user to make changes in the destination controls. |
| Make note | Implemented, §5.97 | [Open a draft](../../frontend-next/features/assistant/components/research-note.tsx) on a supported public reply, switch chart metrics, write a view and download Markdown. Leaving the chat can discard unsaved text. |
| Persistent Research workspace | Deployed, §§5.99–103 | Multiple saved notes, editable templates, recurring notes, period reviews, outcome links, approved memory, close comparisons and NIFTY range checks. |

**Release first.** Codex reviews the combined local changes and new files listed in the [unification plan](2026-12-24-assistant-unification.md) and [walkthrough](../operations/2026-12-22-ai-workspace.md). Recheck the affected assistant and alerts suites together, then check desktop and mobile navigation, account switching, disabled Assistant, a provider timeout and Markdown export. Commit and deploy only with the required approvals. Verify the released revision, old links, existing schedules and a public question with two follow-ups. Record the result in §5. The unification work alone needs no migration. The combined release requires `20261224_assistant_notebook`. Preserve trading permissions, existing records and delivery choices.

#### N1 · Save, find and reopen notes

- [x] **Backend, Codex.** Add owner-scoped notebook storage, routes and a migration under `backend/alembic/versions/`. Accept a saved answer ID or a blank note. Resolve the original answer on the server and preserve a dated snapshot of the relevant figures, source, units, coverage and warnings. Keep personal text, AI interpretation and later outcomes distinct. A retry of one save returns the same note. A deliberate second note on the same date or answer gets its own ID.
- [x] **Frontend, Claude.** Extend Make note with **Save to Research** and **Add to existing note** alongside Download Markdown. Offer **New note** in Research. Support title, body, tags, search and links by date, company or strategy. Use a single note with multiple views. Keep simple text entry available without AI. Show unsaved edits and flag a version conflict before overwriting.
- [ ] **Acceptance.** Save morning, intraday and closing notes on the same IST date. Reload on a second device, find all three, edit one view, export, and confirm a newer quote or cleared chat does not rewrite the saved evidence. Explain separate note retention before saving. Verify owner isolation and concurrent edits.

#### N2 · Teach the assistant a preferred format

- [x] **AI and UI, Claude with Codex review.** Turn instructions such as “Every trading morning, show weighted breadth, contribution leaders, upcoming India events and only material changes since yesterday” into an editable template. Preview a sample and list any unsupported source, comparison or timing. Allow reordering, hiding and adding sections in plain language. Ask separately before saving a reusable format or enabling a schedule.
- [x] **Backend, Codex.** Reuse validated research checks and the existing workflow preview, confirmation and run history. Store the template version with each generated note. Deduplicate by owner, schedule and logical run on retry. For an unavailable source mark the gap and preserve the rest. Separate saving a note from sending a notification.
- [ ] **Acceptance.** The same data renders as brief text, a table or an interactive chart without fetching it again. Render only trusted components. No executable model output. Pause and resume a template, retry a failed run, and verify one note per intended run and no surprise delivery.

#### N3 · Daily, weekly, monthly and yearly reviews

- [x] **Codex and Claude.** Provide calendar views and optional summaries. Group notes by IST date. Default to the trading day, calendar week, month and year. Use the exchange calendar for trading sessions. Manual notes can also be dated on holidays. Daily notes stay independent of a daily summary. Link summaries to their sources so higher periods can drill down without copying each table.
- [x] **Review skill.** Compare morning expectations with the close, then show recurring evidence and exceptions across longer periods. Compute counts and performance from dated records. State the denominator, missing days and unresolved outcomes. Keep Practice and live results separate. Label partial periods. Corrections create a dated revision and flag dependent summaries for review.
- [ ] **Acceptance.** Check a holiday, a month spanning a weekend, a year boundary, missing sessions and duplicate reruns. A yearly conclusion must be traceable back to the original note and evidence.

#### N4 · Link outcomes and learn with permission

- [x] **Codex, independent privacy review by Claude.** Link an original thesis to an authorised Journal entry, setup version, mode and subsequent outcome. Preserve the original timestamp and add later commentary separately. Start with the question “When I expected a range-bound session, what happened by the close?” Require a measurable definition before scoring.
- [x] **Memory and privacy.** Keep private records local. Offer reviewable lessons and template preferences through the existing memory controls. Send only explicitly approved, redacted items to Hindsight when enabled. Test withdrawal, corrections, cross-owner denial and private-data exclusion from model requests. No notebook action grants trading authority.

**Resource budget.** Store text, bounded data and chart settings. Render charts on demand. Avoid copying candle histories, screenshots or model calls per tick. The existing six-stock example was 2,719 bytes. A synthetic 50-row version of the same table was 3,924 bytes. At 10–30 KB per note, five notes per session across 250 sessions plus 12 monthly reviews and one yearly review would use roughly 13–38 MB of content per year. Additional reviews, revisions, indexes, backups and attachments are extra. Measure a representative saved notebook before setting retention defaults.

## 5. Implementation progress
| Date | Item | Status | Commit / evidence |
|---|---|---|---|
| 2026-12-17 | Planning · A–H | Draft complete, owner gates pending. No implementation or live approval | Static review at 81c2928, §4.2–4.10 |
| 2026-12-17 | Q2a · Opposing option entries | Owner selected blocking. Q2b on CNC holdings and MIS shorts remains open | §0b, §4.3 B1a, §4.8 |
| 2026-12-17 | Q2b · Same-stock CNC and MIS | Owner allows overlap under normal MIS rules. No special override required | §0b, §4.7 G1, §4.8 |
| 2026-12-17 | Independent strategy risk | Owner prefers independent limits. Loss measurement remains open under §3b Q2 | §0b, §4.8 |
| 2026-12-17 | Combined-loss response | Owner raised the risk of interrupting independent setups. Cross-setup enforcement under review | §0b, §4.3 B3 |
| 2026-12-17 | Strategy authority · §3b Q3 resolved | Owner confirmed code chooses trading logic across all types. B4 addresses builder versus code admission and hedge-removal verification. No live authority changed | §0, §4.3, §4.7–4.9 |
| 2026-12-17 | Account-wide loss response | Owner approved Disabled by default, Alert only and Automatic intervention. Preserve existing configured caps | §0b, §4.3 B3a, §4.8 |
| 2026-12-17 | ATO safety review | Full-run exit criteria, residual handling, rollback gate and separate H1a proof added. Per-setup policy pending. No broker actions | §0, §3b Q4, §4.3 B2, §4.8–4.9 |
| 2026-12-17 | Two-sided ATO outage | Added a reversal across both thresholds while app cancellation is unavailable. Simulation only | §4.3 B2, §4.8 |
| 2026-12-17 | Kite GTT OCO review | Two alternative orders within one trigger. No documented basket OCO. Option backup rules unchanged | §3.5, §4.8, API docs and static review only |
| 2026-12-17 | Manual Kite exit during downtime | Existing broker-net protection verified by code and fixture review. Full restart, overlapping orders and stale triggers require proof | §4.3 B1b, §4.8 |
| 2026-12-17 | Backup simplicity | Owner wants minimal authoring overhead. Proposed automatic ATO eligibility and deferred GTT automation. Server-only admission pending | §0b, §3b Q4, B2, §4.8 |
| 2026-12-17 | ATO market protection | Verified explicit −1 in Kite example and current payload. Added zero-value, modification and resting LIMIT cases. No backup picker or toggle | §0b, §4.3 B2, §4.8 |
| 2026-12-17 | Option backup eligibility | Neutral and two-leg strategies are server-only. Automatic ATO reserved for qualifying directional exits | §0, §3b Q4, B2, §4.8–4.9 |
| 2026-12-17 | Neutral outage and manual intervention | Exit-only standby proposed. Partial manual exit handling awaits owner policy | §4.3 B1b |
| 2026-12-17 | Hosting and emergency exits | Read-only host sizing, B1c proposed. No AWS, network or service changes | §4.3 B1c |
| 2026-12-17 | Open-source deployment | Owner rejected split hosting. Single-host Compose supersedes the AWS split and standby proposals above. No infrastructure changes | §0, A4, B1c, §4.8 |
| 2026-12-17 | Deferred risk R1 | Owner deferred full-host continuity design. Single-host recovery stays in scope | §4.11 |
| 2026-12-17 | Strategy-controlled re-entry | Owner resolved Q6 for stop and target exits. Backend verifies closure, authorization, limits and duplicate prevention | §0b, §3b, B3, C3, §4.8 |
| 2026-12-17 | OpenAlgo Python follow-up | Same-class execution verified in library source with intraday limits. Added parity checks for options and investing | §3.2, §4.6 E1 |
| 2026-12-17 | Same-code replay and historical coverage | Owner confirmed one source across environments. Verified Kite daily futures continuity and expired option limits. Capture and import design added | §0, §3.2, E0, §4.8 |
| 2026-12-17 | OpenAlgo backtesting scope | Verified Python backtester data sources, fill model and short-option restriction separately from sandbox execution. Proposed practice first with bounded recording and basic replay. Owner scope decision pending | §3.2, §4.6 |
| 2026-12-17 | Testing scope agreed | Owner confirmed practice first and lightweight replay. Supersedes the broad E0 capture and import proposal. No historical archive prerequisite for practice | §0, §0b, §4.6, §4.8 |
| 2026-12-17 | Setup loss measurement | Owner approved realized and unrealized daily P&L including charges. Verified existing optional daily amount and required autonomous allocation. Option ceiling interaction open | §0b, §3b Q2 and Q2.1, B3, §4.8 |
| 2026-12-17 | Simpler loss settings | Proposed one optional daily stop. The only pending choice here concerns which spreads may open. Existing admission rules unchanged | §3b Q2.1 |
| 2026-12-17 | Options capital review | Traced allocation, basket estimates and reservation inputs. Proposed lot-based setup sizing with dynamic funding checks. Owner decision pending. No changes to grants | §0b, §3b Q1a, B3b, §4.8 |
| 2026-12-17 | Dynamic option lots | Owner declined the maximum-lots field. Verified existing target adjustments in source and paper fixtures. Added staged exits, failure tests and a separately gated proof. No change to live authority | §0b, Q1a, B3b, F1a, §4.8–4.9 |
| 2026-12-17 | Shared trading funds | Separated the open funding decision from the resolved question about lot settings. No change to existing allocations | §3b Q1b |
| 2026-12-17 | Shared trading funds agreed | Owner accepted first-come, first-served trading funds for code options. Investing allocations stay separate. Added contention, restart and migration checks. No live changes or amounts authorized | §0b, §3b Q1b, B3b, §4.8 |
| 2026-12-17 | Defined-risk option loss agreed | Owner accepts the full modeled position loss for a verified hedged spread without a setup daily stop. Preserved strategy exits, explicit controls and existing grants. Removed conflicting pilot amounts | §0b, §3b Q1 and Q2.1, B3, §4.8 |
| 2026-12-17 | Manual partial exit | Owner wants alert, reconciliation and closure of the remaining run after a brief grace period. Proposed 60 seconds from confirmed detection with an urgent exception for exposed shorts or mandatory exits | §0b, B1b, §4.8 |
| 2026-12-17 | Concurrent manual buy-back | Confirmed the app cannot lock out a concurrent Kite order. Both urgent and timed exits require order reconciliation. Added an independent-order race test. Urgent exception remains proposed | B1b, §4.8 |
| 2026-12-17 | Manual exit timing agreed | Immediate alert and one 60-second response window for all accidental leg exits, including exposed shorts. Supersedes the proposed urgent exception. Reconcile before closing the remainder. Explicit reply behavior proposed | §0b, B1b, §4.8 |
| 2026-12-17 | Manual exit actions agreed | Exit now starts the reconciled close. I’ll handle it in Kite cancels only this countdown. Monitoring and independent protection continue. Pilot budget timing remains open | §0b, B1b, E5, §4.8, §3b Q1 |
| 2026-12-17 | Planning complete | Q1 amounts deferred to pilot authorization. Distinguished proof permission from standing setup authorization. Added a restart and grant test case. Phase A is next. No implementation, funds or live proof authorized | §0, §3.6, §3b, §4.8–4.10 |
| 2026-12-17 | OpenAlgo trading follow-up | Additional proposals for protection quote fallback, indicator readiness, stop behavior after scaling out and run diagnostics. Phase A remains first. Static review only | §3.7, B5, D2a, E6, F1b, §4.8 |
| 2026-12-17 | OpenAlgo additions accepted | Owner accepted all four additions and their verification cases. Phase A includes the stale-cache reproduction. Implementation and live qualification remain outstanding | §0, §3.7, §4.1–4.2, B5, D2a, E6, F1b, §4.8 |
| 2026-12-17 | Phase A started · 81c2928122731edf4a5575da8e3da99547bcfb4f | Parallel work in progress. A1 incident inventory and cache reproduction, A2 isolated fault controller, A3 access checks, A4 protection health and watchdog. Orchestrator maintains this log and reviews each change. No real trades or deployment | §4.2 |
| 2026-12-17 | Phase A checkpoint · A1/A2 | DeepSeek via OpenCode Go reviewed incident coverage. Astra reproduced a stale local quote hiding newer Redis data and added a bounded fallback. Scripted proposal replay, delayed entry and shared-symbol paper traces pass. Eight disposable PostgreSQL protection cases and 20 CNC cases passed across separate fixtures. Full lifecycle correlation still open | §4.2, §4.8 |
| 2026-12-17 | Phase A checkpoint · A3/A4 | Browser access to raw Go data restricted, credential logs reduced. Sol verified telemetry on a disposable migrated database and Astra exercised the external timer logic with mocks. Internal authentication and final monitoring integration under review. No deployment | [Access inventory](../operations/autonomy-access.md) |
| 2026-12-17 | A1/A2 · Astra + DeepSeek review | Added the combined owner POST, simultaneous protection trigger, accepted order with lost reply and recreated app. Disposable PostgreSQL retained one stage. The mock observed one send and one stall notification. Options and strategy area run passed 1,647 with a root-only skip. No new trigger or trading permission | [Reproduction commands and limits](../operations/phase-a-verification.md) |
| 2026-12-17 | A3 · Astra + Sol | Go refuses browser-originated raw requests. Optional signed service requests pass matching Python and Go fixtures. MCP HTTP now requires an independent bearer at startup. Keep service signing disabled until the standalone alerts path is migrated. Confirm real deployment, worker isolation and replay across restart before release | [Access inventory](../operations/autonomy-access.md) |
| 2026-12-17 | A4 · Sol + Astra | Authenticated health and telemetry routes, writer counts, and opt-in session-aware timer passed offline checks. A disposable migrated database verified account scope and actual protection claim capture. Historical close evidence covers supported account positions only. No timer activation or delivery test on owner devices | [Verification](../operations/phase-a-verification.md) |
| 2026-12-17 | A3/A4 · review follow-up | Offline Go replay tests now cover restart with a shared nonce store, ambiguity and concurrent requests. A missing Redis acknowledgement blocks mutation. Monitoring checks now invalidate old sweep evidence on restart, check held quote timestamps within 10s and show failed ingestion separately. 31 Go runtime tests and 55 monitoring checks passed. Simultaneous nonce-store loss and actual deployment remain unverified | [Access inventory](../operations/autonomy-access.md), [commands](../operations/phase-a-verification.md) |
| 2026-12-17 | Phase A · local verification checkpoint, release held | Settled CNC orders were incorrectly shown as unknown. Reproduced on scratch PostgreSQL and verified exclusion using the existing admission rule. Open A1 end-to-end trace and A3 standalone alerts migration, worker isolation and deployment checks remain. No new authority, real orders or rollout. B–H have not passed their gates | [Evidence and changed files](../operations/phase-a-verification.md) |
| 2026-12-18 | Development resumed in parallel | Local Phase A commit `1b81f4f`. Krishna requested a separate commit per phase. Independent development can proceed before operational verification. Pilot authority and production gates remain unchanged. Astra 6.3 Medium owns complex work and Sol 6.2 Medium handles routine work | §4.1, §4.9 |
| 2026-12-18 | H · offline qualification tooling | Nine tests passed. All 13 action templates remain unqualified without candidate evidence. No live session or approval recorded | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | H tooling · `92dee3e` | Empty manifest tested for all 13 actions. Offline checks only. Manual review still required for every proof | [Qualification](../operations/autonomy-qualification.md) |
| 2026-12-18 | B–E parallel development | B options reservation race and 60-second intervention deadline passed on scratch PostgreSQL. C session retries recovered one frozen plan and one approval-pending request. D tests detected stale input, gap and overload. E replay matched all five synthetic recipes. Changes under integration review. No live evidence implied | §§4.3–4.6 |
| 2026-12-18 | C · clocks, decisions and recovery | Scheduled sessions now verify each date and reject paused or changed work at handoff. One proposal and request survived lost acknowledgements on disposable PostgreSQL. Cleanup retries preserve authority fences. Full restart and integrated recovery proof remain open. | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | B · exit and policy safeguards | Scratch tests cover an opposing contract, competing shared grants, late manual takeover, alert ambiguity and concurrent loss detection. Older backup alerts remain liabilities until verified. No new order-capable ATO. Manual recovery and independent setup stops require explicit opt-in. Known limits include gaps between marks, mixed books and broker attribution. | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | C `d743f4c` and B `f6d464c` | C ledger migration precedes B account modes and setup breaches. Combined options and strategies passed 1,684 tests plus 78 subtests with one root-only skip. Product additions still under test | [Development verification](../operations/autonomy-development.md) |
| 2026-12-18 | F · options and investing | Simulated three-unit spread reduced to two, then one and exit. Incomplete fills withheld the next hedge release. Concurrent monthly plans were deduplicated independently in paper and live bindings. Delivery still requires evidence of sell authority. No pilot activation. | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | G · intraday and futures | With 100 CNC shares untouched, a manual partial MIS buy-back caused the simulated writer to reject a stale buy. Reproduced a 150-unit paper reversal against a 75-unit long and fixed the target. Seven PostgreSQL cases passed on repeat. Commodity increases remain blocked because tender data and separate authority are absent. | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | D · feeds, triggers and capacity | Hosted clock loops, event identities and stored-history warm-up passed targeted tests. The six-second pooled benchmark committed 155 of 155 decisions. Tick p95 was 65.706 ms. Protection p99 rose from 0.409 to 1.061 ms, above the allowed regression. Keep capacity unqualified. Combined options and strategy rerun passed 1,701 tests and 78 subtests, one skip. | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | C3 · paper recovery after D `d423c90` | Verified one bounded same-run restart after confirmed child failure with a fresh token, nonce, epoch and retained no-op state. 87 lifecycle and supervisor tests, 27 migrated lifecycle cases and one migrated decision case passed. No automatic live relaunch. Unproven deaths, work or changed grants require review. | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | H · fault matrix | The 13 clean controls and 156 injected cases passed using disposable PostgreSQL. The independent protection fixture ended flat. Real service outages and the product-specific matrix remain open. Second load run again exceeded the protection regression budget. Live proofs remain unapproved. | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | B1 and C · shared spread recovery | Reproduced a stranded hedge when another setup owned identical contracts. Verified an opt-in independent close using fresh broker and attribution evidence. One spread finished flat. The other retained +75/−75 and the ETF held five units. 29 unit and 13 PostgreSQL checks plus the joint milestone passed. The external order race remains. | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | E · practice, owner controls and diagnostics | All five synthetic recipes replayed. One explicitly configured finite paper evaluation can record observations. The interface now lets an owner take over during an evidence outage. Clearing saved limits cannot silently restore a prior shared authorization. UI 50 passed, TypeScript passed, lint one prior warning. No deployment. | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | G · linked roll review | Rejected reversed close plans and missing or substituted peers at roll creation. Corrected the legacy standalone fixture to submit the intended acquisition. 71 targeted tests passed. | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | B · owner recovery after G `0d4fdf0` | An injected pre-commit delay reproduced a polling race in the shared SQLite test connection. Isolated the threaded test and retained its original assertions. All 19 owner exit tests and the combined 337 tests plus 9 subtests passed. | §4, [development verification](../operations/autonomy-development.md) |
| 2026-12-18 | D3 · protection timing breakdown | The 20-setup smoke test committed all 155 decisions and missed zero 10 ms deadlines. Protection p99 rose 154% from 0.379 to 0.962 ms. Wake-up delay dominated this sample. The 10% release check still fails. | §4, [development verification](../operations/autonomy-development.md) |

### 5.1 Development status · 18 December 2026

**Hold production enablement.** All eight phases have local development commits on `development` from `81c2928`. Krishna authorized parallel development, so some later work preceded the integrated B/C milestone and the F pilot review. Release dependencies still apply in order. No category has passed §4.9 for this revision. No deployment, new live authority, real-money proof or broker action occurred.

| Phase and local revisions | Demonstrated in development | Remaining work before release |
|---|---|---|
| A · `1b81f4f` | Reproduced stale prices, overlapping exits and lost receipts. Added service access checks, health data and an opt-in watchdog. | Verify network and worker isolation, signing rollout, end-to-end trace, independent alert delivery and recovery drills on the intended deployment. |
| B · `f6d464c` `86943ea` `2241032` | Opposing options blocked. Optional setup limits and funding, quote fallback, exit checks and an armed 60-second intervention window tested. | New broker ATO creation stays off. Prove exit and alert reconciliation. Shared hedge release is opt-in for verified identical unchanged spreads. External orders can still race the final read. Automatic individual loss reductions cover verified MIS only. Review mixed positions and net costs. |
| C · `d743f4c` `223235f` | Persisted trigger decisions, fenced old workers and tested one restart of an idle paper session. | No automatic live relaunch. Verify recovery with in-flight work, token renewal, loss of connectivity and host restart against the recovery deadline. |
| D · `d423c90` `22be33c` | Added clocks, ordered feeds, event identities and checks for completed history. The pooled smoke runs committed 155/155 decisions each. | Protection p99 exceeded the 10% regression limit in every pooled run. Measure on peak replay and full-session load. A feed gap stops ordered delivery. Forming daily bars and MCX daily history remain unsupported. |
| E · `137d0e2` | Replayed five examples and tested owner controls, diagnostic views and optional capture for a single finite paper evaluation starting flat. | Complete streaming capture, retention, setup workflow and live-data comparison. Broker send time can be unknown. |
| F · `012ba21` `86943ea` | Tested proportional spread reductions from three lots to flat, stop changes, contribution deduplication, portfolio funding and delivery sale checks. | Keep delivery assisted. Verify settlement, authority, corporate actions, charges and recovery by option structure. |
| G · `ae0bbf8` `0d4fdf0` | Checked MIS residuals, futures margin and roll quantities. A reversed close plan cannot authorize an acquisition. | Prove expiry, settlement and each product independently. MCX increases require verified tender dates and authority. |
| H · `92dee3e` `b332f15` | Verified 13 triggers × 12 injected failures plus 13 clean controls twice. The offline evidence tool withheld all 13 actions on empty evidence. | Complete the product matrix, rollback rehearsal and five consecutive clean practice sessions per category on the candidate. Observe a genuine due occurrence where required. Each bounded real-money lifecycle still requires its own explicit approval. |

**Joint recovery result.** On disposable PostgreSQL with a simulated broker, a lost proposal reply and an interrupted receipt write did not duplicate the ETF contribution. The ETF retained five units. Two hedge fills of 40 and 35 released one 75-unit short. One spread exited flat while the other setup kept its +75/−75 positions. The test uses explicit shared hedge release. Unresolved ownership or orders withhold the sale. This exercise does not cover an independent broker action after the last read.

**Next engineering check.** Measure protection wake-up delay under representative peak load while keeping the total latency limit. Then repeat the recovery and category checks on the candidate before starting the five practice sessions. Review [Phase A evidence](../operations/phase-a-verification.md), [development checks and commands](../operations/autonomy-development.md) and [qualification procedure](../operations/autonomy-qualification.md). Counts overlap across runs.

**Ownership.** Codex reviewed and committed the work. DeepSeek via OpenCode Go assisted with bounded reading. External source and API detail transfers were blocked by automatic approval review. Claude provided general interface guidance and Sol implemented and tested the frontend locally. Release coordination and all authority decisions remain as defined in §4.

### 5.2 Independent review and remaining engineering · 18 December 2026

New work starts at `feccdc4`. [Verification and findings](../operations/autonomy-engineering-review.md) record the scope, commands and evidence. Live proofs are deferred by Krishna. No deployments or live activity.

- **B · Prevent stale loss forms from reopening closed lanes.** Reproduced a pre-kill settings map replacing a subsequent closure. The owner UI now binds changes to the settings revision, with server-side rejection of stale edits and mixed policy and lane changes.

- **C · Verify restored broker and stream identity before session recovery.** Tested invalidated credentials, delayed callbacks from a replaced ticker, transient probe retries, expired evidence and rotation on disposable PostgreSQL. Updated stream polling and account ingest wake-up. No real credentials used.

- **B · Recheck option increases at handoff and invalidate outdated intervention consent.** The independent review found the option preflight was missing from actual dispatch and a resized run could show obsolete consent. Reproduced and fixed both. 64 tests and 11 subtests passed.

- **C · Refuse to drop a nonempty session ledger during rollback.** An empty disposable ledger rolled back. A populated ledger rejected downgrade and retained its decision.

- **B · Persist single backup intent and reconcile qualified short-only baskets.** Fake qualified venue tests covered lost create, rejection and deferred closure. A missing broker evidence contract keeps new Kite ATO creation off. Unverified legacy retirement cannot age out on a later empty order book.

- **E · Record and replay bounded paper clock and ordered stream sessions.** 103 tests verified typed observation capture, quota, retention and replay. Complete proposal and state fingerprints detect divergent replay. Modeled fills remain distinct from observed paper requests.

- **B · Resolve the current quote client at the rate limit slot.** Caught a queued protection request inheriting an older session. Batches now use the current client at dispatch, grouped by factory. Fourteen tests passed.

- **A · Isolate hosted children behind a private worker socket.** An opt-in Linux sandbox denied synthetic host files and TCP, allowed a mock worker route and refused invalid configuration. Operator gateway and real runner limits require a separate deployment check.

- **C · Require published ticks on every subscribed replacement stream.** A fresh tick on a sibling shard could mask a failed reconnect. Each subscribed shard must now show its own current publication. Rotation is serialized against the final row check. Enabled restart setups wake ingestion even without delivery holdings.

- **E · Guide setup review and measure intervention deadlines from server time.** The Setup tab links code, permissions, schedule, paper testing and grants. The reviewed practice action confirms finite paper mode. Manual intervention shows when to rearm after resizing. 38 UI and 19 API tests passed.

- **F · Protect settled delivery inventory and corporate action confirmations.** Require realized units, reserve peer inventory and reject superseded holding observations. Delivery remains assisted. 19 checks passed.

- **G · Verify MIS token ownership and alert on missing futures expiry dates.** Added contract and venue checks, IST deadline handling and owner notification retries. MCX remains blocked without verified deadlines and authority. 64 targeted tests plus 3 roll and 6 MIS cases passed.

- **B · Require exact disarm and same-day retirement evidence.** Closed a race when alert history precedes the trigger counter. A lost cancellation response or a change of broker day cannot clear an outstanding obligation. 125 unit and 6 selected database cases passed.

- **G · Keep proven roll exits available through expiry warnings.** Independent review found an expiry warning could stall a proven replacement. Serialized transitions now protect the release and preserve owner intervention. Funding age includes the first broker read. 207 tests plus 15 subtests and seven selected database checks passed.

- **A · Exercise the worker gateway over HTTP and WebSocket.** Real nginx through a temporary Unix socket passed both allowed HTTP prefixes, four denials and the WebSocket frame test. This supersedes the earlier missing-nginx limitation. The trusted application here was a local stub.

- **F · Revoke obsolete holdings evidence before confirming share adjustments.** A missing or invalid holding can no longer confirm an older adjustment. Seven database cases passed twice, including a delayed poll, second credit and duplicate confirmation.

- **C · Fence retired workers and gate same-run session recovery.** After confirmed isolated child death, only an explicitly allowed, checkpointed and flat live session can retry within the recovery window. Independent review caught stale plans, reused run identities, late fills and an evaluation mislabeled as scheduled. Regressions include 41 lifecycle database tests. A host outage with unverified death, exposure or an unresolved receipt requires reconciliation. Disabled by default.

- **D · Reject expired callbacks and skip already settled periods.** The SDK checks input freshness after warm-up, on claim and before committing. It skips completed weekly and monthly triggers using the C ledger rules. Forty-two SDK checks, 169 simulated scenarios and the separate rollback check passed.

- **E · Keep recording quota tied to confirmed process cleanup.** Confirmed prelaunch refusals release recording quota. A child that might still be running retains its charge. Existing unmanaged tapes stay untouched. Seventy-two tests passed with two host-dependent skips.

- **B · Value mixed setup books and alert on outstanding stops.** Verified a ₹525 attributed day loss including one charge for two partial fills. Manual inventory was excluded. A missing open mark blocks valuation. An unresolved stop outside verified hours alerts without submitting a reduction.

- **A · Keep after-hours watchdog coverage for unsettled work.** Unresolved setup stops, uncertain reductions and open broker claims keep the watchdog active with no visible position. Fifty checks and five database tests passed across B3 and A4.

- **B · Expose recorded backup status on owner option runs.** The existing list and detail responses show unverified or overdue readback, pending triggers, incomplete retirement and server-only status. A retired alert cannot hide residual exit work. Forty-seven targeted checks passed.

- **E · Show backup evidence in Setup and option run cards.** The owner view keeps pending or unknown backup status visible after exit. A failed refresh clears cached evidence. Run Now distinguishes paper fills and dry runs. Twenty-seven UI tests and type checking passed.

- **D · Measure full-session load and bind replay to recorded arrivals.** Qualification failed. The quiet 60-second run committed 1,505/1,505 callbacks with tick p95 65.022 ms and p99 77.952 ms. End-to-end protection p99 rose from 0.373 to 1.120 ms against a 0.4103 ms limit. Under concurrent development load two streams stopped, 140 inputs were blocked and five timer deadlines were missed. No global interpreter or pool change adopted.

- **H · Require timed capacity evidence before qualification review.** Thirty-two checks passed. The offline tool now verifies full-duration soak and peak evidence, sample counts, digests, timer and latency budgets and workload consistency. All 13 actions lack qualification. No live authority is issued.

- **A · Trace a recovered ETF fill through the owner journal.** A single migrated database trace ties the ETF setup, worker attempt, decision, plan, request, broker claim, simulated order and fill to five owned units and one journal trade after two projector passes. This extends the milestone evidence. The simulated option basket still cannot certify live exit claim linkage.

- **B · Keep unresolved backups visible when option history is truncated.** An independent review found unresolved backups could disappear behind 50 historical rows. Owner reports prioritize active work and pending backups, signal truncation, and refuse contradictory account evidence. Execution and admission retain their original limits. Fifty-one tests and one database regression passed.

- **E · Display the scope and age of backup inventory.** Setup labels the environment, offers a refresh and withholds current coverage when offline, paused or stale. Advanced distinguishes closed historical triggers. Twenty-eight UI tests and type checking passed. Two existing lint warnings remain.

- **A · Keep signed standalone alert subscriptions in finance-app.** Finance-app refreshes only canonical active bindings in signed standalone mode. The optional worker overlay clears signing credentials. Forty-seven targeted checks and a static YAML check passed. The overlay was edited as text only. No containers were touched.

### 5.3 Release decision after the independent review · 18 December 2026

**Hold production enablement.** This section updates §5.1. All phases have local engineering commits. The 29 follow-up commits through `f7eced3` cover implementation and test work on `development`. The capacity gate failed, and several execution and recovery paths remain unqualified. Nothing here authorizes deployment or a real-money proof. Every proof remains deferred by Krishna and requires separate explicit approval.

| Scope | Evidence in this revision | Remaining gate |
|---|---|---|
| A · access and observability | An isolated worker reached the permitted mock API through a private socket. A separate real nginx fixture tested HTTP and WebSocket forwarding. The lost-reply ETF test joined the actual journal projection to one fill through the claimed request and repeated projection. | Verify the real runner, private upstream, signed clients, credential rotation, alerts, network policy and independent monitoring on the target host. Repeat recovery while observing the full exit and journal paths. |
| B · protection and funding | Rechecked increasing option writes at handoff. Tested the 60-second intervention policy, stale consent after resizing, mixed setup books, residual exits and single-basket retirement. | New Kite ATO creation stays disabled until exact child-order evidence exists. Server-only protection depends on application and broker availability. Unverified or conflicting records require reconciliation. Setup loss automation can reduce verified MIS exposure only. |
| C · recovery | Opt-in retry of a confirmed dead isolated session worker requires a current grant, verified flat book, post-fence ingestion, recovered feed and durable checkpoint. Old requests, credentials and progress are fenced. | Missing proof of death, unsettled work, exposure or a failed probe requires review. Validate process placement, the 60-second target and actual host/network/token recovery. Broker authentication still depends on the owner when required. |
| D · cadence and capacity | The SDK checks inputs after warm-up and before commit. Period claims survive a new session. All 169 simulated trigger scenarios passed. | A quiet 60-second run met tick deadlines but protection p99 reached 1.120 ms against a 0.4103 ms limit. A concurrent run blocked 140 inputs and missed five 10 ms probes. Retain the original thresholds. A longest-session soak and recorded peak replay remain outstanding. |
| E · authoring and practice | Setup review, guarded paper practice, server-timed intervention and recorded backup status are visible. The backup report labels the default execution mode and the age of the read. Clock and ordered stream capture use bounded storage. Replay checks the source and decision fingerprints. | Practice with current feeds and the exact candidate version. Simulated fills cannot establish execution quality. Tape gaps, incomplete inputs and missing broker timestamps must remain explicit. |
| F and G · products | Exercised settled inventory, corporate-action confirmation, partial option reductions, MIS ownership and futures replacement and release checks. | Delivery remains assisted. Qualify each instrument, account authority and action separately. No new MCX increases without verified tender dates and approval. |
| H · qualification | The offline report validates raw load evidence. It returned unqualified for all 13 empty actions and can never grant live authority. | Repeat the relevant product intersections and rollback drill. Collect five consecutive clean practice sessions per category with genuine due occurrences where required. Defer each bounded live lifecycle until explicitly approved. |

**Review trail.** Independent reviewers covered all 203 changed files from `81c2928` through `feccdc4`. Follow-up reviews focused on recovery, protection, expiry, funding, paper retention, interface evidence and qualification. See [engineering checks, findings and exact commands](../operations/autonomy-engineering-review.md), [initial development evidence](../operations/autonomy-development.md) and [qualification requirements](../operations/autonomy-qualification.md). The review found a pre-existing admission test fixture failure and six failures when 13 legacy asynchronous methods were explicitly awaited. These are recorded separately from the new regression checks.

### 5.4 Conditional review and option ownership remediation · 18 December 2026

**Hold release.** The review at `8e52437` identified an exit sizing defect shared by approved and autonomous option runs. If two setups each short 65 units and someone manually buys 65, each stale run can appear to own the entire remaining short. The earlier clean spread milestone did not test that ambiguity. The local fix has no effect on a running deployment.

**P0 · Implemented locally.** Block new governed live overlap in either direction for the same account, exchange, symbol and product. Check reservations and unsettled steps across setups, published books and active option runs. A verified adjustment can continue on its own run. Keep paper and CNC/MIS separation unchanged. At exit, check peers before relying on broker quantity. A matching net after an external fill leads to review when a sibling is present. Quarantine the contested action and retain hedges until short closure is proved. Other setups keep running.

- The regression attempts both exits after reopening the run store with one remaining lot, including two runs under the same strategy. Neither creates a stage. The disposable PostgreSQL milestone verifies the new refusal, temporarily simulates the prior admission policy to establish a legacy overlap, and restores the current policy before testing exits. Simulated manual full and partial buy-backs leave the disputed short untouched. Clean opt-in evidence allows the original spread to close while preserving the peer.
- Default shared exit proof stays off. A failed or partial first buy-back on a legacy shared spread needs review. Unbound external worker intents and manual trades may be invisible to the ownership records. Keep those contracts separate. No account inventory, deployed version or broker activity was inspected.
- [Changed files and verification commands](../operations/autonomy-engineering-review.md#p0-option-ownership--18-december-2026) include the concurrent reservation race, staged retry and restart, owner exit, resize and roll checks.

**Remaining order agreed with the reviewer**

1. Recheck ownership, orders, fills, claims and quantity at the writer for every queued protection and legacy worker basket leg. A proven no-send must remain distinct from an uncertain transmission. Test a manual close during the wait and between legs.
2. Repair feed gaps without trading from replay. Reconcile pending decisions after worker death. Today delivery depends on worker begin or commit and restart blocks pending work in both modes (`backend/api/routers/worker_proposals.py:470–529`, `backend/strategies/session_restart.py:168–204`). Separate delivery from permission to execute. Allow one within-window investment catch-up, measure from dependency restoration, and prove isolated live recovery on the standard Compose stack.
3. Preserve bounded loss-stop exit authority after revocation. Audit daily budget handling outside shared options. Retain explicit constraints and the §0b defined-risk decision.
4. Measure real tick to protection to durable exit claim and writer handoff under configured concurrency. Keep the failed capacity gate.
5. Claude verifies displayed environment against the actual book, run and action target, then addresses the remaining UI findings.
6. Deployment and five clean practice sessions per category remain pending. Each real-money proof still requires separate owner approval.

### 5.5 Production readiness follow-up · 18 December 2026

1. **Queued exits · local engineering complete.** Each protected or legacy worker basket leg now checks the original net against current inventory, the current claim, ownership and filled orders at writer preflight. Rejected preflights carry definite no-send evidence. Manual action can still race the last read. The restart gate checks unresolved backup liabilities even on finished runs. The original worker fixture issues were repaired and the PostgreSQL-specific assertions now run on disposable PostgreSQL. [Verification](../operations/autonomy-engineering-review.md#remediation-1--queued-exits). The real deployment and unattended operation remain on hold.
2. **Recovery and scheduling · local checks passed.** [Recovery evidence](../operations/autonomy-engineering-review.md#remediation-2--recovery-and-scheduling). Restore timing begins with verified dependencies. Retired pending proposals receive an exact receipt or refusal, never a stale submission. Opt-in same-session CNC catch-up and single-instrument state reconstruction require explicit SDK configuration. Merged streams with gaps, uncertain work and incomplete evidence remain fenced. The packaged gateway and startup probe still require validation on the deployment host.
3. **Risk and funding · local checks passed.** [Risk evidence](../operations/autonomy-engineering-review.md#remediation-3--risk-funding-and-futures-rolls). The original stop can reduce proven MIS exposure after a grant change. Mixed provenance needs review. Allocated grants can also opt into the same account split. Old grants retain their existing limits. Bounded code options require explicit daily-limit clearing on new grants. A released futures close may shrink only to a proven whole-lot remainder. No automatic repair of unknown broker outcomes.
4. **Latency and capacity · improved, qualification failed.** [Measurements](../operations/autonomy-engineering-review.md#remediation-4--latency-and-capacity). Immediate first evaluation, batched ownership reads, bounded UI notification and reduction preflight capacity shipped in source. All 1,505 decisions committed. No missed 10 ms probes. Timer protection p99 1.075 ms exceeded the 0.4664 ms limit. With three simultaneous synthetic breaches the durable claim and simulated handoff p99 were 62.795 and 426.276 ms. At 20 they reached 1.953 s and 2.863 s. Leave the deployment capacity unchanged and the release gate closed.
5. **Frontend · local integration.** The visible book and action scope now follow the job and schedule. Mixed books are labelled, exit confirmations guard against changed runs and the funding form preserves optional allocations. [Verification](../operations/autonomy-engineering-review.md#remediation-5--frontend).
6. **Qualification · historical inventory received and reviewed.** The agent reports prior supervised option exits, CNC/ETF and MIS trades. The report conflicts on whether scheduled CNC execution was autonomous. Retain these as historical evidence only. No row establishes a qualifying lifecycle on the remediated candidate. Keep the 16 Dec incidents and missing revision or next-session evidence visible. Reproduce dangerous failures only in isolation.
   - **Next** — profile scheduler wake-up delay and bursts of simultaneous exits, then repeat the unchanged load gate, full-session run and recorded peak replay. Verify isolated deployment recovery and rollback, and independently review the candidate.
   - **Proposed first pilot** — H1 server-only two-leg spread. Require five consecutive qualifying practice sessions on the candidate, then separate owner approval for the supervised proof and a distinct rollout decision. H1a remains deferred. No live approval or deployment follows from the inventory.

### 5.6 H1 release checks · 18 December 2026

Feature work is frozen. The proposed pilot is one fresh, single-cycle, server-protected two-leg spread. The other categories remain disabled for rollout. Every real-money attempt requires separate approval.

- **6a · Latency improved at 20 breaches. Gate failed.** [Timing and matched comparisons](../operations/autonomy-engineering-review.md#stage-6a--latency). Twenty simultaneous synthetic exit claims reached p99 388 ms, down from 1,953 ms. The last simulated send took 2.74 s. No consistent improvement at three. All 1,505 decisions committed, with no missed 10 ms probes. Thread wake-up still dominates the failed timer test at 1.068 ms p99 against 0.4323 ms allowed. Keep the original limits and deployment capacity.
- **6b · Independent review and safety fixes.** [Review, changed files and tests](../operations/autonomy-engineering-review.md#stage-6b--independent-review). Revalidated dependent shorts and quote age at send, fenced reductions against working orders and replacement inventory, required short closure evidence, and scoped Flatten before side effects. Three delayed-approval integration cases still stop at the margin fixture’s inconsistent clock. Reopening a setup can count historic consumed holds against shared funding again. Keep repeat shared funding outside this single-cycle pilot pending reliable cycle evidence. A manual trade can race the last broker read.
- **6c · [Offline rehearsal](../operations/autonomy-engineering-review.md#stage-6c--offline-rehearsal) passed.** Two children per paper account, one held spread per account, duplicate refused and exit completed. The autonomous case used one grant with no manual decision. Protection transferred to the successor. The approval-based case still required both decisions. Two uncertain dispatches remained blocked. Two simulated writers transferred ownership and retained the rate budget. No deployed services, production data or broker used.

**Release remains on hold.** The checklist below reflects the latest test results through 6j.

1. Resolve the loaded timer regression without changing its 10% allowance. The Python 3.14 repeat still failed. The three delayed-approval failures are fixed. Recheck the exact candidate.
2. Both the full session and 2× peak stopped processing inputs. Compare the first 70 seconds of the replay with one paper worker before changing any limits. Repeat [the load checks](../operations/autonomy-qualification.md) after addressing the cause. Verify the 15:30 expiry and 15:45 later-expiry index session distinction before claiming full trading hours.
3. Verify deployment isolation, watchdog routing, dependency recovery, restart and rollback with outstanding work in an authorized test deployment. Krishna confirmed the phone message. The native process tests below cover only part of this check.
4. Collect five consecutive clean market-data practice sessions on that same candidate with shadow comparison and no live writes. This checkpoint has **0/5**. Restart the count after a material change or safety failure.
5. Obtain Krishna’s separate approval under §4.9 for a supervised two-leg lifecycle, including independent stop or time exit and confirmed short closure before the hedge sale. Reconcile the account and obtain a separate rollout decision. Server downtime still interrupts server-only protection. No ATO or GTT is required for H1. H1a and the other categories stay deferred.

- **6d · [Delayed approvals](../operations/autonomy-engineering-review.md#stage-6d--delayed-approvals) fixed.** All three cases passed with independent route and executor clocks. This closes the fixture issue above. Margin and price checks remain unchanged.
- **6e · [Rollback and alert checks](../operations/autonomy-engineering-review.md#stage-6e--rollback-and-alerts) passed locally.** Both nonempty downgrade attempts preserved unresolved work and refused retired credentials. The app and watchdog posted to a local HTTP receiver and the watchdog retried a rejected notification. Actual deployment recovery, rollback and phone receipt remain open.
- **6f · [Market-only capture helper](../operations/autonomy-engineering-review.md#stage-6f--peak-capture) ready.** No qualifying peak in the local evidence. The utility writes only the ordered millisecond offsets and marks the summary unreviewed. No market feed was accessed. The 20-minute recording, review and ten-minute replay remain open.
- **6g · [Contention tests and timing experiments](../operations/autonomy-engineering-review.md#stage-6g--timing-under-load).** At three and 20 concurrent exits all 155 and 235 decisions committed and each exit had one claim and one simulated send. The unchanged Python 3.14 smoke test committed 1,505 decisions with zero missed 10 ms deadlines but timer p99 was 1.046 ms versus 0.5071 ms allowed. A separate process pool failed on repeat and a pipe-based variant blocked 434 inputs. Neither was shipped. Keep capacity unchanged and the release on hold.
- **6h · [Two-leg paper stop](../operations/autonomy-engineering-review.md#stage-6h--independent-two-leg-paper-stop) passed.** The server triggered the frozen premium stop after the worker closed. A fresh protection runtime finished the hedge exit after the short buy-back. The simulated account and strategy were flat. All five protection cases and both recovery races passed. This complements 6c and counts as zero real market sessions.
- **6i · [Recovery, rollback and phone delivery](../operations/autonomy-engineering-review.md#stage-6i--gateway-recovery-rollback-and-phone-delivery).** Fixed two gateway restart failures. The same isolated worker reconnected in 53 ms after orderly shutdown and 103 ms after a forced crash. A separate process rollback preserved pending work, refused a revoked worker and restored one writer. Krishna confirmed receipt of the application test. The deployed watchdog endpoint returned 404. Actual Compose isolation and outage recovery, rollback and watchdog routing still require a compatible deployment.
- **6j · [Full session and peak replay](../operations/autonomy-engineering-review.md#stage-6j--full-session-and-peak-replay) completed on de8f112. Both failed.** The 23,400-second run committed 75,838 of 585,005 inputs. All 15 recurring consumers stopped and nine probes exceeded 10 ms. The 2× replay committed 7,175 of 29,930. All five streams stopped after 234 updates each, while the periodic and scheduled work completed. Loaded protection p99 reached 0.626 ms against 0.3553 ms allowed. The test blocks a consumer permanently on its first overlap. This requires checking with the actual SDK backlog before drawing conclusions about one pilot. An independent reviewer reproduced the busiest observed NIFTY 50 window from 24,353 arrival timestamps. The publisher supplied no sequence proof.
- **Scope · 18 December.** Keep the first pilot small. The 16 December duplicate-exit incident already has a fix and regression coverage (`26aafaa`, `94ff86d`, subsequent queued checks in `f67901d`). Reopen only on new evidence. Focus SDK follow-up on problems exposed by one paper spread. Krishna will join at steps 4 and 5. No live authority or gate waiver.

### 5.7 Small paper pilot and Python SDK · 18 December 2026

- **6k · [SDK imports and request checks](../operations/autonomy-engineering-review.md#stage-6k--sdk-imports-and-request-checks).** Keep the Python SDK. Defer loading its HTTP clients, pass the worker session binding for decision logs, use the actual attribution fields in examples and count stream observations from receipts. The combined SDK submit/request call now checks plan kind on retries. A raw proposal replay with a changed target kind can still return the old plan at the API. No server or execution authority changes. Local verification only.
- **6l · [Hosted paper examples](../operations/autonomy-engineering-review.md#stage-6l--hosted-paper-examples).** Added one governed request per finite evaluation, a session decision helper, receipt polling and active tick progress. Two isolated two-lot spread runs closed short first and finished flat after restarting protection, one by premium and one by time. The monthly ETF example added exactly two units to seven, or none on rejection. A new schedule ID did not repeat either decision. Synthetic market and clocks. Zero practice days and no live proof.
- **6m · [Watchdog and trading windows](../operations/autonomy-engineering-review.md#stage-6m--watchdog-and-trading-windows).** The local watchdog identifies a missing endpoint and retries login once on 401. Local outage, recovery and rollback checks passed. No deployed fix. The shared NFO window cannot distinguish 15:30 and 15:45 closes. Leave H1 at 15:10 IST or earlier. Verify the matching app and worker stack with distinct users and end-to-end watchdog delivery before any pilot.
- **6n · [One-worker replay](../operations/autonomy-engineering-review.md#stage-6n--one-hosted-worker-at-twice-the-recorded-peak).** On 7c7b5cb the SDK processed all 4,785 inputs over 600 seconds at twice the observed NIFTY arrival rate. All 23 overlaps recovered in order. Receipt p95 was 74.365 ms, p99 105.151 ms. Zero queue gaps, drops, pending decisions or execution requests. Live progress and supervisor lease renewal were measured separately. Timing only, with synthetic prices and sequences. The earlier 20-setup failure stands.

**Next checkpoint.** Keep production and real money on hold. Prove recovery and watchdog delivery on the matching deployment with distinct users. Resolve the §4.9 capacity and protection gates before qualification. Count only genuine practice sessions toward the five-session requirement per category. Krishna joins for practice and each separately approved bounded monetary proof. H1 remains server-only. No ATO or GTT dependency was introduced.

### 5.8 OpenAlgo comparison and approved deployment · 19 December 2026

- **Research completed before rollout.** [Nine opportunities and a pilot scorecard](../research/2026-12-19-openalgo-high-value-gaps.md) compare kite-algo at `08422bf` with pinned OpenAlgo server and Python sources. During practice, check whether the owner can explain a no-trade day, verify each leg and tell if the selected setup can run. Prefer a session summary and read-only setup checks if those questions remain difficult. Verify contract-specific closing times before relying on late trading. Keep optional development and optimization frozen.
- **Deployment approved and completed.** [Release evidence and exact migration checks](../operations/2026-12-19-autonomy-rollout.md) supersede the §5.7 deployment hold only. API, worker gateway, runner with SDK, market runtime and frontend run `08422bf` with the three approved migrations through `20261218_setup_loss`. Permission and schedule snapshots matched. No new trading authority. Watchdog HTTP 200 restored. MCX calendar unverified. Reconcile stale option projections before any live pilot.
- **Still open.** The child UID reached the gateway, but the isolated Bubblewrap probe could not create a namespace. Live automatic restart remains disabled. Deployed recovery, rollback, §4.9 protection and capacity, five consecutive clean practice sessions per category and separately approved real-money proofs remain outstanding. H1 stays server-only with a time exit by 15:10 IST or earlier.

<a id="essentials-checkpoint"></a>

### 5.9 Platform essentials planning · 19 December 2026

- **Planned only.** [§4.12](#platform-essentials) defines Groups 1–5. Start with G1.1 and G2.1 in parallel when implementation begins. Compare the ordinary user workflow before and after each change. Keep Groups 6–8 and AI as placeholders.
- **Scope still open.** Whole-position management is the proposed default. Independent leg changes remain undecided. No new execution authority, deployment, practice credit or change to §4.9.

<a id="essentials-verification"></a>

### 5.10 Platform essentials implementation · 19 December 2026

**Local engineering only.** [Checks, timing results and remaining work](../operations/2026-12-19-essentials-verification.md). The deployment recorded in §5.8 remains unchanged. No practice days or real-money evidence added.

| Group | Local commit | Outcome and boundary |
|---|---|---|
| 1 | `4c09cbe` | Settlement now detects inconsistent publications and active protection on a nominally flat book. Added gateway checks, ordered release and failure tests. Historical cause, distinct-user Compose isolation, real rollback and capacity remain open. |
| 2 | `cdd8b1b` | Shared checks and receipt reporting removed 71 lines net across the two paper examples. The same entry point and existing fixture expectations remain. |
| 3 | `9278689` | A saved ranked scan now carries the revision, coverage and closed candle dates. Incomplete evidence blocks membership events. Sector, breakout and liquidity examples reuse the result. |
| 4 | `f6040b5` | Added net theta and gamma protection, stricter quote and fill checks, neutral comparisons and three-lot paper scale-out. G4.5 is partial. One structure per worker, later re-entry only after confirmed closure and a new signal. No new leg-level authority. |
| 5 | `be98837` | Added per-leg diagnostics and setup exposure to existing views. Kept execution defaults. G5.3 tests prove selected queued reduction races. Full path coverage remains open. |

**Next decision point.** Resolve the two historical option discrepancies with account evidence, prove recovery and rollback on an isolated deployment matching production, and rerun the capacity gate with timing traces. Keep live restart off, H1 server-only and its cutoff at 15:10 IST or earlier. The 20-setup run committed 905 of 905 decisions but failed the protection p99 budget. No threshold changes. Keep §4.9 practice and individually authorized monetary proofs separate. Groups 6–8 and AI remain deferred.

### 5.11 Investing scope and fundamentals coverage · 19 December 2026

- Krishna excluded the last two suggested Group 7 features in §4.12. Group 7 remains deferred.
- Read-only fundamentals status and feature checks found stored rows for 47/50 Nifty 50 symbols and 474/501 symbols in the configured Nifty 500 list. Of those 474, 124 still had a failed latest refresh. The 151 failures included 145 duplicate-key batch update errors and six unresolved Screener.in pages. Investigate duplicates in `fundamentals/ingestion.py:118–162` and symbol mapping before relying on full-universe ranks. No refresh or data changes were performed.

<a id="expansion-verification"></a>
### 5.12 Practice, investing and analytics · 19 December 2026

[Verification, file list, commands and exceptions](../operations/2026-12-19-practice-investing-analytics.md). This checkpoint supersedes the feature deferrals in §§5.10–5.11 only for the agreed non-AI scope in §4.13. Local development only. No production rollout, trading, new permissions or practice credit.

| Group | Engineering result |
|---|---|
| 1 | `6ba6ab5` checks writer ownership, grant continuity and worker relay isolation. `564d370` measures decision queue, CPU and driver time. The 20-setup run committed 905/905, but protection p99 was 0.834 ms against a 0.355 ms baseline. Keep the 10% gate. |
| 4.5 | `2d5f049` covers staged paper reductions, cooldown, re-entry and expiry roll with exit precedence. |
| 5.3 | `d6a4b07`, `970ddf6` and `22811b2` check competing claims, broker evidence, peer inventory and changed turnover. A manual action after the final read still requires reconciliation. |
| 6 | `22f212a` adds offline comparison and fault simulation on verified recordings. |
| 7 | `8e47930` and `023021d` address duplicate keys, require fresh statement evidence and add monthly paper rotation with pinned pool and workflow evidence. No backfill or live refresh. |
| 8 | `8f35f01` adds recovery factor, excluded closures, timeline warnings and setup guidance. |

**Remaining gates.** The archived 16 December runs had balanced trades, active protection owners and no position projections for their bound setups. Similar rows belonged to other strategies. Reconcile both exceptions with broker evidence before a live pilot. Prove isolation and image rollback in a matching stack. Keep live restart off. Recheck fundamentals coverage after an authorized refresh, resolve the two existing test discrepancies and the combined-suite time-exit failure and qualify capacity before scaling. Preserve the H1 cutoff by 15:10 IST pending calendar verification. Keep §4.9 practice sessions and separately approved real-money proofs outstanding.

<a id="reliability-checkpoint"></a>
### 5.13 Reliability checkpoint · 19 December 2026

[Changes, tests, measurements and remaining limits](../operations/2026-12-19-reliability-followup.md). Local commits only. The disposable Compose project was authorized separately. No production or broker activity.

| Item | Verified locally | Remaining |
|---|---|---|
| 1.1 · `bb31db5` | Two 16 December runs had balanced archived fills across six legs but active owners. Corrected the misleading protection status. The report includes run status and owner action. | Broker reconciliation and authorized disposition of both historical owners. No automatic cleanup. |
| 1.2 · `8285213` | Cross-UID checks, paper restart, session access, loopback alerting and gateway interruption/recovery exercised. The three §5.12 test discrepancies are fixed. | The default container denied the namespace probe. Keep live restart off until the real sandbox and restart drill pass. |
| 1.3 · `2c0d4f5` | Isolated image upgrade and rollback with synthetic HTTP, separate grant and writer handoff through schema rollback. Release archives the runner revision's compatible configuration. | Full-stack exit continuity during rollback still needs evidence. |
| 1.4 · `98ce49b` | All 905 decisions committed in each run. With 20 SDK processes, protection p99 rose from 0.354 to 0.584 ms. Original mode rose from 0.356 to 0.820 ms. | Both exceeded the 10% gate. Keep capacity and calendar restrictions. |

The packaged Python SDK replay ran as the child user. The previous and candidate packages both report version 0.14.0. Check the runner revision and installed features. No package publication, live approval or practice credit. Fundamentals refresh and §4.9 proofs remain separate.

### 5.14 Self-hosting constraint · 19 December 2026

Krishna reaffirmed simple self-hosting for recovery. Test a clean Compose installation with the default host security settings. A replacement must have exclusive authority, and uncertain order or position evidence must still block a restart. The §5.13 live restart gate remains open.

An opt-in paper experiment passed all five seeded cases. Docker restarted a single worker container after a crash. The test driver handled the supervisor handoff. Three cases resumed with fresh credentials and two blocked on conflicting evidence or missing cleanup confirmation. RAM usage was not measured. The 512 MiB test limit is a ceiling. No additional production service was installed. Defer a worker pool while keeping automatic live restart gated.

Local experimental files and reproduction on the disposable test host. These test edits remain outside the deployed revision.

- `tests/integration/test_session_decision_recovery_postgres.py` adds the optional drill to the five decision cases.
- `tests/support/compose_attempt.py` runs the paper SDK worker and simulates the crash.
- `tests/support/compose_recovery.py` drives the handoff and checks token retirement.
- `tests/support/compose_recovery.yml` isolates the worker from external networks.

The temporary image tag was removed after testing. To repeat, supply a locally built runner image under that tag or substitute its name. Use only the disposable PostgreSQL test server.

```sh
KITE_TEST_COMPOSE_RUNNER_IMAGE=kite-lab-8cvsk6xe-runner:new HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test PGTZ=UTC RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/kite_a3_uncreated .venv/bin/python -m pytest -q --disable-warnings --tb=short tests/integration/test_session_decision_recovery_postgres.py -x --show-capture=no -vv
```

<a id="essentials-rollout"></a>
### 5.15 Essentials release · 19 December 2026

[Release evidence, verification and remaining checks](../operations/2026-12-19-essentials-rollout.md). Krishna approved the scoped cleanup after a private backup. Six historical live protection records were released using the existing lifecycle, including closing the two flat 16 December runs. Original fills and orders were preserved. API, runner with SDK and frontend deployed at `5003aa1`. No new grants or broker writes. The release checks passed with one writer and zero pending work.

Live qualification stays open. Verify NIFTY market data at the next session and reconcile other setups’ outstanding projections. Keep live automatic restart disabled and the worker pool deferred. The §4.9 practice, capacity, rollback and separately authorized real-money requirements still apply.

### 5.16 Strategy screens · 19 December 2026

Local frontend work after the §5.15 release. The production revision and live permissions are unchanged. Sonnet 5.5 used the owner's first-party Claude subscription. Codex reviewed the edits, refined the warnings and tested the result.

Under `frontend-next/features/strategies/components/`

- `strategies-list-page.tsx` makes the summary more compact, labels account funds and distinguishes approvals from other issues.
- `strategies-list-page.test.tsx` checks the pending approval message and failed initial load.
- `strategy-detail-header.tsx` identifies the exit book on hover and wraps results.
- `hosted-strategy-detail-page.tsx` labels the two action targets and warns when the positions row is live even on a practice schedule.
- `hosted-strategy-detail-page.test.tsx` checks both directions of the book mismatch, switching and confirmation.
- `hosted-setup-guide.tsx` puts no-trade troubleshooting in a short expandable checklist.
- `timeline-feed.tsx` improves warning visibility, touch targets and long identifiers.
- `timeline-feed.test.tsx` covers a feed without warnings.
- `execution-diagnostics-card.tsx` places each leg's fills, charges and outstanding quantity before broker timings.

The following checks ran from `frontend-next/`. Vitest passed 71 tests across six files. ESLint passed for all nine files. Static Chromium previews of five synthetic component states at 360 and 1280 pixels showed no page-level horizontal overflow. These checks did not use a live account.

```sh
npx vitest run features/strategies/components/{strategies-list-page,hosted-strategy-detail-page,timeline-feed,execution-diagnostics-card}.test.tsx features/strategies/lib/{modes,v2-model}.test.ts
npx eslint features/strategies/components/{execution-diagnostics-card,hosted-setup-guide,hosted-strategy-detail-page,hosted-strategy-detail-page.test,strategies-list-page,strategies-list-page.test,strategy-detail-header,timeline-feed,timeline-feed.test}.tsx
```

### 5.17 Frontend review and handoff · 20 December 2026

Claude Sonnet 5.5 reviewed seven user journeys using synthetic previews. Codex checked the implementation and wrote the [five-step frontend plan](2026-12-20-frontend-ux-audit.md). Start with request identity and dated margin in Approvals, then clarify Safety and exit scope. The plan lists the remaining phone, portfolio, options, diagnostics and journal checks.

The disposable frontend baseline passed 109 tests across 15 files. The plan records the targeted reruns and limits of the 34 static previews. Implementation and interactive verification remain open. The §5.16 changes remain local. No change to the §5.15 deployment or live permissions.

### 5.18 Frontend implementation · 20 December 2026

Completed the [five-step local frontend pass](2026-12-20-frontend-ux-audit.md#implementation-results--20-december-2026) with first-party Claude Sonnet 5.5 and Codex. Approvals identify the request, money mode and time of the margin check. Safety distinguishes entry checks from ongoing operations. Portfolio, alerts and journal clarify freshness, ownership and uncertain results.

Chromium reproduced a phone tap on an option price adding a draft sell leg. The first tap now only reveals controls. Explicit side selection and keyboard entry were verified. Targeted Vitest passed 160/160, interactive Chromium passed 13/13 synthetic journeys, TypeScript passed and ESLint reported two existing warnings. The browser used mocked requests. No deployment, live-account action or change to §4.9 qualification.

### 5.19 Frontend release · 20 December 2026

Deployed `733103f870dffb51f9cab32ce16b32630bac7868` to `kite-frontend-next` at 08:33:03–08:33:18 IST. This includes §§5.16–5.18. Built the production Docker target from a Git archive of the committed frontend. Checked the login page and unauthenticated redirect in an isolated container. Replaced only the frontend on port 13000, preserving the existing network, configuration and session. The previous image `5003aa1` is tagged `kite-algo-frontend-next:rollback-20261220-083302`. The host rollback inventory is `rollback-20261220-083302-ui-733103f`.

Both post-switch passes verified the running image and health, 11 pages, seven API GETs through the frontend and 36 JavaScript assets, all HTTP 200. The bundles contained six updated labels. The API and runner remain on `5003aa1`. Container IDs and start times for those services, the gateway, market runtime, Redis and PostgreSQL were unchanged. Release checks found no unsettled work, one writer and unchanged grants. No migrations, broker actions or live qualification changes.

Follow up separately on the npm audit output. Production installation reported seven advisories (two moderate, four high, one critical). The full build installation reported 25 including development dependencies. Package manifests and lockfile are unchanged from `5003aa1`. Next.js also warned about the existing middleware convention. The release commit is unsigned after local GPG signing failed.

### 5.20 AI decision support research · 20 December 2026

Krishna reopened AI research with a general agent, a possible real-time agent, Newsy, Pi, skills and selective Jev use. The [research report](../research/2026-12-20-ai-decision-support.md) compares three approaches, works through trading and investing examples and proposes an offline comparison against simple rules. The active Finance feed returned no indexed articles. Coverage remains unverified. Product scope awaits review. No inference trial, implementation, deployment or change in trade authority.

### 5.21 Trader walkthrough · 20 December 2026

The [written walkthrough](../research/2026-12-20-ai-trader-walkthrough.md) and simulated chart exercise cover an options trader, market discovery and an investor. The key distinction is between the current ATM reference, a fixed pair of contracts and the trader’s owned legs. The proposed experience starts on Market. No product code or permissions changed.

### 5.22 User-defined abilities · discussion

Krishna wants to teach the assistant what to follow and when to notify him. First proposal for discussion is “Find this again”. The trader marks a chart example and a near miss. The assistant shows what distinguishes them, previews matching cases and offers to follow the pattern. Hindsight can consolidate feedback, maintain a mental model of the distinction and reflect on disagreements. The proposed watcher runs the confirmed definition independently. Scope and learning permissions remain open. No watch activated.

### 5.23 Focused recurring jobs · supersedes §5.22

Krishna rejected pattern discovery as the starting point. Focus on user-defined work involving market breadth, stock-specific news and scheduled events. Use skills and evolving Hindsight memory to follow the owner’s instructions. [GitHub comparisons and one proposed job](../research/2026-12-20-user-defined-finance-agents.md). The specific schedule and update permissions are examples awaiting discussion. No runtime changes.

### 5.24 Agent creation and initial scope

**Owner decision.** The development agent creates new agents in the codebase. Omit an in-app agent builder. Keep self-hosting light. Users can still teach an existing agent which jobs to perform and how to report them.

**Proposed starting point.** One on-demand general assistant and one background market watcher sharing breadth, stock news and calendar skills. Use one execution path for a manual check and a scheduled check. No always-running model per role. Discuss the general assistant first. No runtime changes.

### 5.25 Jev through Pi

> Superseded by §4.14 and §5.27. Historical experiment only.

**Owner decision.** Use [Pi’s classifier API](https://docs.pi.dev/latest/models#use-decision-models) for Jev across the proposed agents. Use the same Pi SDK for conversation and classification. Route typed questions through `models.classify`. No separate Jev HTTP client or service.

**Proposed default.** Select `opencode/jev-1.13-free` explicitly for ambiguous public news, such as a results announcement versus a meeting notice. No paid fallback. If unavailable, retain unclassified items for review. Compute breadth, dates and alert conditions in code.

**Offline evidence.** Installed Pi 1.10.0 resolved the free classifier under `opencode` and Jev 1.14 under `opencode-go`. A mocked boolean question passed through the System One adapter and returned the expected probability. Jotty’s pinned 1.5.2 package also documents the free model. Live provider access and classification accuracy remain untested. No application changes.

### 5.26 Local Pi market brief · 20 December 2026

[Plan, owners, verification and scope](2026-12-20-pi-market-brief.md). A first shared ability is available from Pi and a run-once CLI. It reads NIFTY 50 breadth, Indian calendar and Newsy headline inputs. Direct Newsy GETs succeeded with the owner-authorized linked credential. The two Pi skills and three commands loaded. 18 targeted tests passed. No live Kite, classifier or application-memory qualification. No autonomous role processes, deployment, trade permission changes or notification schedules.

### 5.27 In-app Pi SDK and DeepSeek only · 20 December 2026

> The owner restored Jev in §5.28. The embedded SDK decision remains in effect.

Krishna corrected the application boundary. [Plan](2026-12-20-in-app-assistant.md) proposes Ask in the rail and on Market charts, a right-side conversation on desktop and a full-height view on phones. Checked shell, market state, auth, data sources, Dockerfile and the installed Pi SDK. Node 20 in the frontend image is below the inspected SDK 1.10.0 minimum of 22.19.0. Resolve in an isolated build before rollout. Planning only. The in-app conversation, real DeepSeek exchange, stock news coverage, watches and runtime memory remain unverified.

### 5.28 Ask in Kite-algo · 20 December 2026

**Owner correction.** Use Jev too. Pi AI SDK 1.10.0 runs in the Next.js server with OpenCode Go DeepSeek 4.1 Flash for intent and Jev 1.14 for advisory news labels. Sonnet 5.5 implemented the frontend through Pi. Two reused DeepSeek Flash sessions built market evidence and Newsy adapters and fixtures. Codex integrated, corrected and tested the application.

**Local implementation, disabled by default.** Chart and rail entry, phone More, owner-scoped conversation history, breadth, Indian economic events and Newsy, confirmed in-app watches and explicit results preferences. [Implementation, checks, changed files and release gaps](2026-12-20-in-app-assistant.md#6-local-implementation-and-release-evidence). In-app notices are isolated from the workflow outbox because deliveries require a signal event. No synthetic trading workflows. No execution tools or change in broker authority.

**Proof.** 15 Python and 17 frontend tests passed, including the migration and watch replay on disposable PostgreSQL. Chromium reached real DeepSeek and Jev via the built application with synthetic data, confirmed a follow and opened Ask from a phone chart. The direct Newsy GET succeeded with zero relevant items in the three-stock sample. No production deployment or database changes. Live coverage, deployed resource checks, longer watcher qualification and runtime Hindsight remain open.

### 5.29 Market intelligence and journal planning · 20 December 2026

**Plan written, implementation pending.** [I1–I7](2026-12-20-market-intelligence.md) starts with source coverage, five-minute spot history and evidence that cannot reliably be recreated later. First proof is a reproducible NIFTY 50 brief with inspectable coverage and an explicitly confirmed schedule. Data availability, thresholds and retention defaults need validation. No backfill, bank provisioning, scheduling, deployment or live permission change.

### 5.30 Market intelligence I1–I3 · 20 December 2026

**Local implementation, pilot pending.** [Usage, defaults, limitations and exact checks](2026-12-20-market-intelligence.md#local-implementation-and-verification). Astra 6.3 Medium handled the history loader, candle tools, observation capture, report calculations and scheduling. Sonnet 5.5 via the existing Anthropic Pi session handled the frontend. Codex integrated the recipes, chart, persistence, app lifecycle and verification.

| Phase | Evidence | Still open |
|---|---|---|
| I1 | Interrupted import resumed, dated inputs and pinned quotes tested, journal links exclude future observations | Actual source access, calendar depth, corporate actions, backfill and disk measurements |
| I2 | Synthetic 50-member report, weighted participation, 30/40/50-session estimates, dates, missing coverage and close snapshots | Real weights are estimates. Coverage grows only with observations. Confirm live news and market feeds |
| I3 | Two different report recipes and the intraday condition, preview and confirmation, version and owner isolation, missed runs and one delivery on replay | Read-only session pilot, deployed resource impact and actual notification timing |

93 Python and 16 frontend tests passed. Empty migration reversal and re-upgrade passed on disposable PostgreSQL. Chromium component checks passed at 360 and 1600 px. The dedicated AI page and later specialist, journal and memory phases remain I4–I7. No production, trading or permission changes.

### 5.31 Market intelligence I4–I7 and scheduled recovery · 20 December 2026

[Local implementation, checks and open limits](2026-12-20-market-intelligence.md#i4i7-local-delivery-and-recovery) supersede the I4–I7 status in §5.30. The dedicated AI page, company, news and derivatives tools, read-only journal review and approved memory are implemented locally. No workflow or remote memory was activated.

The NSE cash calendar checks at 05:45 IST. Index lists and derived weight inputs check at 08:40 IST. Both retry before 09:00. Changed baskets require verified replacement weights. Special hours and segment-specific cutoffs still need review. 218 Python and 49 frontend tests passed, along with isolated migration and browser checks. Live-source validation, resource measurement and a read-only pilot remain open. No deployment or trading permission change.

### 5.32 In-app assistant deployed · 20 December 2026

[Release record, test commands and outstanding checks](../operations/2026-12-20-assistant-rollout.md). I1–I7 shipped in `65fe6e6`, API journal fix `477cec6` and frontend dependency update `846004e`. Seven migrations applied through `20261220_learning`. One writer and unchanged grants verified. Local memory and research scheduling are enabled. No personal rule was activated. External memory remains off.

Filled only missing bars across 486 verified trading sessions. Monday requires a current roster and fresh earnings. The first eligible new close brief follows the session. Weighted NIFTY attribution still needs a complete baseline including BSE. The calendar ends on 31 December. Verify options priming and session performance at the open. OpenCode Go reported a weekly limit with retry around 05:30 IST. A one-time local check is scheduled at 08:58 IST on 21 December. This release grants no live trading authority.

### 5.33 Dated index factors and Hindsight · 20–21 December 2026

Krishna approved commit and deployment after checks starting after 05:40 IST. Keep grant settings and broker permissions unchanged. Use one [NSE monthly archive](https://www.niftyindices.com/reports/monthly-reports) for the two separate index calculations. Require current constituent matches, use the reported close and index market cap together and preserve the observation date. A replacement without matching data continues to block weights. Hindsight gets approved topic labels and opaque identifiers for lessons. Journal text and source IDs stay local. A related topic can prompt a review question. Approval is still required.

The first run began at 05:41 IST. Both reports from 30 November matched the current NSE rosters, including BSE. Hindsight retention initially timed out. The API now writes verbatim labels to two owner-specific banks, suppresses automatic observations and allows a slow save to finish after the local response. A synthetic two-bank check verified save, recall, structured reflection and deletion. One synthetic reflection took 71 seconds. The review screen returns the local suggestion while enrichment continues. Interactive recall falls back to approved local records after three seconds. DeepSeek and Jev answered both synthetic checks correctly.

**Verification.** Disposable PostgreSQL on port 15433, 122 passed on the final run. Three deprecation warnings. Repeat only with the disposable database, never the production DSN.

```sh
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/alembic -c backend/alembic.ini upgrade head
PYTHON_DOTENV_DISABLED=1 ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest -q tests/assistant tests/integration/test_assistant*_postgres.py tests/integration/test_observations_postgres.py tests/market/test_movers.py tests/market/test_live_history.py tests/app/test_index_refresh.py tests/integration/test_index_ingestion_postgres.py tests/broker_api/test_index_ingestion.py tests/api/test_algo_worker_api.py::test_worker_index_status_route_locks_v1_contract tests/api/test_algo_worker_api.py::test_worker_index_constituents_route_locks_v1_contract --tb=short
.venv/bin/ruff check backend/assistant/{memory_learning,memory_routes,research,preferences}.py backend/broker_api/instruments/index_monthly.py tests/app/test_index_refresh.py tests/integration/test_assistant_memory_postgres.py tests/integration/test_index_ingestion_postgres.py
```

The isolated runtime parsed both official PDFs. Its first dependency comparison showed an unintended Soup Sieve patch upgrade. Pinned the existing 4.1.5 release. The isolated container needed the credential owner’s UID when running without Linux capabilities. Verified both banks with that UID and a read-only mount. The private file remains mode 0600.

**Deployed 21 December before 06:00 IST.** API `57f3b88`, frontend `846004e`, runner `5003aa1`. The [release record](../operations/2026-12-20-assistant-rollout.md#21-december-follow-up) supersedes the external-memory and baseline status in §5.32. The 08:40 production job matched all 50 and 14 constituents to the 30 November report, restored BSE and refreshed all 500 NIFTY 500 identities. At 08:58 all four services were healthy, both inference probes passed and recent earnings coverage was 50/50.

**Live decision.** Live-data observation and paper rehearsal can proceed. No new real-money approval. The seven option projections described in §5.15 persist despite balanced recorded fills by contract and a flat NFO account read. A contract total cannot settle ownership. Match fills by setup before trusting those records. Existing delivery holdings include units outside the trend strategy. No position edits, new orders or permission changes. Keep §4.9 in force. Confirm which research strategies to use before implementing the pair.

### 5.34 Investing research pair · 21 December 2026

Verified Gitea `quant-ml-india` development at `5f1ed7fc369de002bb1eb035f7e7cfa5c0720561`. The local tracking ref at `b33d264` missed two commits. In `src/quant_ml_india/research/mean_reversion/validation.py`, use `default_frozen_champion_config()` to identify `connors_pullback_trend_200`. A bare Connors configuration omits the index trend filter. Both the stock and NIFTY 500 must be above their 200-day averages for entry. Signals use the close and fills are simulated at the following open.

`scripts/generate_nifty500_combined_momentum_mr_report.py` pairs this with plain 12-month Top 15 momentum. `combination.py` scales the separate mean-reversion return and exposure by the fraction momentum leaves idle each day. The fixed 70/30 allocation belongs to a separate study. With momentum at 50% and two of five equal mean-reversion slots filled, total exposure is 70%. A synthetic five-day check returned 100%, 70%, 40%, 70%, 100% as expected.

**Implementation boundary.** The combined study scales daily curves. It does not simulate shared holdings, settlement or reclaiming cash for momentum. The September Kite rule in `examples/hosted_platform/nifty500_momentum.py` goes to cash when only breadth fails, while research retains 50%. Preserve the approved Kite rule pending an explicit decision. Rehearse handoff and overlapping names in paper before any live use. No live changes or historical performance rerun.

**Verification.** Six passed, zero failed in the extracted research snapshot after supplying Plotly 6.7.0 in a temporary directory. The exact local command was

```sh
cd /home/krishna/kite-algo/_local/quant-ml-india-5f1ed7f
PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 OPENBLAS_NUM_THREADS=1 PYTHONPATH=src:/tmp/quant-portfolio-review.HNPHIAxI/plot-deps:/home/krishna/quant-ml-india/.venv_local/lib/python3.11/site-packages /home/krishna/kite-algo/.venv/bin/python -m pytest -p no:cacheprovider -q --tb=short tests/test_mean_reversion_combination.py tests/test_separate_sleeve_report.py tests/test_mean_reversion_baselines.py::test_build_connors_pullback_signals_marks_oversold_candidates tests/test_mean_reversion_baselines.py::test_new_entries_execute_on_following_trading_day
```

### 5.35 NIFTY 500 Dual Engine and index recovery · 21 December 2026

**Implemented locally.** Krishna approved giving momentum first use of capital and allowing independent Trend 200 pullbacks when weak breadth takes momentum to cash. The existing standalone strategy remains unchanged. The [hosted source](../../examples/hosted_platform/nifty500_dual_engine.py) and [parameters](../../examples/hosted_platform/nifty500_dual_engine.schema.json) are ready to import for a dedicated paper setup. No setup, grant, order, deployment or production write was made in this step.

**Setup.** Use a dedicated NSE cash market-session schedule near the open, data and governed proposal access, a saved index universe with source list `Nifty500`, and `budget_inr` equal to the setup's CNC allocation. Set `universe` to the saved name. The setup needs today's verified membership and prior-session local data. Keep one schedule and a clean starting book. Never attach this source to an unrelated position book.

- Monthly Top 15 ranks 252-session returns on first run and month changes. The daily regime uses 200 sessions when fully invested and 150 for re-entry. Breadth below 40% sets momentum to zero. Above the breadth threshold it uses 100% or 50% based on trend. A removed selection forces a fresh ranking. Quantity changes also apply on exposure changes or if drift exceeds the allocation.
- Five equal pullback slots share unused marked capital. Full momentum reserves rounding cash. The stock and index must both exceed their 200-session means for a new entry. A position can exit on 5-day recovery, RSI(2) of 55, an 8% close-based decline or seven completed sessions. The stop is a daily signal using the entry reference quote. It cannot ensure an 8% realized loss ceiling. An exited name cannot re-enter at the same open.
- Each engine tracks whole units. A shared stock gets one net target. A fresh quote prices active and held names. Final closes price unheld zero targets. The session ledger stores the prior and intended allocations. Confirmed holdings must match one of these by token and quantity. Pending work, unknown ownership, partial fills that match neither snapshot or inconsistent history block a new plan. A removed holding gets a reduction-only target, one removed name per pass before new purchases. Gross performance by engine uses reference marks and excludes fees and fill differences. The broker and platform retain actual accounting.
- Delivery sales remain subject to existing ownership, settlement and authorization checks. Missing data can prevent evaluation, including exits. Check the actual authority and settlement path in paper and separately approved live proofs. No live qualification is implied.

**Read-only production evidence.** The 08:40 IST list import on 21 December published 500/500 NIFTY 500, 50/50 NIFTY 50 and 14/14 NIFTY Bank members. Each worker snapshot had unique symbols and tokens. Against the NIFTY 500 tracker's last 253 completed sessions through 18 December, 467 stocks had complete bars, 29 had shorter contiguous histories, and CHOLAFIN, HEGAM, HFCL and MOTHERSON had gaps or stale bars. No missing quote or candle was synthesized. Production repair requires separate approval. The NSE cash calendar currently ends on 31 December 2026.

**Recovery in source.** A late API restart checks the three lists even after 09:00. Only stale or incomplete lists are downloaded again. After the normal scheduled closing pass, [member history repair](../../backend/broker_api/market/index_history.py) reads the verified calendar and current roster, prioritizes internal and trailing gaps, and uses the existing insert-only writer. Limit 40 ranges per pass, three per stock. Incomplete coverage remains visible. Older missing prefixes can mean either recent listings or gaps in the cache. Unavailable bars require review if they persist.

**Evidence.** 1,378 tests and 76 subtests passed, with two supervisor environment skips. The additional database and close verification had 20 passes on a disposable PostgreSQL database after applying Alembic head. The final focused rerun had 19 passes including the staged portfolio and partial close checks. Counts overlap. Two existing Ruff findings in `tests/broker_api/test_daily_candle_finalization.py` reproduced on HEAD (F401 and E402). Source readiness and parameter validation passed.

[Offline replay](../../examples/hosted_platform/replay_nifty500_dual_engine.py) exercised 1,240 sessions from 22 April 2021 to 21 April 2026 using a hypothetical ₹100,000. Both engines held positions on 29 sessions, shared at least one name on 18 and returned the portfolio from open pullbacks to full momentum six times. The replay charges 10 bps per side, caps sizing by available equity with a fee allowance, uses next-open prices and assumes immediate sale proceeds. The hosted strategy uses the configured allocation and actual funding gates. Earlier history had very sparse special sessions. The replay uses the cached universe, omits unavailable signals, and does not establish point-in-time membership, returns or fill quality.

Commands used for verification, with the integration tests restricted to a disposable instance

```sh
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest -q tests/strategies tests/app/test_index_refresh.py --tb=short
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/alembic -c backend/alembic.ini upgrade head
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest -q tests/integration/test_index_ingestion_postgres.py tests/integration/test_assistant_candles_postgres.py tests/assistant/test_candles.py tests/broker_api/test_daily_candle_finalization.py tests/app/test_index_refresh.py --tb=short
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 45 .venv/bin/python -m pytest -q tests/broker_api/test_daily_candle_finalization.py tests/app/test_index_refresh.py tests/strategies/test_nifty500_dual_engine.py --tb=short
PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 OPENBLAS_NUM_THREADS=1 PYTHONPATH=/home/krishna/quant-ml-india/.venv_local/lib/python3.11/site-packages .venv/bin/python examples/hosted_platform/replay_nifty500_dual_engine.py /home/krishna/quant-ml-india/storage/market_data/nifty500 --capital 100000
.venv/bin/ruff check backend/app/schedulers.py backend/broker_api/market/{daily_candle_finalization,index_history}.py examples/hosted_platform/{nifty500_dual_engine,replay_nifty500_dual_engine}.py tests/app/test_index_refresh.py tests/broker_api/test_daily_candle_finalization.py tests/integration/test_assistant_candles_postgres.py tests/strategies/test_nifty500_dual_engine.py
```

### 5.36 Whole-share sizing, backfill and release candidate · 21 December 2026

Krishna approved the active momentum cap and ranked substitutions for this strategy. Live operation still requires separate authorization.

**Paper candidate.** Size momentum using the setup budget multiplied by its current 0%, 50% or 100% exposure. Aim for 15 equal allocations. Cap each momentum target at 10% of the active momentum amount at evaluation prices. A whole share exactly on the boundary fits. Retain the monthly ranking and use deeper ranks when minimum share costs displace a selection. Cash can remain when another whole share would overshoot the ceiling, worsen the fit or exceed available capital. Recheck on regime changes and when a holding exceeds the ceiling. The five pullback slots are separate. An overlapping stock can exceed this percentage in the combined book. No intraday cap, change to an existing live book or evidence of optimal returns is implied.

**Observed.** At approximately 10:53 IST, 27/500 quotes exceeded ₹7,000, including 5/50 NIFTY 50 and 0/14 NIFTY Bank. Kite supplied batch last prices without exchange timestamps in this sample. The first 15 ranks through 18 December had just one above ₹7,000, MTARTECH at ₹7,341.50. At ₹1 lakh active the candidate retained all 15. At ₹50,000 active it excluded SANSERA and MTARTECH, selected HONASA and SONACOMS, and left ₹1,134.53. Over 60 archived first-of-month opens at a fixed ₹50,000, the 10% rule displaced 49/900 original picks versus 69/900 with a strict equal-share maximum. This checks ranking fidelity using cached membership. It does not measure relative returns. DeepSeek Flash reviewed the 500-row sample in Pi. Local evidence is in `_local/dual-release-20261221/price-review.md` and its two CSVs.

**Production history repaired.** After a verified database backup, 33 requests added 4,854 missing bars. The 253-session window now has 125,692 member bars through 18 December. All four internal or trailing gaps in §5.35 are resolved. Ten contiguous shorter histories still lack older data from the provider and stay out of the 252-session ranking. The three index series each have 253 verified daily bars. Existing bars and trading permissions were preserved.

**Release status at 11:06 IST.** The candidate adds the late roster check, post-close history repair and Kite REST timestamp mapping. The new strategy checks both receipt and exchange time, with a five-second limit. Candidate `dual-1563ca934ed1` passed image file and import checks, read-only journal replay and a deployment dry run. The one-time user timer `kite-dual-release-20261221.timer` is scheduled for 15:47 IST. It requires unchanged files, an idle system and the existing writer and grant checks. The paper definition is unscheduled with no new grant. Verify deployment and version registration from `_local/dual-release-20261221/release.log` after the window. No commit, push or real-money test in this step.

**Verification.** Strategy and scheduler tests passed 1,381 with 76 subtests and 2 environment skips. Quote tests passed 10 with 166 deselected. The focused strategy run passed 11. The 1,240-session replay had 305 sessions with trades, 29 with both engines, 18 with overlap and six handoffs. Counts overlap. The two pre-existing Ruff findings in §5.35 remain.

```sh
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 180 .venv/bin/python -m pytest -q tests/strategies tests/app/test_index_refresh.py --tb=short
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 75 .venv/bin/python -m pytest -q tests/api/test_worker_market_depth.py tests/api/test_algo_worker_api.py -k 'quote or depth or market_snapshot' --tb=short
PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 OPENBLAS_NUM_THREADS=1 PYTHONPATH=/home/krishna/quant-ml-india/.venv_local/lib/python3.11/site-packages .venv/bin/python examples/hosted_platform/replay_nifty500_dual_engine.py /home/krishna/quant-ml-india/storage/market_data/nifty500 --capital 100000
PYTHONPATH=examples/hosted_platform .venv/bin/python _local/dual-release-20261221/analyze_alloc.py
PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 OPENBLAS_NUM_THREADS=1 PYTHONPATH=examples/hosted_platform:/home/krishna/quant-ml-india/.venv_local/lib/python3.11/site-packages .venv/bin/python _local/dual-release-20261221/historical_check.py /home/krishna/quant-ml-india/storage/market_data/nifty500
.venv/bin/ruff check backend/app/schedulers.py backend/broker_api/market/{daily_candle_finalization,index_history}.py examples/hosted_platform/{nifty500_dual_engine,replay_nifty500_dual_engine}.py tests/app/test_index_refresh.py tests/broker_api/test_daily_candle_finalization.py tests/integration/test_assistant_candles_postgres.py tests/strategies/test_nifty500_dual_engine.py backend/api/services/market_data.py tests/api/test_worker_market_depth.py
python3 -B _local/dual-release-20261221/deploy.py
```

### 5.37 Production deployment · 21 December 2026, 11:13 IST

Krishna requested immediate deployment during market hours. The one-time release applied only a time exception. Idle, single-writer, unchanged-grant and backup checks passed. This supersedes the afternoon schedule in §5.36. The 15:47 timer was stopped and verified absent.

- Deployed API image `dual-1563ca934ed1` over `57f3b88`. All four production file hashes matched. API, gateway, runner and unchanged frontend healthy. No commit, push or schema change. Preserve the release manifest until source is committed.
- Registered NIFTY 500 Dual Engine v1, source digest prefix `4e8453797900`, universe `nifty500-dual` with 500 members. Paper default, approval based. Production SELECT verified zero schedules, jobs and grants for this strategy. All three rosters complete. No strategy run or live proof.
- Ran `bash _local/dual-release-20261221/release-now.sh`. Both post-release passes of `python3 -B _local/dual-release-20261221/verify.py` passed all 23 checks each. Read-only journal replay matched 23 live and 10 paper trades before and after release. Backup inventory `rollback-20261221-111201-dual-1563ca9`. Evidence in `_local/dual-release-20261221/release.log`.

### 5.38 AI page crash fixed in production · 21 December 2026, 11:26 IST

The signed-in page returned HTTP 200 but crashed while rendering because the Journal layout alone mounts WorkspaceProvider. The earlier component test mocked that provider. Sonnet 5.5 provided an implementation from a synthetic example without access to the repository. The owner authorized the immediate frontend-only deployment.

- `frontend-next/features/assistant/components/assistant-home.tsx` reads the Journal mode only on Tools, without requiring the Journal layout.
- `frontend-next/components/workspace/workspace-provider.tsx` exposes the existing initial mode reader and handles blocked session storage.
- `frontend-next/features/assistant/components/assistant-home.test.tsx` removes the mock and tests saved paper mode and explicit live links.
- `documents/kite-algo-platform-reference.md` describes the route and browser verification.
- `AGENT_MEMORY.md` records the release.

The new regression test first reproduced the exact production exception. After the patch, 18 tests passed, TypeScript passed and the Next production build passed. The two existing ESLint react-hooks/set-state-in-effect errors at workspace-provider.tsx lines 264 and 290 also occurred on HEAD at 261 and 287. Both assistant files passed lint.

```sh
cd frontend-next
npx vitest run features/assistant/components/assistant-home.test.tsx features/assistant/components/assistant-links.test.tsx tests/workspace-provider-sync.test.tsx
npx tsc --noEmit
npx eslint components/workspace/workspace-provider.tsx features/assistant/components/assistant-home{,.test}.tsx
git show HEAD:frontend-next/components/workspace/workspace-provider.tsx | npx eslint --stdin --stdin-filename components/workspace/workspace-provider.tsx
npx eslint features/assistant/components/assistant-home{,.test}.tsx
```

Frontend image `ai-8f34ec7b8f57` is healthy. Verified all five AI tabs and paper and live Journal links at 1366 and 390 px in Chrome on the candidate and production. Browser writes blocked. Two passes of 23 HTTP checks each succeeded. Trading services kept their IDs and start times. Writer and grants unchanged. Evidence in `_local/ai-page-20261221/{candidate,deploy}.log`. No commit or push.

### 5.39 Code strategies in the Strategies list · 21 December 2026

Krishna approved linking the existing setup and deploying the fixes. The list reads ideas, and the hosted API used to save a setup without creating its list entry. The existing setup `hs_498dfb1595ea4d699d6172f3023efcd1` now belongs to code idea `si_bb3b8a115a9ba9a8cde162d5773f80da`. The display name across the idea, setup and hosted record is **NIFTY 500 Momentum & Mean Reversion**. Historical v1 source, schema, decision IDs and universe remain unchanged. The name in §5.35–37 describes that earlier release.

The design review with Opus 5.5 via Pi covered three decisions. Keep one list entry per new code strategy. Separate a Practice save from starting work. Make the first example observable and reopen the saved file directly. A failed version request can leave a visible setup that needs a version. Retry or open Advanced. No background draft service was added.

**Files changed**

- `backend/api/routers/strategies.py` requests a list entry on public hosted creation.
- `backend/strategies/repository.py` creates the owner’s idea and linked setup atomically, preserving builder grouping.
- `tests/api/test_strategies_api.py` checks list visibility, owner isolation and duplicate names.
- `tests/integration/test_hosted_strategy_foundation_postgres.py` verifies PostgreSQL grouping, rollback and builder behavior.
- `frontend-next/features/ideas/components/ideas-list-page.tsx` distinguishes New code strategy from Build options.
- `frontend-next/features/ideas/components/idea-page.tsx` opens the existing single setup through Edit code.
- `frontend-next/features/strategies/components/hosted-strategy-detail-page.tsx` anchors the version editor.
- `frontend-next/features/strategies/components/hosted-strategy-composer.tsx` adds Practice save, source download, starter reset, inline help and list refresh.
- `frontend-next/features/strategies/components/hosted-strategy-composer.test.tsx` tests the read-only starter and save path.
- `frontend-next/features/strategies/components/hosted-composer-parts.tsx` describes the static code check.
- `frontend-next/features/strategies/lib/starter.ts` prints the price and stops on missing or stale prices.
- `tests/strategies/test_hosted_starter_source.py` checks the output and unavailable-price cases.
- `examples/hosted_platform/nifty500_dual_engine.py` updates the example heading.
- `examples/hosted_platform/nifty500_dual_engine.schema.json` updates the schema title.
- [Code strategy guide](../code-strategies.md) takes a first-time author from a blank editor to the run log and a reusable parameter.
- `README.md` links the guide from Quick links.
- `sdk/python/README.md` links the hosted walkthrough.
- `documents/kite-algo-platform-reference.md` explains creation, visibility and version registration.
- `documents/plans/2026-12-17-autonomous-master-plan.md` records the current name in §0 and the release here.
- `AGENT_MEMORY.md` supersedes the unlinked-setup status.

**Checks** from the repo root, with disposable PostgreSQL on port 15433 for the foundation test only. Counts overlap because the starter checks were repeated after the logging change.

```sh
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 210 .venv/bin/python -m pytest -q tests/strategies tests/api/test_strategies_api.py tests/platform/test_strategy_ideas.py tests/api/test_hosted_starter_first_read.py --tb=short
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test HOSTED_FOUNDATION_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest -q tests/integration/test_hosted_strategy_foundation_postgres.py --tb=short
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 65 .venv/bin/python -m pytest -q tests/strategies/test_hosted_starter_source.py tests/api/test_hosted_starter_first_read.py --tb=short
cd frontend-next
npx vitest run features/strategies/components/hosted-strategy-composer.test.tsx features/strategies/components/hosted-strategy-detail-page.test.tsx features/ideas
npx eslint features/strategies/lib/starter.ts features/strategies/components/hosted-composer-parts.tsx features/ideas/components/ideas-list-page.tsx features/ideas/components/idea-page.tsx features/strategies/components/hosted-strategy-composer.tsx features/strategies/components/hosted-strategy-composer.test.tsx features/strategies/components/hosted-strategy-detail-page.tsx
npx tsc --noEmit
```

Backend 1,411 passed, 2 skipped and 76 subtests passed. PostgreSQL 10 passed. Final starter checks 7 passed using synthetic prices. UI 47 passed in four files. ESLint and TypeScript passed. Verified the documented starter matches the editor exactly, compiled the Python examples, parsed the JSON and checked the guide's links.

**Production** at 12:13 IST. API and frontend `code-750c094029ba` healthy with the original runner and gateway images. Verified backup index, journal replay (23 live, 10 paper), unchanged grants and writer ownership, and two rounds of 23 HTTP checks after each rollout. Chrome at 1366 and 390 px verified one active list entry, Edit code opening the existing source, and the starter, readiness and save control in the candidate and deployed UI. No browser creation or launch in production. Read-only verification found zero unlinked strategies. The linked setup is in Practice with approval required and zero schedules, jobs or grants. No broker action, commit or push. Evidence in `_local/code-create-20261221/{candidate,release}.log`. Hindsight retain returned database recovery mode.

### 5.40 NIFTY 500 Momentum & Mean Reversion · 21 December 2026 Practice check

**Blocked before proposal.** One paper session requested with ₹100,000 simulated from the replay, approval based. The main setup's first job `hsj_a32e8599e35f4643a7edb21a519dc298` expired before handoff because I disabled the schedule while queued (`session_schedule_changed`). The dated slot cannot replay. An isolated Practice copy with the same v1 digest ran job `hsj_fa23da8ab08549798089f5a43df5997d` from 14:35:56 to 14:36:21 IST. Exit 1, `Incomplete or stale portfolio quotes` at the [freshness check](../../examples/hosted_platform/nifty500_dual_engine.py#L295). Both schedules disabled, copy archived, original active. Verified zero session decisions, plans, execution requests or grants across both. No orders.

Read-only reconstruction at 14:37 IST showed 48.48% breadth and 15 momentum candidates, no pullbacks. All three REST samples returned all 15. Three exchange timestamps exceeded five seconds in the first sample, none in the second, two in the third. The original error did not identify the specific quote. Next candidate change is a bounded retry of the complete batch and clear reporting without relaxing freshness. A single-session launch would avoid the schedule workaround. No changes to deployed code. No fills or accounting verified.

Local commands (one-off audit record, do not rerun launches) after sourcing the local UI session helper and setting PYTHONPATH to `_local/dual-release-20261221` were `python3 -B _local/nifty-practice-20261221/check.py start`, `python3 -B _local/nifty-practice-20261221/practice.py create start`, and `python3 -B _local/nifty-practice-20261221/archive.py`. Read-only diagnostic via `docker exec -i -e PYTHON_DOTENV_DISABLED=1 -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=18000' kite-app python -B - < _local/nifty-practice-20261221/quotes.py`. Evidence in `_local/nifty-practice-20261221/{practice,quotes}.log`.

### 5.41 Investing quote age and NIFTY 500 portfolio compilation · 21 December 2026

**Decision.** Krishna approved a three-minute limit for portfolio sizing, configurable in the investing strategy. Trading defaults stay unchanged. The existing ₹100,000 simulated budget was recorded only on Practice setups. No live grant, automatic schedule, migration or broker order. The original setup remains approval-based.

**Changes**

- `examples/hosted_platform/nifty500_dual_engine.py` checks receipt and exchange time at sizing, honors feed staleness, retries stale/incomplete batches twice at two-second intervals, and checks age again at decision time. Before requesting buys it reads the held targets again at 15 seconds or tighter, checks the whole-share budget, momentum cap, market and holdings. Reductions alone skip the new buy check. Only decision submission gets a 45-second HTTP timeout. Live CNC pre-send checks are unchanged.
- `examples/hosted_platform/nifty500_dual_engine.schema.json` exposes optional `sizing_quote_age_s` (integer 1–180, default 180).
- `tests/strategies/test_nifty500_dual_engine.py` covers age boundaries, batch retries, account limits, price refresh, no extra check for reductions and transport timeout restoration.
- `backend/broker_api/instruments/catalog.py` adds a bound symbol list to the existing as-of query.
- `backend/strategies/compiler/base.py` groups portfolio coordinates by exchange and excludes ambiguous matches at the pinned generation.
- `backend/strategies/compiler/target_weights.py` uses batched mappings in revision order, retaining all zero-weight members.
- `tests/strategies/test_proposals.py` checks historical remapping, exchange isolation, missing and ambiguous symbols.
- `documents/code-strategies.md` explains session setup, the allocation requirement and sizing settings.
- `documents/kite-algo-platform-reference.md` documents portfolio checks and the batched read.
- `documents/plans/2026-12-17-autonomous-master-plan.md` and `AGENT_MEMORY.md` record the release and evidence.

**What happened.** Practice v2 got through selection and validation. Its SDK timed out after 10 seconds while delivery took 14.392 seconds. Practice v3 allowed more time but delivery held the job lock for about 15 seconds and the attempt required recovery. Both test setups had zero execution requests and order steps. The regular paper reconciliation endpoint verified the interrupted attempt, and both test entries were archived. The compiler had resolved the 500 symbols with individual database queries. The candidate recompiled both stored snapshots read-only in 0.086 s and 0.051 s, with exact equality of the logical and resolved plans. Those two timings measure compilation, not end-to-end time.

**Tests** from the repo root. Counts overlap.

```sh
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest -q tests/strategies/test_nifty500_dual_engine.py --tb=short
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest -q tests/strategies/test_nifty500_dual_engine.py tests/strategies/test_proposals.py --tb=short
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test timeout 270 .venv/bin/python -m pytest -q tests/strategies --tb=short
PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test PROPOSALS_PG_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test .venv/bin/python -m pytest -q tests/integration/test_proposals_plans_postgres.py --tb=short
python3 -B _local/nifty-batch-20261221/compare_runner.py
```

13 focused passed, 74 paired passed with 14 subtests, 1,382 strategy tests passed with 76 subtests and 2 skipped. All 19 PostgreSQL tests passed on disposable port 15433. Both read-only comparisons passed. Local evidence in `_local/nifty-{v2,v3,batch}-20261221/`. No commit or push.

**Deployed** 15:01 IST. API `code-9647fa6f214e`, rollback inventory `rollback-20261221-145933-code-9647fa6`. All three deployed hashes verified. Two passes of 23 checks and both journal replays passed, live grants and writer unchanged. Original setup `hs_498dfb1595ea4d699d6172f3023efcd1` pinned to v3 `hsv_917910d0ca8e421183fbf45ddc79b257`, digest prefix `660f7038497d`, ₹100,000 paper allocation, disabled NSE schedule with start offset 0. Earlier versions remain immutable.

**Practice verification** at 15:01–15:02 IST. The original dated slot was already consumed. An isolated test with the same source digest, parameters and paper permissions used setup `hs_fb6df9e5288148258c8c7366f5fbe9bf`, job `hsj_a07a46eed52e460898dcf04befbdf7f1` and request `48a3f4e7-e3a4-4ea4-b545-384f29ff31b7`. Approved only the matching simulation. Breadth 48.48%, 15 momentum names, no pullbacks. Decision delivery 0.384252 s. Checked target ₹99,495.82. All 15 simulated buys filled, 94 shares for ₹99,490.52 before costs. 485 zero-delta members. No pending quantity, no broker order IDs. Child exit 0. First projected position read returned zero. The paper-only rebuild folded 15 facts with no anomalies or unresolved identities. Compared each symbol and net quantity against the frozen target with zero differences. The simulated positions remain on the separate Practice setup, both schedules off. Do not start a duplicate portfolio on the same paper account. No evidence yet for opening time, later rebalances, exits or live trading. The explicit refresh did not prove automatic UI publication after fills.

Release commands recorded for traceability only. The one-off test launch must not be repeated against the held book.

```sh
python3 -B _local/nifty-batch-20261221/deploy.py apply
python3 -B _local/nifty-v3-20261221/deploy.py deploy
python3 -B _local/nifty-v3-20261221/retest.py verify trial
```

### 5.42 Practice holding prices and the NIFTY 500 decision · 21 December 2026

The prior overview could price only 5 of the 15 Practice holdings because it relied on the connected Kite portfolio. The saved quantities and 15 fills matched. The new read-only view uses the paper book, matching stream prices and dated closes. All 15 verified closes for December 21 total ₹99,272.34 against ₹99,490.52 in simulated purchases, a ₹218.18 loss before costs. Ranking, breadth and the trend window describe the saved decision. The 40% rule, strategy source, schedules and grants are unchanged.

**Changed files**

- `backend/api/routers/platform.py` adds the owner-only Practice read.
- `backend/platform/owner_views.py` scopes marks to the paper book, selects completed daily candles and recognizes the reviewed NIFTY 500 source and matching allocation.
- `frontend-next/lib/owner/api.ts` types the new response.
- `frontend-next/lib/owner/queries.ts` loads Practice marks independently of the connected account.
- `frontend-next/features/strategies/lib/overview.ts` accepts exchange-qualified prices for results.
- `frontend-next/features/strategies/components/strategy-overview-tab.tsx` shows price sources and the saved investing decision. Options use their separate overview.
- `tests/platform/test_owner_views.py` checks decision attribution and suppressed explanations on mismatch.
- `tests/integration/test_session_decisions_postgres.py` checks incomplete candles and isolation of accounts and environments.
- `frontend-next/features/strategies/components/hosted-strategy-detail-page.test.tsx` covers valuation, ranks, the explanation and a mismatched live tick.
- `documents/kite-algo-platform-reference.md` records the endpoint, fallback and display restrictions.
- `documents/plans/2026-12-17-autonomous-master-plan.md` records the checks and release.
- `AGENT_MEMORY.md` records the handoff.

**Verification** · 24 backend tests, 1 PostgreSQL test on a disposable database at 127.0.0.1:15433 and 32 frontend tests passed. ESLint, TypeScript and the production build passed. A first offline build could not reuse npm layers and was canceled. The standard build reused the cached dependencies.

```sh
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/platform/test_owner_views.py -q -x
SESSION_DECISION_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest tests/integration/test_session_decisions_postgres.py -q -x -k practice_prices --tb=short --disable-warnings
cd frontend-next
npx eslint features/strategies/components/{strategy-overview-tab,hosted-strategy-detail-page.test}.tsx features/strategies/lib/overview.ts lib/owner/{api,queries}.ts
npx tsc --noEmit
npx vitest run features/strategies/components/hosted-strategy-detail-page.test.tsx features/strategies/lib/overview.test.ts
```

**Deployed at 17:14 IST.** API `code-58a8882c76c8`, UI `code-ad9af65cd062`. Verified backup and rollback inventories `rollback-20261221-170834-code-58a8882` and `rollback-20261221-171343-ui-ad9af65`. The first UI candidate failed a browser check because the API represents decimal prices as strings. Normalized the price and covered this exact case before deploying the UI. Chrome at 1366 and 390 px verified 15 closing prices, ranks, valuation, P&L and the saved decision on the final candidate and production. Unauthorized requests, missing IDs and live setups were refused. Two rounds of 23 checks after each rollout, journal replay (23 live and 11 paper), gateway, runner, API, frontend and writer checks passed. No grant, schedule, strategy, migration or broker order changes. Live quote substitution verified with simulated ticks only. Evidence under `_local/practice-overview-20261221/{release.log,ui3/release.log}`. No commit or push.

### 5.43 Next phase planning and baseline · 21 December 2026

[§4.16](#next-phase) is the proposed sequence. §5.42 was committed locally as `5708fc0`. Earlier same-day work is still separate. Read-only manifest checks matched the assistant page, code creation, compiler, v3 and final overview files. The earlier investing manifest differed only on the strategy and schema superseded by v3.

At 18:03 IST the application's read-only market tools reported complete memberships of 50/50, 500/500 and 14/14. Membership completeness alone does not establish weight or price quality. NSE CM calendar v4 reported an expiry warning with coverage through 31 December 2026. A cross-year request failed. The covered range returned verified regular sessions on 22–24 and 28–29 December with 25–27 closed. Those are possible rehearsal dates only. The first genuine January rebalance remains unverified.

Documentation only. No activation, production repair, code change, broker action or new proof. First engineering check is automatic post-fill publication before any explicit rebuild in the existing PostgreSQL test.

### 5.44 Overall task list · 22 December 2026

[§4.17](#overall-checklist) consolidates the next phase and adds optional strategy reports. The existing NIFTY 500 v3 explanation remains in place. At 09:51 IST the app reported a successful 05:45 calendar refresh and an expiry warning with NSE cash coverage still ending on 31 December 2026. No rehearsal credit, schedule, release or live permission follows from this planning update.


### 5.45 Practice, reports and recovery · 22 December 2026

Krishna authorized deployment with schedules and live permissions unchanged. Stopped further offline rehearsals at his request. [Verification, changed files and commands](../operations/2026-12-22-release-checks.md) · [safety inventory](../operations/2026-12-22-safety-evidence.md) · [assistant pilot](../operations/2026-12-22-assistant-pilot.md).

- **Release** — Reconciled earlier work in `b99932a`, `ee2454d`, `363ae05`, `ef77014` and `c3581c0`. Implemented data repair `660edce`, journal `2fcb971`, reports `f5c12ff` and `9589944`, portfolio example `27f74f8`, Practice `2b1b524` and owner views `da5eb67`. Built from a clean Git archive of the affected source. The API and runner used their prior deployed images with updated API and SDK sources. Frontend used the full tracked frontend. Verified 548 manifest entries, 20 running API file hashes, three installed SDK hashes and three image IDs.
- **Production** — API and runner `code-78a907fa9b5d`, frontend `release-78a907fa9b5d`. Verified backup inventory `rollback-20261222-105055-code-78a907f` and frontend rollback `rollback-20261222-105326-ui-78a907f`. Gateway restarted on its existing image. Schema unchanged at `20261220_learning`. Idle gates, single writer, grants and schedules verified. Two passes of 23 checks after each switch, read-only journal replay of 23 live and 11 paper records, and signed-in 1366 and 390 pixel checks on candidate and production passed. The held book showed all 15 prices, ranks and its saved explanation. No strategy activation, new order, production correction or live qualification.
- **Remaining** — Confirm official 2027 dates, segment cutoffs and listing dates. Seven historical projections were stale relative to fills, including two with incomplete option ledger matching. Broker confirmation and repair remain separate. Load timing still failed and live restart stays off. The new reports work in focused tests. A populated production example, actual protected option phone check, AI provider checks, five-session pilots, genuine monthly rebalance and approved real-money lifecycles remain open. The hosted v3 portfolio was left intact. §4.18 is an offer for review only.

### 5.46 SDK design interview · 22 December 2026

Expanded [§4.18](#sdk-redesign) after a 14-question review with the same Pi Anthropic Opus 5.5 session covering authoring, data, research, dashboards, trading, investing, performance, skills and deployment. Krishna clarified that ML illustrates a user library choice. Dropped model packaging, hosted inference and ML dependency policy from the SDK design. Kept one package, optional local research and an owner-reviewed PC handoff. Retained existing checkpoint restrictions and the server's authority over trading.

Read-only status at 11:42 IST showed 50/50 and 500/500 fundamentals records with no missing symbols and all 500 confirmed within 34 hours. The latest NIFTY 50 pass skipped 50. The NIFTY 500 pass recorded 50 changed, one unchanged, 449 skipped and zero failed. A changed page is not proof of a new earnings release. Verified the local Quant ML India Parquet metadata and schema against source snapshot `5f1ed7f`. No refresh, software implementation, production action, strategy change, commit or live permission.

### 5.47 SDK 0.15.0 · 22 December 2026

Krishna approved pushing the 112 earlier development commits plus the reviewed changes to GitHub and publishing via the matching release tag. [Guide](../../sdk/python/README.md#write-a-strategy-on-your-pc) and [checks](../operations/2026-12-22-sdk-015.md). Sonnet 5.6 assisted on authoring, discovery, CLI, data, simulation, examples and the import UI. Reused DeepSeek 4.1 Flash for portable skill drafts. The orchestrator reviewed and integrated the changes.

- **S1–S3** — Five CLI commands, offline catalog with optional supplied profile, static checks, three Practice templates, four project-local skills and existing bounded reports. Runtime profile collection is manual. No claim of full static analysis, first-decision performance or new schedule-aware phone diagnostics.
- **S4–S6** — Optional local research, mapped daily data, point-in-time filtering for dated observations, next-bar simulation, comparisons, bounded trials, read-only options study and receipt explanations. Synthetic checks in a separate directory. No real archive study in this checkout. NIFTY 500 example differs from hosted timing and uses the existing allocation functions. Corporate actions need resolved inputs. No simulated option execution, fundamental refresh redesign or qualification credit.
- **S7** — Save a reviewed first Practice version only, with digest, permissions, server checks and readback. Existing books, checkpoint migration, rollback, activation and live operations remain outside this path. No production restart, migration, broker action or schedule change.

### 5.48 SDK release correction · 22 December 2026

GitHub received the 112 commits and `3e0bc64` on development. [The 0.15.0 build](https://github.com/krishna-vinci/kite-algo/actions/runs/50995346342) failed at test collection with missing `psycopg`, before the publication job. At Krishna’s request preserve that tag and use 0.15.1 with the explicit `postgresql+psycopg2` test driver used by the backend. SDK behavior is unchanged. [Verification notes](../operations/2026-12-22-sdk-015.md).

### 5.49 SDK 0.15.1 published and installed · 22 December 2026

The [verification build](https://github.com/krishna-vinci/kite-algo/actions/runs/50995818743) and [tagged release](https://github.com/krishna-vinci/kite-algo/actions/runs/50996088574) passed at `5d16cb6`. Installed [kite-algo-worker 0.15.1](https://pypi.org/project/kite-algo-worker/0.15.1/) from PyPI in the separate research environment. All 66 Python and skill files matched. The published package passed 25 synthetic checks. A fresh Sonnet 5.6 session using only packaged material produced two report examples. Both validated, handled missing data, flagged an older target without reports and stopped at local export. [Checks and limits](../operations/2026-12-22-sdk-015.md). The separate MCP HTTP job failed. No app deployment, activation or trading permission.

### 5.50 Production SDK runtime and MCP test fixture · 22 December 2026

Krishna approved the app and runner deployment. Deployed the API and runner as `code-a7b8e319a479` and web app as `release-a7b8e319a479` from `70ab640` and matching PyPI 0.15.1 runtime sources. Kept the research modules, datasets and extra dependencies out of production. The existing worker gateway reconnected with the API. Verified a database backup and retained rollback images. All seven service health checks passed. Confirmed 57 API and 54 runner hashes, one writer, no unsettled work and unchanged schedules, grants and schema `20261220_learning`. Private evidence is in `_local/sdk015-release/`.

The existing 15-position Practice book passed read-only checks. At 1366 and 390 pixels a signed-in browser opened a locally exported ETF file on the new strategy page. Static readiness returned 200 and the Practice save button became available. No save, schedule, activation, broker action or live qualification. The separate research environment remains on the published wheel.

The MCP fixture failed because the HTTP server required a bearer token. `tests/mcp/test_go_parity.py` now generates one per isolated server and authenticates the client. The service and its authentication policy are unchanged. Local verification passed.

```sh
/usr/local/go/bin/go build -C mcp/go -o /tmp/ka-sdk22/kite-algo-mcp ./cmd/kite-algo-mcp
KITE_MCP_PARITY_BIN=/tmp/ka-sdk22/kite-algo-mcp .venv/bin/python -m pytest tests/mcp -q --tb=short
# 5 passed
/usr/local/go/bin/go test -C mcp/go ./cmd/kite-algo-mcp -run 'TestValidateHTTPToken|TestBearerGuard' -count=1 -v
# 2 tests and 21 subtests passed
```

### 5.51 SDK Practice check and qualification review · 22 December 2026

**Practice only.** Imported a one-share, paper-only NIFTYBEES diagnostic from the published SDK 0.15.1 through the signed-in app. Confirmed the exact source, paper account, empty book, fresh quote and absent schedule. Started one finite job. The request waited for manual Practice approval, then recorded one simulated CNC fill at ₹288.64. One holding, the decision-linked report and the fill matched on desktop and mobile. The simulated unit remains in that isolated book. The job stopped. No change to schedules or grants, no live action. The timeline incorrectly described the manual owner approval as automatic. The execution request recorded manual approval with no grant. Track the display correction separately. Private evidence in `_local/etf-check22/`.

**Research stays separate.** Compared the published SDK and NIFTY 500 example with the frozen §5.34 pair on 115 archived sessions. All six monthly Top 15 lists matched. Three of 170 pullback candidate observations differed due to the full 200-session history requirement. Breadth crossed the 40% cutoff differently twice. The original study and the whole-share, next-open simulation are not performance-equivalent. Keep the approved §5.35 rules unchanged. Research files and measurements remain outside the repo in the separate SDK research workspace.

**Qualification remains on hold.** The [action inventory](../operations/2026-12-22-safety-evidence.md) still applies. The available engineering template has no complete candidate identities for its 13 actions. The checker returned unqualified as expected. No signed candidate bundle was located in the reviewed evidence. This manual diagnostic earns no scheduled H2 credit. Neither a replay nor a single portfolio run establishes five clean, shadow-compared sessions. Clear the load and recovery gates, pin the intended candidate and policy, collect the five sessions including a due action and verify missed-period handling. Seek separate bounded owner approval for each proof. No automatic grant, live restart or ATO activation.

Rechecked the authenticated MCP fixture from §5.50. Five tests passed. The MCP correction and progress log are separate from the web-only timeline fix.

### 5.52 Two owner-approved Practice checks · 22 December 2026

Only simulated execution was approved. The API and runner were unchanged. Private evidence and exact test commands are in `_local/qualification-20261222/` and `checks.md` there. The [qualification gates](../operations/2026-12-22-safety-evidence.md) remain open.

**H3 · NIFTY 500 Momentum & Mean Reversion.** Checked the existing approval-based ₹100,000 paper setup, version `660f7038497d`, against the original 15 holdings and all 500 current members. Repeated the independent calculation before launch with the same result. The schedule was enabled at 14:59:30 IST, fired once at 15:01:08 and was confirmed disabled at 15:01:11 after the job launched. At 15:01:39 the decision recorded `noop`. Breadth was 229/493 (46.45%) against the 40% cutoff. The NIFTY 500 close of 23,907.50 was above its 200-session average of 22,863.753. Full momentum, no pullbacks and no resize at ₹99,044.28. All 15 quantities and 490 ranked names matched. No new request or fill. The Practice holdings endpoint returned all 15 prior closes, ranks and today's reason. The comparison initially treated the holdings list as ranked. The strategy builds that list from the quantity map. The actual rank comes from the separate ordered `ranking` field.

**Data caveat.** Archived inputs reproduce all 490 ranks from the 21 December decision. On the later candle snapshot, 481 of the 490 comparable 18 December closes and 356 rank positions differed. Top 15 membership was unchanged. Preserve the inputs used at decision time and investigate the close revisions before treating a later historical reconstruction as equivalent. The monthly ranking stayed pinned today.

**Sale followed by a reversing signal.** A separate disposable PostgreSQL probe passed the example's target weights through the paper compiler, admission, reservation, executor and fill projection. Injecting a change from full to zero momentum after the sale did not replace the approved plan. A full, funded sale released the original buy. The next settled evaluation computed a fresh zero target. A half fill blocked the replacement with `FINANCING_UNSECURED` and the intermediate book required reconciliation. This is synthetic evidence. Today's scheduled hold did not test a real multi-session transition or delayed approval.

**Targeted checks.** 355 passed, including the two opt-in rollback cases rerun separately and two local reversal probes. With concurrent decisions, the short PostgreSQL diagnostic committed 65/65. In six samples per condition, the slowest claim and simulated handoff took 34.137 and 206.036 ms for one breach, 70.148 and 435.107 ms for three. This does not clear the 20-setup load, restart or full rollback gates.

**H1 · NIFTY paper spread.** One finite paper-only example, no schedule or grant. For this rehearsal the entry threshold was 25,000, expiry 29 December, one lot of 65, premium stop 20% and time exit 15:10 IST. Bought the 25,300 call at ₹200.35 at 13:28:04.797, then sold the 25,400 call at ₹147.40 at 13:28:05.799. The worker exited at 13:28:12.471. The server recorded one time trigger at 15:10:00.013, bought back the short at ₹198.35 at 15:10:00.277, sold the hedge at ₹263.60 at 15:10:02.409 and released ownership at 15:10:02.612. Four unique paper fills, both legs flat, no unresolved exit. Journal gross ₹799.50 less ₹26.34 simulated charges equals ₹773.16 net. Neither ATO nor GTT was involved.

**Monitoring limitation.** The journal recorded 1,177 spread observations. Its longest gap was 20.079 s ending at 13:35:10 IST. A read of yesterday's 500-member plan timed out in this interval, and the app logged a Redis read timeout in the positions tick loop. Both [plan detail routes](../../backend/api/routers/strategies.py#L2073) call [synchronous revalidation](../../backend/strategies/proposals.py#L782) on the event loop. The catalog had changed, so this plan requires 500 individual symbol resolutions. The timing is consistent with an event-loop stall but does not prove causation or a missed stop. Reproduce on a disposable stack with concurrent protection and compare the existing [batch resolver](../../backend/strategies/compiler/base.py#L236). Separately, the monitor login expired at 13:43. Read-only database checks continued until ownership changed at exit. The signed-in app and read-only journal independently confirmed the outcome.

**Decision.** Both rehearsals completed. Both workers stopped cleanly on attempt one. The schedule is back off. The grant and other-schedule snapshots matched before the portfolio launch and after the exit. No live requests or Kite writer claims recorded today through 15:10 IST. Seven older NFO projection rows still reconstruct to zero from saved records. No broker verification or repair. No live qualification credit claimed. The spread uses a paper-only source and lacks a complete independent decision tape. The scheduled portfolio held its book. Pin the intended candidate and policy, resolve the observation gap and remaining safety gates, and verify the latest five completed sessions per candidate against independent decisions including a due execution. Each live proof still needs separate approval.

### 5.53 Monitoring and previous-close follow-up · 22 December 2026

Local changes only. See [measurements, commands and outstanding checks](../operations/2026-12-22-qualification-followup.md). A 500-member synthetic revalidation fell from 1,002 SQL statements to 3 with batch mapping. Plan detail reads now use the synchronous worker pool. The exact cause of the 20.079 s Practice observation gap remains unproven. Added a bounded previous-session price check for 08:45 IST. Check coverage after deployment. No broker orders, production candle edits, grant or schedule changes in this follow-up.

Opus 5.6 supplied the SDK import guide, portfolio decision panel and [OpenAlgo review](../research/2026-12-22-openalgo-parity.md). Sonnet 5.6 contributed to the [onboarding and contributor documentation](../README.md). The review suggests itemised simulated costs, an options timeline and local research result comparisons after qualification. These are proposals only.

Both 20-setup runs persisted every offered decision but failed the relative protection p99 limit. The isolated candle aggregator fixture also lacks a referenced table. Keep live qualification open. No synthetic run counts as a Practice day.

### 5.54 Release rehearsal and protection review · 22 December 2026

**Hold live qualification.** Local candidate `c630143d8f74` fixes overlapping token refreshes, preserves evaluations when a waiter is cancelled, waits up to five seconds during graceful shutdown and counts calendar lookup time against the pre-open refresh budget. The candle fixture is fixed. See [measurements and commands](../operations/2026-12-22-qualification-followup.md#follow-up-on-22-december).

- 2,064 targeted passes and two skips. All 24 simulated exit claims overlapped plan reads and reached the simulated venue once each. The 20.079 s observation gap remains unexplained.
- Isolated upgrade, API crash recovery, full stack restart and rollback checks preserved the order, claim, writer and grants. The gateway and cross-UID check passed. The optional isolation probe failed. Leave automatic live worker restart disabled.
- The unchanged double-speed replay failed with 7,560 of 29,930 decisions committed. All five streams blocked on pending decisions. Protection p99 was 0.669 ms against 0.418 ms allowed. A separate 70-second ordered queue diagnostic committed 3,495 of 3,495. Keep the full-duration and peak checks open. No capacity increase or relaxation of the limits.
- Before any live proof, check the candidate on the deployment host, reconcile the seven historical NFO rows against broker evidence, verify close coverage, investigate the observation gap, and meet §4.9 including five qualifying Practice sessions per candidate with independent decisions. Obtain separate approval for each real-money proof. No new Practice credit, deployment, trading or schedule changes.

### 5.55 Wednesday 23 December 2026 · market-session plan

**Proposed only.** Use live quotes, read-only broker reconciliation and separately confirmed Practice runs. No real-money order is eligible on the current evidence. No approval carries over from 22 December. Keep the prior checks in §5.52–54. Reuse evidence where setup, source, policy, revision and action match.

| IST | Work and pass condition |
| --- | --- |
| 08:30–09:10 | Verify the actual deployed revision, intended setup, source and policy hashes, calendar, login, clock, writer, notifications and independent Kite access. Check prior-close coverage and freshness. The 08:45 repair exists only on the local candidate until released. Match the seven historical NFO rows, including two missing exit links, against fills and broker records. Separate existing CNC holdings. Record unresolved differences without repairing or trading them. |
| 09:15–09:45 | Check spot, forward, chain and both leg timestamps. With a permitted feed, capture ordered arrivals for a preselected 09:20–09:40 peak sample. Record gaps and freshness while opening the 500-stock plan. Compare feed, evaluation and journal timestamps around any pause. Do not disrupt the running service. |
| 10:00–15:10 | If Practice is confirmed and ready, observe one conditional NIFTY spread on the pinned candidate with a complete independent decision record. No forced signal. Verify hedge fill before short entry, protection after worker exit, short closure before hedge release and no outstanding orders. Use the recorded stop or time exit. No ATO. |
| 15:01 | If separately confirmed, observe one due Practice evaluation on the existing 15-stock book. Independently reproduce inputs, ranks, breadth, allocation, sizing and any change from the starting holdings. Keep the empty original paused. A correct hold proves the decision only. |
| After close | Check orders, fills, costs, claims, remaining exposure, journals and unchanged live authority. Verify temporary paper schedules are off. Compare finalized prices after the evening pass and again next morning. Count each category independently only if §4.9 and the [evidence requirements](../operations/autonomy-qualification.md#five-consecutive-practice-sessions) are met. Otherwise label the session diagnostic and record why. |

**Earliest possible window.** If 23 December qualifies as day one, the five scheduled sessions are 23, 24, 28, 29 and 30 December. Recheck exchange notices against the [NSE cash](https://archives.nseindia.com/content/circulars/CMTR71775.pdf) and [F&O](https://nsearchives.nseindia.com/content/circulars/FAOP71777.pdf) calendars. The [checker](../../scripts/autonomy_qualification.py) requires the supervised proof to occur on a later date. 31 December is conditional on all other gates passing, including full-session and peak replay, host recovery and gap review. Keep unattended worker restart disabled.

**First supervised live test once eligible.** Present the exact H1 two-leg spread, minimum permitted size, maximum loss including costs, margin buffer, entry window, stop, time exit, abort and expiry for separate owner approval. Skip on uncertain state or an expired window. Preserve protection, freeze new risk and reconcile before any retry. Confirm against broker evidence at close and next session. No rollout follows automatically.

### 5.56 Separate supervised rehearsal and overnight priorities · 22 December 2026

**Clarification to §5.55.** The December 31 estimate concerns the formal H1 proof under §4.9. Item 4 also allows a separately approved CNC rehearsal. That rehearsal can happen earlier. It earns no autonomous proof credit and grants no future authority. The following is a proposal. No trade, schedule, deployment or overnight job has been authorized by this entry.

**Proposed ten-hour work window, IST.** Use isolated fixtures, one integrator and a reviewer independent of the changes. Keep the deployed build stable until separately approved. A failed check stays visible. Avoid feature work and new services.

| Window | Parallel work | Evidence to deliver |
| --- | --- | --- |
| 22:00–22:30 | Integrator pins source, configuration and candidate identity. Identify existing tests and preserve the baseline. | One shared checklist, named file owners, release and rollback references. |
| 22:30–04:00 | Opus A checks the manual CNC path and historical attribution. Sonnet A prepares redacted comparisons with saved records. | Reproduce an ambiguous acknowledgement, repeated approval and a queued exit after a manual close in simulation. Verify at most one effect and no consumption of unrelated inventory. List missing broker evidence without guessing or modifying history. |
| Same window | Opus B traces the 20.079 s observation gap. Sonnet B checks simultaneous Practice and supervised evidence separation. | Correlate feed, protection, writer and journal clocks under portfolio reads and Redis delays. Verify that Practice cannot send a live order. Prove every simulated and manual record attributable, including after restart. |
| Same window, separate timed runs | Opus C compares strict and ordered processing under the same recorded arrivals. | Measure oldest tick age, backlog, ordered commits, scheduler lag and exit handoff. Preserve the unchanged release test. Avoid concurrent builds or unrelated load on the timing host. Start a full-session replay early only if the pinned candidate, input and isolated host are ready. A material fix requires a new run. |
| 04:00–06:30 | Integrator reviews small fixes and freezes a candidate. Separate Opus reviewer challenges the diff and evidence. | Targeted regression results, unresolved risks, and a repeat of affected crash, recovery and rollback checks. Preserve active protection. |
| 06:30–08:00 | Prepare separate verdicts for the supervised rehearsal, Practice evidence and autonomous release. | A short owner brief listing what passed, what is unverified, and exactly what still needs market data or approval. No deadline overrides a gate. |

**23 December, optional supervised CNC rehearsal.** Use the morning checks in §5.55. Before any order, verify the actual deployed path, account and holdings, unresolved claims, order history, sell authorization, manual access and monitoring. Establish that the outstanding timing and attribution issues do not compromise this path. Skip if uncertain. Avoid instruments held by other strategies or the owner. Do not leverage a Practice schedule or create a standing grant.

If ready, review one proposed transaction with Krishna around 10:00 IST. Present the exact instrument, side, quantity, limit, maximum outlay and loss exposure, fees, available cash, carry or exit plan, abort procedure and expiry. Require his explicit approval and presence. Use one submission, no blind retry on timeout, and reconcile orders, trades, holdings, charges and journal at close and next session. Any change or new attempt requires fresh approval. See [Kite order status and trades](https://kite.trade/docs/connect/v3/orders/).

**Practice can continue independently.** Keep the options and portfolio pilots in paper mode. Record all real activity separately. The [checker](../../scripts/autonomy_qualification.py) requires zero live writes for each Practice record and does not independently reconstruct that count. Reconcile the full account against the scoped evidence. If attribution or isolation is uncertain, mark the day diagnostic. Do not remove evidence to manufacture a clean session.

### 5.57 Revised use of the overnight window · 22 December 2026

**Proposed allocation superseding the timing in §5.56.** Give the first hour to focused diagnosis and the smallest verified fixes. Let long replays run separately on a quiet host. At the hour mark, record any open blockers, keep one owner on them and move the other agents to independent work. The time limit applies to initial triage. All release and money decisions remain evidence-based. Freeze the rehearsal build independently of feature work.

| Priority | Deliverable and owner | How to tell it works |
| --- | --- | --- |
| 1 | **Since entry** in the existing option position view. Opus owns contract identity and baseline selection. Sonnet owns the compact display. Reuse [sampled options data](../../backend/assistant/derivatives.py) and the recorded run. | Pin the actual expiry and legs even when ATM changes. Compare spot, paired premium and per-leg IV at entry and now. Show timestamps and gaps. Never substitute a different strike, imply a fill from a quote or show missing samples as zero. Start a new segment on adjustment. |
| 2 | **Compare with research** from a portfolio decision. Opus owns the comparison contract. Sonnet owns a bounded read-only export and local example. Reuse the [SDK comparison](../../sdk/python/kite_algo_worker/research/results.py). | Compare the same strategy, cutoff and price basis. Show the first differing date, stage, values and source. Check universe, closes, ranking, allocation, rounding, fills and fees. Missing inputs yield an explicit unknown. Research runs stay on the separate computer. |
| 3 | **Explain the net result** in Practice and Journal. Opus reviews fee logic. Sonnet owns fixtures and display. | Preserve booked results. Show gross, itemised estimated costs where verified, net, and actual broker charges where available. State the fee schedule date. Compare against redacted examples. Leave unsupported breakdowns unavailable. Never guess how the [old combined estimate](../../backend/paper_runtime/charges.py) splits. |
| 4 | **Daily exceptions** on the existing strategy page. Sonnet assembles the read-only view from decision reports, execution steps and monitoring evidence. | For one selected setup show planned versus filled, balance left, stale inputs, missing checks and unresolved work. Correct holds stay distinct from missed decisions. Link directly to evidence. Mark incomplete coverage. Keep Practice and live separate. |

Use one integrator and an independent reviewer for the changes. Prioritize completing the first two end to end. No new service, live write path, default schedule, deployment or grant follows from this proposal.

### 5.58 In-app AI design interview · 22 December 2026

**Decision C accepted.** See §4.15. Opus 5.6 High and Codex reviewed a specific reported failure. The [intent schema](../../backend/assistant/pi.py#L11) has no breadth time window. [Chat](../../backend/assistant/service.py#L206) calls [movers](../../backend/market/movers.py#L183) with the default 1D period. This explains how the response can use the previous close. The original conversation trace was not inspected.

**First acceptance case.** “In last one hour how much stocks gained in nifty 50” must use a common 60-minute interval for the constituents. State the actual IST endpoints, source times, coverage and count of positive changes. A constituent below yesterday's close can still be up over this hour. Verify each constraint against the original request. An unsupported or incomplete interval cannot silently become a different comparison. Follow-ups such as “which ones were still down for the day?” refer to that same set and time. A saved watch must preserve the requested rolling window. Design and testing still pending.

**Second decision C accepted.** Learn from questions, corrections, observed behaviour, strategy decisions and journal history. Investigate recurring patterns and possible biases, show sample sizes and contradictory evidence, and propose improvements. Behaviour alone never grants consent or changes a rule. Preserve local privacy, approved memory and explicit confirmation for recurring work.

**Second acceptance case.** Ask for NIFTY 50 technology members, EMA 8/16/50, RSI, distance from the close 30 days ago and contribution to NIFTY points in one question. The same general capability should answer other combinations. [The existing report](../../backend/assistant/nifty_report.py#L105) computes EMA 20/50 and RSI 14. [Attribution](../../backend/assistant/nifty_report.py#L180) uses dated rosters and weights. No special-case tech report planned.

**Proposed interaction from the Opus High review.** Keep a reproducible question with editable definitions. Start with explicit IT classification, daily completed bars, RSI 14 and a 30-trading-session comparison. Label the period for estimated points separately. Show missing coverage or historical changes in membership. If the owner says “only those above all three, and show their contribution today”, keep the previous selection and reference period, filter and recompute the contribution column. A future refresh should show membership changes without rewriting past results.

### 5.59 Screeners as saved analyses · 22 December 2026

**Owner decisions.** The assistant may investigate beyond the initial question and challenge assumptions. Answer the request first, keep additional findings inspectable and distinguish exploration from verified results. A screener is a reusable, interactive analysis. It must be useful with no filter, trigger, notification or schedule. Saving from AI creates a card in Screeners. Users can adjust the analysis, refresh it, choose live updates or a time schedule, and move useful work into their regular collection.

**Proposed design.** One Screeners page with My screeners and AI drafts. Both views open the same editor and result view. Each card shows a useful result, comparison period, timestamp and data coverage. Changing tabs or promoting a card preserves its identity, history and update settings. Keep previous results attached to the exact definition that produced them. Saving never implicitly activates recurring work. Notifications are optional and off by default.

**Acceptance example.** Save the NIFTY 50 IT question with all matching sector members visible. Compare the EMA columns, RSI, 30-session returns and estimated point contributions. Inspect a prior session, change a period in plain language or directly, and compare the recalculation. The original result remains reproducible. No alert is needed for any step.

**Implementation constraint.** The existing [runner](../../backend/screeners/runner.py#L137) evaluates stored candles. The [scheduler](../../backend/screeners/scheduler.py) polls due runs. A live quote, completed candle, dated earnings figure and earlier journal observation may update at different times. Show the basis of each and never represent scheduled polling as tick-by-tick updates. Product interview in progress.

### 5.60 Live NIFTY 50 movement screener · design interview

**Question 4 · owner chose C.** Support editable AI-created dashboards, tables, charts and metrics, user-defined analytical formulas, historical and cross-dataset comparisons, and reusable calculations across screeners. Keep the initial view simple. Expose advanced operations progressively through conversation and directly editable controls.

**Owner example.** Make it possible to scan constituents across 15 minutes, one hour, two hours and five hours without opening 50 charts. This should exercise the same editable analysis tools as other screeners. No notification required.

**Proposed design.** Start with signed returns to one common as-of time, sortable by any window. Summarize breadth by window using priced and missing counts. Compare two adjacent, non-overlapping 15-minute intervals to distinguish speeding up, slowing down and reversing. Keep the direction explicit. Do not infer independent confirmation from overlapping windows. Offer a separate comparison with that stock's typical move at the same time of day when adequate historical coverage exists. Ask which reference should drive the default ranking.

**Data checks.** Show incomplete windows as unavailable by default. If earlier sessions are requested, separate overnight gaps. Distinguish live estimates from completed bars. Check history and timestamps for every constituent. The [assistant history tool](../../backend/assistant/candles.py#L189) includes the 50 members only for daily data. Its index coverage alone cannot establish constituent intraday coverage. The [existing screener](../../backend/screeners/runner.py#L136) runs on stored candles. No new runtime or subscription was started.

**Owner clarification · pace of movement.** “Velocity” was tentative. The experience to capture is price action suddenly feeling faster, even when the net return is small. Question 5 remains open. Test the design with a smooth move and a choppy path ending at the same price. Proposed measure: compare the sum of absolute percentage moves at a fixed sampling interval over a short window with the preceding equal window. Show net direction separately. Flag inadequate sampling, gaps and near-zero comparison values. Keep the longer return columns for context. Confirm whether to surface rapid one-way moves, two-way swings or both.

### 5.61 Scalability of in-app AI research · owner decision

**Both movement types confirmed.** A rapid directional move and rapid back-and-forth trading must be distinguishable. The next question adds NIFTY 50 weights and estimated point contributions to the same view. The previous question about a ranking default remains a design choice.

**Scalability means a user can keep extending a question.** Support new combinations of available data, calculations, comparisons, time windows and presentations without a dedicated feature for each combination. Preserve prior definitions and filters unless the user changes them. Let the user inspect and undo the latest addition, save a variant or update the existing analysis. Reuse shared observations and compute recurring metrics in code. The model should not run on every tick.

**Acceptance example.** A NIFTY 50 table goes from multi-window returns to movement intensity and direction, then weight and estimated points, then sector breakdown. Use the same window and membership basis throughout. For an intraday estimate use index level at window start × stock weight fraction at window start × signed stock return. Price distance travelled is a separate metric. Display positive, negative and net estimated contributions, actual index change, residual and coverage. Compare a stock returning to its starting price after a sharp swing with a steady gainer. Preserve full-index weights when filtering. The [existing daily logic](../../backend/market/movers.py#L96) and [brief](../../backend/assistant/briefs.py#L178) use prior-close data and cannot substitute for missing intraday baselines. Design only.

### 5.62 Recording reusable research · design interview

**Question 6 · owner chose C.** Compose new calculations from verified operations. If an operation or data source is missing, explain the gap and prepare a reproducible skill or code task for a development agent to implement, test and submit for review. No execution of generated code on the trading server. The owner also wants analysis data recorded for future investigation.

**Proposal.** Keep shared time-stamped market inputs once, and link saved results to the exact screener revision, membership, weights, definitions, coverage and evidence available at the time. Distinguish market time from when the app learned a fact. Keep original results separate from recalculations with changed formulas or corrected data. Provide historical comparisons on demand. [Screener runs](../../backend/workflows/screener_repository.py#L165) already carry revision, timing and coverage. [Assistant workflow results](../../backend/assistant/workflows.py#L341) currently age out after 30 days for interval checks and 180 days otherwise. Decide the historical scope and retention separately before changing either.

**Test case.** A price spike and reversal between periodic snapshots must remain distinguishable from a quiet interval where evidence permits. Preserve sampled movement summaries while observations arrive. Do not infer exact event order from OHLC alone. Whether to record market context outside saved analyses and held positions remains open. No collection or retention changes made.

### 5.63 User-controlled recording across different analyses · 22 December 2026

**Decision C.** Support broad research history, including selected market and option data outside held positions, news and events. The owner chooses what to keep and how often by telling the agent in the screener. The detailed NIFTY example illustrates the depth required across use cases. It does not mandate a particular instrument universe, retention period, capture rate or permanently active collector.

**Proposed interaction.** Keep viewing, background checks, recording and notifications independent. Translate the user's instructions into a preview showing which data is already shared, which fields need new collection, sample frequency, retention, gaps and incremental cost. Ask before enabling new recurring work. Store common inputs once, version calculations and keep dated results. Use deterministic updates for repeats. Reserve AI inference for interpretation and requested synthesis. Retain evidence of failures and avoid AI or storage work on the execution path.

**Illustrative capacity measurement.** Synthetic data on a development host, PyArrow 24 Zstandard level 3, one day of in-memory Parquet output extrapolated to 250 sessions, decimal units. 66 equity/index time series at one minute for 375 minutes used 143 MB/year. 88 option contracts at one minute for 390 minutes used 484 MB/year. One 50-row, 12-metric result at five-minute intervals used 91 MB/year, versus 448 MB/year every minute. Ten five-minute result sets plus the shared one-minute market series total about 1.54 GB/year. At five-second market sampling the same ten result sets plus market series total about 8.41 GB/year. These figures exclude text, per-run metadata, live database/index overhead, backups and raw ticks. Actual storage depends on the mix. No annual quota or schedule selected.

A separate single-process synthetic loop handled 3,603,600 updates in 2.74 CPU seconds with 13.64 MiB peak RSS. It updated simple price movement summaries, minute indicators and ten small sorts every five minutes. It excludes transport, parsing, Greeks, database work, disk writes, model requests and competing trading traffic. The minute Parquet encoder processes peaked around 124–133 MiB including their Python runtime, libraries and in-memory output. Proposed archive work should run in bounded batches outside the trading process. No production overhead measured, no production collection enabled. Temporary synthetic scripts and output are outside the app repository.

### 5.64 One personalized AI workspace · design interview

**Question 8 · owner chose C.** One general assistant coordinates specialist capabilities. Personalize the home around what matters to this user. Keep it simple and intuitive even as the number of saved analyses and background checks grows.

**Proposed first screen.** Put the question box and the most relevant new finding together. A finding opens a conversation with its evidence and definitions already selected. Offer more results, recent work and settings on demand. On quiet days show the last successful check and coverage instead of filling space. Distinguish stale, failed or paused checks from verified quiet. Never suppress independent trading safety notices. Preserve direct access to saved screeners, memory controls and existing links. Decide interruption preferences separately.

**Question 9 · owner chose B.** Interrupt for explicit notifications and significant developments affecting holdings, active strategies or saved research. Keep unrelated discoveries in the AI workspace or daily review. Independent trading safety alerts retain their existing delivery.

**Proposed attention rule.** Group related research findings for one underlying event into a single update with links to affected items. Preserve independently requested triggers and every individual evidence record. A material change can reopen the update. Current [watch notices](../../backend/assistant/store.py#L210) are in-app. [Workflow decisions](../../backend/assistant/workflows.py#L258) track divergence alerts per job. Delivery outside the app remains a separate decision.

### 5.65 AI delivery and per-strategy agents · 22 December 2026

**Question 10 · owner chose C.** Offer in-app updates, configurable ntfy and personalized scheduled briefings. Preserve the interruption limits in §5.64. The owner also requested an AI agent per strategy. Each can maintain a distinct research mandate and follow-up context. One general assistant coordinates findings. Never give these agents trading authority.

**Planning outcome.** [§4.19](#419-in-app-ai-workspace-implementation-plan--22-december-2026) consolidates the interview into five phases. Opus 5.6 High reviewed the design in ten rounds. The first demonstration should answer the original last-hour question accurately and preserve the cohort through a follow-up. The strategy demonstration must explain a hold and refuse to silently compare different versions. No implementation, notifications, recording, deployment or changes to trading or schedule permissions in this planning step.


### 5.66 Local assistant workspace, rehearsal and load diagnostics · 22 December 2026

**Candidate only.** Base `5a235e8` plus the existing working tree. Pi Opus 5.6 High and Sonnet 5.6 worked in scoped source snapshots. Independent second reviews covered calculations, account scope and delivery. Codex integrated the patches. [User guide](../operations/2026-12-22-ai-workspace.md) and [local verification, commands and screenshots](../../_local/ai-workspace-2212/verification.md). No commit, release, trading change, real notification or production write.

| Area | Local result | Remaining limit |
| --- | --- | --- |
| AI1 | Thread-local NIFTY 50 movement and daily technicals with explicit time, coverage and follow-ups. A previous close of 105, hourly baseline 99 and endpoint 100 counts as up for the hour and down today. Unavailable baselines cannot silently become day returns. | Supported question types only. Real feed coverage and provider behavior still need observation. |
| AI2 | Strategy detail opens local owner, account, mode, job, version and decision evidence. Daily exceptions, missing inputs, Practice versus live comparison and fixed-leg changes since entry. Confirmed priorities are version-specific. | The strategy assistant uses structured questions and display priorities. Free-form recurring mandates, independent per-strategy conversations and full performance comparisons across arbitrary setups remain open. |
| AI3 | Chat to draft, preview, confirm, refresh, compare, promote, record, reload and revise a single identity. Completed minute and daily evidence, index point estimates, travel, EMA, RSI, bounded formulas and lookback. | Interval polling uses completed candles. No tick stream, arbitrary price basis or expression references across saved screeners. Dated weights and corporate actions constrain coverage. |
| AI4 | Journal links decision evidence and thesis to observed outcomes. Approved memory controls, correction and offline tests. Recording defaults off. One synthetic JSONB result measured 1,636 bytes. Expiry applies to result snapshots. | Daily storage and overhead of shared candles need a deployment pilot. No claim of complete historical replay. Remote Hindsight was simulated in tests. The separate project-memory MCP write failed in transport. |
| AI5 | Optional in-app updates, grouped local evidence, quiet hours, digests and explicit ntfy confirmation. Pending sends recheck channel, expiry and consent. No private strategy counts on external notifications. | Delivery flag off by default. No real sends. Links cover known active exposure only. Comprehensive strategy event discovery and live availability remain open. |

**Other work (§§5.56–57).** The strategy assistant shows sampled changes since entry and daily exceptions. Portfolio reports can export limited decision fields for separate SDK comparison. Missing evidence stays unknown. Existing reports may lack ranking, targets with units, fills, version or fees. The Journal and run drawer explain cost coverage. No invented itemization, historical fee schedule or accounting correction. Recent and legacy broker charges still need independent reconciliation.

**Checks.** 446 backend tests, 22 additional queued-exit checks, 144 frontend tests, 13 separate research tests and three local diagnostics including the populated downgrade refusal passed. TypeScript, ESLint, Ruff, empty rollback and reapply passed. Chromium completed the synthetic 390 and 1280 px journeys with real local APIs and PostgreSQL. The disposable container was stopped. A migration for six assistant tables awaits release approval. The deployed release is unchanged.

**Performance.** The ordered subscription diagnostic completed 29,930 of 29,930 no-op decisions in 600 seconds with 20 SDK processes at double speed. Maximum sampled backlog was one and p99 dispatch wait was 54.769 ms. Separately 24 simulated exit claims overlapped plan reads and all 150 decisions committed. Worst observed group p99 from tick to fake venue was 430.289 ms. The prior strict gate still failed at 7,560 commits. The 20.079 s gap remains unexplained. No evidence here replaces the original release test or full-session proof.

**Verdicts.** Supervised rehearsal has synthetic coverage only. No live session or trade is authorized. Practice needs a separately deployed candidate and fresh market-session evidence. Autonomous release remains blocked by the strict load gate, unexplained gap, unverified historical attribution, deployment and market-hour proofs. Keep research separate. The next operator check is a read-only market-hour comparison of verified membership, minute coverage and one complete hourly answer before enabling recording broadly.

### 5.67 Personal production deployment and verified summary refresh · 23 December 2026

**Deployed pre-open.** [Release record, tests, rollback and next checks](../operations/2026-12-23-personal-rollout.md). Local manifest `87a921025436` is running on the API and web. Runner code is unchanged. Verified the backup and applied only `20261222_assistant_workspace` with explicit approval. Browser, access, health and single-writer checks passed. External delivery remains disabled. Grants and schedules match their original snapshots. An existing autonomous live schedule remains enabled and can request real execution. Two older approval-based option schedules still evaluate explicit baskets. Their runs exited and the fixed contracts expired. The recurring Practice condor is separate.

**Separate approved maintenance.** Verified another backup, a fresh coherent flat broker NFO snapshot and 30 exact broker/journal matches. Rebuilt only four historical summaries through the attribution publisher in one transaction. Seven stale open rows resolved. No other projection, grant, schedule, fill or ledger changed. One existing CNC projection remains. Two historical option exits still lack explicit links in the separate ledger.

**Personal use.** Research and supervised Practice passed pre-open checks. The three main rosters and previous-close coverage were complete. TECHM has a discontinuity and 30-session contributions lack dated evidence. Check live feeds, minute endpoints and notifications during the session. The strict mixed-load gate, 20.079-second gap, recovery and §4.9 evidence remain unresolved. No release of unattended autonomy and no new real-money proof.

### 5.68 Neutral premium research · 23 December 2026

[Paired NIFTY experiment](2026-12-23-nifty-neutral-premium.md). Use a single snapshot to compare a protected ATM straddle and a protected delta-selected strangle in isolated simulations. Separate net direction, two-way movement and concentration. Evaluate common barriers, executable costs and adverse fills before trying adjustments. Two synthetic previews and relevant builder and protection tests passed, 78 checks total. The study remains a proposal. No recording, setup, deployment or order for this strategy. H1 remains the simpler supervised spread subject to separate approval.

### 5.69 Release source and schedule review · 23 December 2026

Application source committed as `fe6f71f`. All runtime files match the production manifest. The sole build-context difference is a local frontend README. Repeated the 78 focused options checks. The [neutral plan](2026-12-23-nifty-neutral-premium.md) now specifies a testable structure selector, an early-close comparison and a separate one-adjustment experiment. No execution or schedule change. A scheduled evaluation alone does not imply an entry. Check the pinned source, exact expiry, prior run state, environment and authority.

### 5.70 Session readiness and recurring Practice · 23 December 2026

The owner requested the existing 15-stock investing Practice book continue every trading day. Re-enabled its existing market-session schedule after checking pinned version, simulated account, holdings and prior requests. Retain the existing approval policy. This supersedes the previous one-day pause instruction for this book. Other schedules and all grants matched before and after. No new live action.

Pre-open control using the previous close found 212 of 493 eligible stocks above their 200-session average and the index above its own. Re-evaluate after refresh. A prior-close estimate is not an executed rebalance. Local one-day timers capture status, peak watchdog samples, movement arithmetic, the independent portfolio check and journal arithmetic. No market-hour results yet. The movement check needs a full hour of confirmed bars and capture remains opt-in. No broad recording authorization assumed.

Pi Sonnet 5.6 spotted a late-tick path affecting shared alert tokens. A synthetic reproduction changed a completed minute close from 100 to 50. Local fix and regression test passed, pending deployment. 191 focused checks, 53 additional watchdog and market checks and 25 disposable PostgreSQL checks passed. The timing gap, strict capacity gate, real notification path and market-session proofs remain open. No autonomy qualification credit.

### 5.71 On-demand NIFTY movement history · 23 December 2026

Approved scope is direct one-off reads, including interactive refresh, with no recording requirement. [Guide](../operations/2026-12-22-ai-workspace.md#asking-without-recording). Shared storage has priority. Use Kite only for missing minute coverage in the verified session, with short-lived process memory and exact timestamp checks. Scheduled jobs and their previews retain the local-only policy. Daily inputs and historical weights still depend on dated evidence.

**Local candidate** `e18786d33bcf` also includes the shared-token late-tick fix. Reused the Pi Sonnet review session. Read-only operator check for 14:30–15:30 IST on 22 December fetched all 51 instruments in 16.51 seconds. A separate calculation from the returned endpoints matched 40 advancing, 10 declining and zero unchanged. The repeat took 22 ms. These are sample timings. No stored candles, persistent screener, orders or grant changes resulted. Candidate import, compatibility and preflight checks passed. The market-hour test remains pending.

**Verification** ran the following scoped commands. The 125 unit checks and 17 integration checks passed. PostgreSQL was disposable on localhost port 15433.

```sh
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
.venv/bin/python -m pytest tests/assistant/test_runtime.py tests/assistant/test_intraday.py tests/assistant/test_analysis.py tests/assistant/test_pi_analysis.py tests/assistant/test_recipes.py tests/assistant/test_workflow_schedule.py tests/broker_api/test_assistant_candle_coverage.py tests/broker_api/test_candle_aggregator.py -q --tb=short --disable-warnings
ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest tests/integration/test_assistant_history_postgres.py tests/integration/test_assistant_workflows_postgres.py tests/integration/test_assistant_postgres.py tests/integration/test_assistant_capture_postgres.py -q -x --tb=short --disable-warnings
.venv/bin/ruff check backend/assistant/{minute_history,analysis,intraday,recipes,service,workflow_routes}.py tests/assistant/test_intraday.py --output-format concise
```

### 5.72 Market-open observations · 23 December 2026 IST

At 09:29:15 the watchdog reported NSE and NFO open, healthy protection, one writer and no pending work. NIFTY spot age was 0.29 s and chain age 0.51 s. The two nearest expiries had streamed forward prices. Three later expiries had REST snapshots without forwards. The 10:00 condor is a one-lot Practice setup. Two other enabled live schedules still refer to 22 December contracts. Today's verified cash session runs 09:15–15:30. The active NSE CM calendar ends on 31 December.

Read-only checks on the local candidate passed. `bash _local/history-2312/five.sh` returned 24 up, 25 down and one unchanged for 09:18–09:23. An independent count from the same 50 pairs of closes agreed. Fetching 51 series took 16.87 s and repeating the question took 20 ms. At 09:27 the one-hour question correctly reported insufficient elapsed time. Evidence in `_local/history-2312/{five,open-check}.log`. The 10:20 full-window check is pending. Production still uses the earlier image.

Fresh rosters had all previous closes for 50, 14 and 500 constituents respectively. The local daily series for NIFTY 50 and NIFTY BANK lack 21 and 22 December, both present on Kite. Default daily finalization includes the NIFTY 500 tracker only. The wider gap repair scans constituents. Include the other verified trackers in bounded repair before relying on stored index closes. No production repair was run.

The scheduled 09:30 live trend job uses Kite passthrough. The independent read returned 409 completed daily bars through 22 December, close 25,465.20 and EMA(50) 24,997.49. The job logged “no order needed: holding 6”, exited with code 0 on attempt 1 and reconciled automatically at 09:30:10.475. No live requests, write claims or fills since open. The broker confirmed sufficient holdings for the attributed quantity and no open NFO positions. This verifies the hold path only.

`bash _local/readiness-2312/run.sh now` and `python3 -B _local/readiness-2312/summary.py` confirmed no pending work and 127 healthy watchdog reads out of 127 through 09:30:20. No exit latency or live fill proof. No deployment, manual orders or changes to grants, schedules or recording.

### 5.73 Practice entry and production history release · 23 December 2026 IST

**10:00 Practice.** The NIFTY 29 December condor entered one simulated lot, 65 per leg. Long 25,100 PE and 25,700 CE, short 25,200 PE and 25,600 CE. The server retained its active ₹1,500 strategy MTM stop and expiry cutoff policy when the worker exited. The live 25,750/25,850 basket reported it had already traded. The 25,800/25,900 schedule remained pending at 10:12 because the 16 December 09:55 job requires recovery. Its option run has exited, its owner is released and its position count is zero. The 3,600-second scheduler retry period is separate from a broker order. Preserve the job evidence. No settlement or schedule edits.

**10:11 release.** Owner requested immediate deployment during the session. Used a dated operator window in a private copy of the pre-open release script. Kept existing idle and authority checks and verified the only live projection was six CNC NIFTYBEES units. No open broker NFO positions. The new API image is `code-e18786d33bcf` with image ID prefix `6055a5820fa6`. Rollback key `rollback-20261223-100951-code-e18786d`. Gateway and runner restarted on their existing images. Frontend and market runtime stayed up. No migration, grant, schedule, credential or recording change. Prior build tests are in §5.71. Deployment preceded the source commit.

Preflight and both post-switch passes each verified seven pages, five platform APIs, eight assistant reads and three access checks. Read-only journal replay covered 23 live and 14 paper trades. The paper observation gap from 10:10:21.778 to 10:10:45.926 was 24.148 seconds. The same owner, stop and legs were present after restart. There is no evidence of evaluation inside that gap. Exclude this run from uninterrupted qualification. An independent calculation matched the deployed image's five-minute result from 10:06 to 10:11 with 7 up, 42 down and one unchanged. Cold runtime 16.49 s, repeat 14 ms. This exercised the analysis code in a separate process without creating a chat or placing an order.

The opening sampler recorded 180 healthy reads and 74 failed reads between 09:19 and 09:41. Its failures started at 09:34:50. API logs showed 401 responses, and the independent 09:40 checkpoint succeeded. Keep the gap visible. A separate post-release sample cannot restore missing evidence. Operator commands below are historical. Do not repeat the release.

```sh
bash _local/history-2312/switch-1009/pre.sh
bash _local/history-2312/switch-1009/pre.sh apply
docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=10000' kite-app python -B - < _local/history-2312/five.py
bash _local/readiness-2312/run.sh now
python3 -B _local/readiness-2312/summary.py
```

**10:20 deployed analysis.** The one-day timer ran `bash _local/readiness-2312/hour.sh`. The storage-only control had insufficient minutes. The deployed evaluator fetched 51 series directly. For 09:20–10:20 IST it reported 17 up, 33 down, zero unchanged and a NIFTY 50 move of −0.12%. The independent calculation used the same raw Kite bars and the verified pre-open roster. The set of gainers, all 50 net returns and all 50 sums of absolute minute changes agreed. TECHM was down 0.03% net with 6.84% cumulative absolute movement. Point contributions are estimates. First response 16.49 s, cached repeat 12 ms. The check ran through the question parser and deployed evaluator, without a browser or model request. A separate post-release sample from 10:12:02 to 10:21:12 recorded 111 healthy watchdog reads out of 111. At 10:20 the same Practice condor was active and a fresh Kite read showed zero open NFO positions. Private evidence under `_local/history-2312/hour.log` and `_local/readiness-2312/post_release_watchdog.jsonl`.

### 5.74 Daily index repair · 23 December 2026

The normal close pass finalizes the configured universe. Its default NIFTY 500 scope omitted the two smaller index trackers. The bounded, insert-only warm-up now includes **each eligible tracker** alongside its constituents. A missing or ambiguous NSE identity is reported as pending and never guessed. No extra scheduler or increased fetch budget. The production API at 10:11 predates this change.

The read-only coverage query for 253 completed sessions returned 503 unique instruments. Only the 21 and 22 December closes were missing from each of NIFTY 50 and NIFTY BANK. NIFTY 500 was complete. A separate dry run verified all four Kite OHLC rows against the exchange calendar. This establishes the repair scope, not completion of the insert.

Verification used the disposable PostgreSQL instance on port 15433. Fourteen unit checks, two integration checks and lint passed.

```sh
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
.venv/bin/python -m pytest tests/broker_api/test_daily_candle_finalization.py tests/assistant/test_candles.py -q -x --tb=short --disable-warnings
ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest tests/integration/test_assistant_candles_postgres.py -q -x --tb=short --disable-warnings
.venv/bin/ruff check backend/broker_api/market/index_history.py tests/integration/test_assistant_candles_postgres.py --output-format concise
```

### 5.75 Memory and Pi-Bolt investigation · 23 December 2026

[Report, benchmark design and follow-up measurements](../research/2026-12-23-memory-and-pi-bolt.md). Two passes in the same Pi Opus 5.6 High session. The options session now evicts obsolete catalog windows on a cache miss, retaining six of 200 synthetic windows with unchanged fetch count. The Pi adapter uses the narrower models export. Median incremental RSS for isolated Node registry setup fell from 13.66 to 7.30 MiB across seven runs per variant. Neither measurement predicts production RSS. Retain the current SDK and Go boundaries. No change to live feeds, broker authority or protection rules. Pending release.

49 options tests and four frontend tests passed. ESLint passed. Local synthetic benchmarks used `_local/finish-2312/cache_bench.py` and `_local/finish-2312/pi-bench.sh`.

```sh
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
.venv/bin/python -m pytest tests/options/test_options_sessions.py tests/options/test_options_session_tiering.py -q -x --tb=short --disable-warnings
cd frontend-next
npx --no-install vitest run lib/server/assistant/pi.test.ts app/internal/assistant/infer/route.test.ts
npx --no-install eslint lib/server/assistant/pi.ts lib/server/assistant/pi.test.ts
```

### 5.76 December 16 settlement diagnosis · 23 December 2026

One sale of 65 units had an audited journal transfer from the 09:54 setup to the 09:55 setup. Attribution honored the transfer. The settlement query still netted the original links, reporting an extra long lot on the destination and a short lot on the source. That disagreement blocked proof even after the projection refresh. The first PostgreSQL regression run reproduced it. A valid transfer now follows the exact physical fill, with matching account, order, trade, original worker, live destination and owner. A mismatched order blocks proof on both sides. The original fills, links, journal and order ownership remain intact.

A read-only process ran the new query against the same three live books. The 09:54, 09:55 and 09:59 folds had four, two and two facts respectively. All three had zero projected exposure, anomalies, unresolved identities and in-flight items. This check did not record a proof or unblock an attempt. The 09:52 setup is a separate case with a recovery action pending. Preserve that hold.

Before operational cleanup, back up the database, recheck broker and application state, disable only the two enabled expired 22 December spread schedules, verify the change and use the normal owner reconciliation route on the specific 09:55 job with the corrected code. Preserve the attempt and lease checks. Do not bypass an outstanding action or write a proof by hand. The two previously disabled schedules remain disabled. No live qualification credit.

**Checks.** 1,409 strategy tests passed, plus 76 subtests. The two skipped isolation tests passed separately, including the cross-UID check in an isolated container. The first collection used SQLite and failed to import `aiosqlite`. Using the disposable PostgreSQL URL resolved collection. Both API files passed 77 tests. The PostgreSQL suites passed 20 and five tests. Commands below use the isolated test server on 127.0.0.1 port 15433.

```sh
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
.venv/bin/python -m pytest tests/strategies/ -q --tb=short --disable-warnings
HOSTED_ISOLATION_TEST=1 .venv/bin/python -m pytest tests/strategies/test_supervisor_process.py::test_isolated_child_only_sees_own_files_and_worker_gateway -q --tb=short --disable-warnings
bash _local/finish-2312/identity.sh
DATABASE_URL=sqlite:///:memory: .venv/bin/python -m pytest tests/api/test_reconciliation_api.py tests/api/test_strategy_owner_and_binding.py -q --tb=short --disable-warnings
SETTLEMENT_PG_URL=$DATABASE_URL .venv/bin/python -m pytest tests/integration/test_settlement_barrier_postgres.py -q -x --tb=short --disable-warnings
RECONCILIATION_PG_ADMIN=postgresql://postgres:testonly@127.0.0.1:15433/postgres .venv/bin/python -m pytest tests/integration/test_reconciliation_barrier_toctou_postgres.py -q -x --tb=short --disable-warnings
```

### 5.77 Production repair and efficiency measurements · 23 December 2026 IST

Deployed API and frontend build `6829a8f9e083` from `4af90aa` during the approved Practice window. Verified the database backup by listing and decoding the archive. Inserted four verified daily bars for NIFTY 50 and NIFTY BANK on 21 and 22 December. All three index trackers now cover 253 completed sessions. Of 503 distinct instruments, ten have shorter leading histories. All have uninterrupted coverage from their first bar in the window through 22 December. Listing dates remain unverified.

Disabled the expired 09:55 and 09:59 spread schedules only. The owner reconciliation API recorded `TRADING_SETTLED_FLAT` for the 16 December 09:55 job at 11:05:37. The two older disabled 09:52 and 09:54 jobs remain held for separate review. No changes to trades, grants, or the investing Practice schedule.

The Practice condor resumed with its original owner after a 20.83 s observation gap. This session does not count as uninterrupted qualification. The 11:12 readiness check reported healthy protection and zero errors. A fresh broker read showed no open NFO positions. The market runtime stayed up.

**Verification.** Five passes of 23 release checks across preflight and rollout, eight browser route and viewport combinations, and journal replay of 23 live and 14 Practice records passed. The [efficiency report](../research/2026-12-23-efficiency-measurements.md) covers 20 timed trials per environment plus warm-ups, six Redis comparisons per environment and 14 isolated Next starts. The candle batching and Go variants remain experimental. The earlier code checks are in §§5.74–76.

Local verification commands follow. Deployment and repair actions were one-time operations and are excluded from this list.

```sh
D=_local/finish-2312
bash "$D/pre.sh"
bash "$D/web.sh"
docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=10000' kite-app python -B - < "$D/probe.py"
bash _local/readiness-2312/run.sh now
python3 -B _local/readiness-2312/summary.py
bash "$D/bench/run.sh"
API_IMAGE="$(cat "$D/finance-app.id")" bash "$D/sandbox/bench.sh"
OLD_IMAGE=sha256:6282cc5f73778ed92f87183921201375dbba8c7cd8d4a60860d9e1cb44640c9f NEW_IMAGE="$(cat "$D/frontend-next.id")" bash "$D/sandbox/web.sh"
```

### 5.78 Memory budget · 23 December 2026 IST

Krishna wants the app below 1 GB. Count all nine services, including PostgreSQL, unless scoped differently. [Follow-up measurements](../research/2026-12-23-efficiency-measurements.md#follow-up--target-below-1-gb-for-all-nine-containers) show 1,559 MiB median, including 657 MiB of active PostgreSQL file pages. The target remains open. Source defers loading the SDK indicator stack until the NIFTY checklist needs it. Three isolated pairs saved 28 MiB median RSS after options warm-up. No restart, deployment, cache flush, database write or resource cap.

32 tests, lint on both files and 1,000 synthetic checklist comparisons passed. Test commands from the repo root follow.

```sh
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
.venv/bin/python -m pytest tests/assistant/test_nifty_report.py tests/assistant/test_specialists.py tests/assistant/test_technicals.py -q -x --tb=short --disable-warnings
.venv/bin/ruff check backend/assistant/nifty_report.py tests/assistant/test_nifty_report.py --output-format concise
python3 _local/ram2312/sample.py 18
bash _local/ram2312/verify.sh parity old new old new old new
```

### 5.79 Whole-stack memory experiment · 23 December 2026 IST

[Results, workload and limitations](../research/2026-12-23-efficiency-measurements.md#opus-review-and-implementation--1140-ist). Reused the Pi Opus 5.6 High review. Source now streams catalog staging values, shares repeated Go instrument strings, reuses journal fill dictionaries and seeks position marks by indexed key. No data retention, permissions or schema changes. No release or production settings changed.

**Target still open.** Production used 1,415 MiB at 11:40 IST including 515 MiB of active file pages in PostgreSQL. At 176 MiB the disposable DB slowed indexed random lookups by 4.7× and scans by 3.1×. A 320 MiB budget approached baseline only for that synthetic workload. Preserve database headroom. Validate the source changes over a comparable full session after release approval.

**Checks.** 26 catalog unit tests, 11 publication tests, two assistant journal tests, 160 journal tests and six Go tests passed. The nine skipped journal v2 tests passed separately with TEST_DATABASE_URL. The added account, mode and cutoff test passed again after fixture setup cleanup. The first sandboxed unit invocation stalled during the asyncio handoff and was interrupted before rerunning outside that restriction. Ruff passed on changed production modules. The two touched catalog and journal test files retain 17 pre-existing F401/F811 findings, including the disposable fixture imports. The prior NIFTY checks are in §5.78.

```sh
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
export CATALOG_TEST_DATABASE_URL=$DATABASE_URL ATTRIBUTION_PG_URL=$DATABASE_URL ASSISTANT_TEST_PG=1
timeout 60 .venv/bin/python -m pytest tests/broker_api/test_instrument_catalog{,_publish,_refresh}.py tests/broker_api/test_daily_instruments_job.py -q -x --tb=short --disable-warnings -o faulthandler_timeout=15
.venv/bin/python -m pytest tests/integration/test_catalog_publication_postgres.py -q -x --tb=short --disable-warnings
.venv/bin/python -m pytest tests/integration/test_assistant_journal_postgres.py -q -x --tb=short --disable-warnings
.venv/bin/python -m pytest tests/journaling/ -q -x --tb=short --disable-warnings
TEST_DATABASE_URL=$DATABASE_URL .venv/bin/python -m pytest tests/journaling/test_v2_db_integration.py -q -x --tb=short --disable-warnings
.venv/bin/python -m pytest tests/journaling/test_strategy_journal_postgres.py::test_latest_mark_per_product_at_cutoff_is_account_and_mode_scoped -q -x --tb=short --disable-warnings
.venv/bin/ruff check backend/journaling/repositories/strategy_trades.py backend/broker_api/instruments/catalog.py backend/assistant/nifty_report.py tests/assistant/test_nifty_report.py
.venv/bin/ruff check tests/journaling/test_strategy_journal_postgres.py tests/broker_api/test_instrument_catalog_publish.py --output-format concise
(cd market-runtime && go test -v ./internal/instruments/...)
```

### 5.80 Python peak memory · 23 December 2026 IST

Reused the same Pi Opus 5.6 High session. [Measurements and journal trade-offs](../research/2026-12-23-efficiency-measurements.md#python-backend-follow-up--23-december-1154-ist). Source pages instrument backfill by token under one transaction and seeks only the latest priced protection marks for strategy and Ideas P&L summaries. Full journal details retain their observation paths. Exact replay at different cutoffs, including prior close, remains available. No retention changes, no new memory limit, no production restart. 320 MiB remains an experimental database budget. The 1 GB target is open.

252 distinct tests passed (12 catalog integration, 9 daily instruments and assistant review, 2 assistant journal database, 170 journal, 59 platform/API). After enabling the Ideas summary path, three journal tests passed again including the expanded parity check. A rollback failure in the discarded server-cursor implementation was corrected by keyset pagination. Ruff still reports the existing E402 in broker_api.py, F401 in strategy_ideas.py and fixture import warnings in test_strategy_journal_postgres.py. The isolated database was stopped.

```sh
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
export CATALOG_TEST_DATABASE_URL=$DATABASE_URL ATTRIBUTION_PG_URL=$DATABASE_URL ASSISTANT_TEST_PG=1 TEST_DATABASE_URL=$DATABASE_URL
.venv/bin/python -m pytest tests/integration/test_catalog_publication_postgres.py -q -x --tb=short --disable-warnings
.venv/bin/python -m pytest tests/broker_api/test_daily_instruments_job.py tests/assistant/test_journal_review.py -q -x --tb=short --disable-warnings
.venv/bin/python -m pytest tests/integration/test_assistant_journal_postgres.py -q -x --tb=short --disable-warnings
.venv/bin/python -m pytest tests/journaling/ -q -x --tb=short --disable-warnings
.venv/bin/python -m pytest tests/journaling/test_strategy_journal_postgres.py -k 'summary_pnl or idea_rollup or trigger_evidence' -q -x --tb=short --disable-warnings
.venv/bin/python -m pytest tests/platform/test_strategy_ideas.py tests/platform/test_owner_views.py tests/api/test_strategies_api.py -q -x --tb=short --disable-warnings
.venv/bin/ruff check backend/journaling/strategy_journal.py backend/journaling/strategy_pnl.py backend/broker_api/broker_api.py backend/api/services/strategy_ideas.py tests/integration/test_catalog_publication_postgres.py tests/journaling/test_strategy_journal_postgres.py --output-format concise
git diff --check -- backend tests
```

Local synthetic harnesses in `_local/ram2312` used `bash _local/ram2312/runfill.sh old` and `bash _local/ram2312/final-perf.sh` on the disposable server.

### 5.81 Practice minute marks and backend memory release · 23 December 2026 IST

Owner approved commit, backup, one Practice migration and API/market runtime rollout. Build `95141b3462ee` combines §§5.78–80 and `20261223_paper_minute_marks`. The current position continues to receive price updates. History retains the last observed mark per active minute on the next update across the boundary, plus immediate position changes. Trade fills, live reconciliation and option protection observations keep their existing cadence. No historical cleanup. See [measurements and limitations](../research/2026-12-23-efficiency-measurements.md#practice-minute-recording--release-95141b3462ee).

Database backup `minute-20261223-120737-95141b3462ee` passed archive and checksum checks. Read-only candidate replay returned 23 live and 14 Practice trades. The preflight verified writer ownership, schedules, grants, active Practice protection, market ticks, web/API access and AI settings. PostgreSQL stays uncapped. Local timer `kite-ram-2412.timer` is set for 08:10 IST on 24 December to sample nine containers each minute through 16:05. The 1 GB goal remains unproven.

Checks on disposable PostgreSQL passed upgrade, downgrade and re-upgrade. A one-hour synthetic replay at one tick per second saved 60 marks plus open and close. 206 combined backend checks, 13 MIS, 50 protection and six Go tests passed. The additional Practice execution suite stopped after 18 passes at `test_gold_mcx_selector_entry_then_the_roll_flow_moves_to_the_next_month`. The isolated case failed identically on the candidate and unmodified 4af90aa at `backend/strategies/execution.py:2757` with `ROLL_PLAN_QUANTITY_MISMATCH`. MCX roll remains unqualified.

```sh
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
export CATALOG_TEST_DATABASE_URL=$DATABASE_URL ATTRIBUTION_PG_URL=$DATABASE_URL ASSISTANT_TEST_PG=1 TEST_DATABASE_URL=$DATABASE_URL
.venv/bin/alembic -c backend/alembic.ini heads
.venv/bin/alembic -c backend/alembic.ini upgrade head
.venv/bin/alembic -c backend/alembic.ini downgrade 20261222_assistant_workspace
.venv/bin/alembic -c backend/alembic.ini upgrade head
.venv/bin/python -m pytest tests/journaling/ tests/paper_runtime/ tests/integration/test_assistant_journal_postgres.py tests/integration/test_catalog_publication_postgres.py tests/assistant/test_nifty_report.py tests/broker_api/test_instrument_catalog_publish.py -q -x --tb=short --disable-warnings
PAPER_EXEC_PG_URL=$DATABASE_URL .venv/bin/python -m pytest tests/integration/test_paper_execution_postgres.py -q -x --tb=short --disable-warnings
MIS_PG_URL=$DATABASE_URL .venv/bin/python -m pytest tests/integration/test_mis_paper_postgres.py -q -x --tb=short --disable-warnings
.venv/bin/python -m pytest tests/options/test_options_protection_evaluator.py tests/options/test_options_protection_routes.py -q -x --tb=short --disable-warnings
PAPER_EXEC_PG_URL=$DATABASE_URL .venv/bin/python -m pytest tests/integration/test_paper_execution_postgres.py::test_gold_mcx_selector_entry_then_the_roll_flow_moves_to_the_next_month -q -x --tb=short --disable-warnings --show-capture=no
(cd market-runtime && go test -v ./internal/instruments/...)
.venv/bin/python _local/minute-2312/burst.py
```

### 5.82 Strategy P&L and price freshness · 23 December 2026 IST

The Practice portfolio overview used prior closing prices for a second result. At the same observation, the journal's opening loss plus the gain today reconciled exactly to current gross P&L. The list, strategy and setup now use the journal for the headline. Practice and real money are separate, and the comparison identifies closed results after charges. Dated closes remain available for individual holdings.

Read-only probes of the five production screens saw NIFTY 50 median gaps of 250–252 ms at the server-side browser. The reported intermittent slowdown on the user device remains unconfirmed. The local browser hub now batches every 100 ms, falls back per symbol, releases obsolete subscriptions first and reconnects after heartbeat loss. The badge tracks the pinned indices. In a synthetic 75-tick check per setting, median queue wait fell from 125.0 to 54.4 ms. This measures one stage only.

230 Python and 93 frontend tests passed. ESLint, TypeScript and six synthetic desktop and phone layouts passed. No migration or change to trading controls. Owner approved commit and deployment after safety checks. Verify quote freshness and journal totals after deployment.

```sh
source _local/minute-2312/testvars.sh
.venv/bin/python -m pytest tests/api/test_alerts_market_ws.py tests/platform/test_strategy_ideas.py tests/api/test_strategies_api.py tests/journaling/ -q -x --tb=short --disable-warnings --show-capture=no
(cd frontend-next && npx vitest run features/alerts/lib/market-stream.test.ts features/live/hooks.test.tsx features/live/merge.test.ts features/ideas/ features/market/components/index-strip.test.tsx features/alerts/components/alerts-list-page.test.tsx features/strategies/components/hosted-strategy-detail-page.test.tsx features/options/components/options-chain-page.test.tsx)
(cd frontend-next && npx eslint features/live/live-badge.tsx features/alerts/lib/market-stream{,.test}.ts features/ideas/components/{idea-page,ideas-list-page}{,.test}.tsx features/live/hooks.ts features/live/hooks.test.tsx features/market/hooks/use-market-queries.ts features/strategies/components/{hosted-strategy-detail-page.test,strategy-detail-header,strategy-overview-tab}.tsx lib/strategy-ideas/types.ts)
(cd frontend-next && npx tsc --noEmit)
git diff --check
```

### 5.83 Setup P&L freshness · 23 December 2026 IST

Release f091d74 passed 711/711 top bar price comparisons in a production browser. Three concurrent reads found the Practice setup using a 17.8–35.8 second older mark than the strategy. The owner approved a frontend-only correction. Linked setups subscribe to the same parent detail query as the strategy page. Direct links discover the parent first. The header takes today, total and time from the newer matching setup or overview and respects unavailable overview figures during reconciliation. Controls remain on the overview.

68 targeted tests passed including direct links, linked navigation, price refresh with unchanged strategy metadata, older marks and mismatched modes. ESLint and TypeScript passed. Production evidence belongs in the local release receipt.

### 5.84 Order notifications, market delivery and API memory · 23 December 2026 IST

Local work against 1b70636. The Go feed retains one concurrent matching order postback and starts its 30-second suppression period only when Redis reports a listener. No broker write retries. A synthetic duplicate, late OPEN and REST check retained terminal state with one applied fill. If every copy fails, reconciliation remains necessary.

Rejected the experimental 16-tick publisher after a maximum reconnect burst dropped 4,480 replay entries. Retained per-tick publication. The API gives scheduled tasks regular turns during Redis bursts and drains buffered ordered ticks without per-item timers. In the final Python 3.14 loopback comparison, each version delivered all 57,000 ticks and 1,000 distinct order notifications, with zero replay drops. Median burst p99 for priority prices fell from 621 to 423 ms with replay off and 414 to 275 ms with replay on. Order notification p99 fell from 82 to 17 ms and 76 to 22 ms respectively. These are callback timings under synthetic saturation. An isolated Go notification p99 increased from 158 to 165 µs. API import PSS fell from 244.9 to 237.1 MiB by deferring the pinned ticker import in the API image.

See `_local/fast2312/receipt.md` for the tests, timing boundaries and residual uncertainty. The exit scheduler, watchdog, trading authority and writer are unchanged. No production rollout or live test.

All 276 simulated exits per version produced exactly one tested buyback. The expanded 102-sample scenarios measured single-exit p50 130.8 → 138.2 ms, p95 161.2 → 172.9 ms and p99 284.9 → 283.1 ms from scheduler input to fake venue. Three concurrent exits measured p99 703.0 → 636.2 ms. These mixed timings establish no writer speedup. Both disposable services were stopped.

### 5.85 Monthly portfolio correction and strategy review · 23 December 2026 IST

Compared the daily portfolio check with quant-ml-india at 5f1ed7f. Its monthly momentum weights drift between selections. The hosted implementation resized when the mark crossed initial cash. Replaying the same 23 December marks reproduced a sale and purchase in the original version and no proposal in the corrected one. Daily risk and pullback checks, the 10% momentum limit, the stricter breadth rule and the whole-share cash budget for buys remain. This is an event comparison, not return parity.

The earlier unfilled Practice request was rejected and its timed-out job reconciled. Version 2 of the existing NIFTY 500 Momentum & Mean Reversion setup is pinned for 15:01 IST with a verified paper-only grant. The 15 holdings and 94 shares remained intact. Only the exact reviewed Practice sources can transfer the last settled checkpoint. The next scheduled occurrence must confirm the handoff and a later genuine change must confirm automatic execution. No live permissions changed.

The six read-only improvements cover recent decisions, targets versus actual holdings, approval and recovery status, single-run option exposure, local Journal analysis and setup comparisons. They add no service or database migration. See the local release receipt in `_local/fast2312/invest/receipt.md` for verification and limitations.

### 5.86 Strategies and Market usability · 23 December 2026 IST

[Walkthrough, findings and remaining work](2026-12-23-frontend-ux-audit.md). Local frontend changes separate strategy results by mode, show the age of open marks and keep broker daily P&L distinct. The four setup tabs are Overview, Timeline, Performance and Manage. Safety lists failed checks. Journal separates closed results and open marks. Screeners identify the selected run and Portfolio labels position P&L.

204 tests across 19 files, scoped lint, TypeScript and the production build passed. Local browser checks covered 360px and 1366px, with extra dashboard checks at 1600px. The local file list and commands are in `_local/ux2312/receipt.md`. The build still warns about the middleware convention. No release, live orders, grants or schedules changed. This does not advance live qualification.

The schedule preview crosses an uncovered year boundary. NSE/CM returned nine calendar dates for 23–31 December and HTTP 503 with CALENDAR_RANGE_UNCOVERED for 1–6 January 2027. Verify official 2027 coverage before relying on January schedules. Do not infer market sessions from weekdays.

### 5.87 Year-end coverage, Zerodha sources and frontend follow-up · 23 December 2026 IST

[Second pass](2026-12-23-frontend-ux-audit.md). Local changes cover option chain recovery, IST Journal navigation, single-setup links, screener matches, Ask scope and four on-demand Zerodha views. The 2027 NSE cash fallback checks holiday RSS against CMTR/78111. Disposable PostgreSQL covered all 730 dates in 2026–27, the year-end preview, repeated refresh, malformed input and preservation of a special session. Settlement-only dates remain regular trading days.

127 backend and 209 frontend tests passed, plus types, scoped lint with five existing warnings, a production build, four public feed reads and two browser widths. No release or production writes. After a separately approved deployment, check the scheduled refresh and 1–6 January coverage before relying on the preview. Future Muhurat times still need exchange confirmation.

### 5.88 Public evidence in Today and strategy review · 24 December 2026 IST

[Walkthrough](../operations/2026-12-22-ai-workspace.md). Local implementation. Today and Strategy share one optional public card. The setup view matches names in broker notice titles to recorded step symbols locally. Public context stays separate from decision evidence. NIFTY reports supplement the timed calendar with dated events and recent notices. Low-impact-only calendars count as an empty selection. Missing and stale sources are explicitly labelled.

Four existing Pi Opus 5.6 High sessions resumed for implementation and independent review. Initial checks passed 63 Python and 91 frontend tests, lint, TypeScript, an isolated production build, and simulated navigation at 360 and 1366 pixels across modes. Overnight freshness and cache checks continue. No release, operational schedule changes or trading actions.

### 5.89 Local research, Market and Journal follow-through · 24 December 2026 IST

Implementation resumed around 05:04 IST with the four existing Pi Opus 5.6 High sessions. The earlier overnight check sampled feeds only. [User walkthrough](../operations/2026-12-22-ai-workspace.md) and [platform reference](../kite-algo-platform-reference.md) cover the local changes.

- Ask distinguishes elapsed minutes, daily prices and the previous close. A follow-up filters its saved table at the original cutoff. A fresh period runs the base screen and identifies the reset. Screeners compare compatible samples by data time and preserve edits across tabs or incoming drafts.
- NIFTY reporting distinguishes partial coverage, current constituents and historical contributors. A missing index close keeps the close report pending before 22:00 IST. Market switches no longer mix a new live quote with another index or period. Public notice and session questions are read-only. The verified schedule preview now requests just the four displayed dates.
- Journal can compare consecutive completed calendar periods with the same mode and strategy. An empty period has no result to compare. The screen highlights unequal weekday counts.

Focused verification passed 439 Python, 324 frontend and 8 PostgreSQL tests, scoped lint, type checking and an isolated Next production build. Browser checks with synthetic prices and a temporary database verified three turns, review before saving, manual confirmation, promotion, reload and separate Practice Journal periods at 360 and 1366 px. Calendar and outage checks used public data or isolated fixtures. The 05:45 public probe still had no parsed 2027 NSE cash dates, while the separate holiday RSS passed the ten-date check. No production coverage was inferred.

Local only. The earlier changes and this pass still require release review and approval. Live execution, permissions, production data and schedules were untouched. No trading qualification follows from research or UI tests.

### 5.90 Combined screens and evidence review · 24 December 2026 IST

The release candidate includes §§5.86–5.89. Supported chat conditions persist into previews, saved screeners and scheduled checks. Up to four filters are applied together to each fresh result. Movement tables can include explicitly requested daily EMA and RSI columns, joined on stock and labelled with their own close. Volatility compares squared one-minute log returns in adjacent windows. A ranking stays a snapshot.

The [walkthrough](../operations/2026-12-22-ai-workspace.md) explains how to inspect refusals and holds with the subsequent NIFTY 50 move. This is a benchmark only. Options review shows changes to signed holdings and estimated time and volatility effects from recorded quotes. Coverage excludes missing evidence. These estimates do not change execution or accounting.

Four existing Opus 5.6 High sessions contributed isolated implementation and review passes. Focused checks passed 615 Python, 594 frontend, 41 option and Journal checks, 3 strategy-context integrations, 5 history/workflow/thread integrations and 2 setup identity integrations. A simulated browser at 360 and 1366 px verified the original cutoff, filtered draft, confirmation, promotion and reload. A scheduled database test changed the prices and proved that a different stock matched on the next run. No live qualification follows. Production before release returned 503 for the NSE cash preview for 1–6 January. See the release verification entry for deployed status.

### 5.91 Release and pre-open verification · 24 December 2026 IST

Released §§5.86–5.90 from `741762f` to production. The web image is `d1391b8c8cdc`. An interactive check against the previous close revealed that the history reader retained only the starting point for the preceding window. This left travel and volatility unavailable when local minutes were missing. The new regression failed as expected before `f3d0feb`, then passed with the full earlier path, including reuse of cached minutes. API image `c3c142b1623e` supersedes the first API image. The runner and gateway restarted with their existing images. The market runtime stayed up. No push, migrations, orders, permission changes or strategy schedule edits.

The scheduled refresh populated 365 verified NSE cash dates for 2027. The 1–6 January preview went from HTTP 503 to 200. Special hours for Muhurat still require a verified update. Zerodha India, bulletins, circulars and disclosures returned 30, 30, 30 and 24 entries respectively at pre-open. Public feeds do not authorize trading. The API read back the three Practice setups with the correct scope. The release gates verified a single writer, an unchanged grant snapshot, no pending orders, no open broker net positions, and a healthy protection sweep. Net positions do not describe delivery holdings.

On the deployed API, the interactive evaluator used read-only history from 23 December. Between 14:30 and 15:30 IST it found nine NIFTY 50 gainers and 41 decliners. Four gainers also passed the daily EMA 8/16/50 bullish stack and RSI above 55. The final 15 minutes had 35 names with higher realised volatility than the preceding 15 and 39 with positive returns. These checks used the parser and evaluator directly. They did not save a conversation. The IT screen returned four stocks and withheld estimated 30-session contributions because only three sessions had complete dated inputs. Scheduled minute checks still require stored bars.

Final checks passed 1,261 focused automated tests, 74 direct checks, 77 conversation steps, TypeScript, builds and production read-only browser checks at 390 and 1366 pixels. ESLint reported five existing warnings. Five samples after the final switch measured 866 MiB median and 903 MiB peak across nine services before market open.

Pending session evidence includes changing ticks and held feeds, actual Practice decisions for the 10:20 straddle and strangle, the 15:01 portfolio evaluation, any necessary 15:10 exits, and session memory. Read-only local captures run at 09:35, 10:25, 15:06 and 15:15 IST with collation at 16:07. A skip or hold cannot prove a fill. The existing 09:30 live schedule remains unchanged. This release does not establish live qualification.

### 5.92 Per-strategy conversations · 24 December 2026 IST

AI2 now has a typed conversation on each setup. It keeps the last 40 questions and answers per owner, setup, mode, version, job, run, decision and exception day. A question can combine up to three evidence types. The model sees masked words, and the app reads the records locally. Technical returns use completed sessions. A delayed-entry comparison uses observed NIFTY levels and cannot establish a hypothetical fill or option P&L. See [Study one strategy](../operations/2026-12-22-ai-workspace.md#study-one-strategy).

An approved research note follows its version and mode. Only approved topic labels are eligible for Hindsight. Monitoring a failure, refusal, daily exception or unusual run requires confirmation and targets the scheduled version even when a different version is open for review. This matters for the portfolio whose last recorded run used v1 while v2 was scheduled. In-app checks run about every five minutes. Arbitrary recurring instructions, return-based anomaly alerts and general comparisons between setups remain open.

The first release (`bb725eb`) passed the availability check but a real browser question used the fallback. OpenCode Go returned `MissingSessionID`. That fallback also interpreted “losing momentum” as a question about losses. Both regression tests failed before `ff93177` introduced a fresh random provider routing ID per question and corrected the local interpretation. API and web release `a6265d3bb0ff` supersedes `8989957c4f67`. No push, migration, orders, permission changes or schedule changes. Both deployments restarted the API, worker gateway, runner and web before the session. The market runtime stayed up.

509 focused tests passed, plus TypeScript, lint and builds. A disposable PostgreSQL database covered saving and reloading chat, retries and confirmations. Against production, the browser loaded signed-in history and routed test questions through the deployed answer function with a read-only connection. Six answers used Pi and DeepSeek in 2.8–6.2 seconds, including a check of the requested 30-day window and closed daily prices for momentum. The two local confirmation previews were left unconfirmed. No test messages, notes or monitoring rules were saved to the production account. Both 390 and 1366 pixel views passed. The watchdog, runner, feeds, writer, schedules and grants passed post-deploy checks. Session evidence from §5.91 is still separate.

### 5.93 Market session and accelerated Practice exits · 24 December 2026, 13:09 IST

The live trend run held without an order. Both Practice intraday structures automatically entered after buying their hedges. Five isolated PostgreSQL replays passed, including simultaneous timed and loss exits, both spot limits and a time trigger with unavailable protection prices. Retries added no orders. The weekly condor retained its share of the shared strike. Nine focused exit tests and two quote tests passed. The 15:01 investment handoff and real-clock Practice exits still require observation.

Hold further funded options proofs. A price arriving during a basket read can prevent the loss check for that evaluation. A synthetic stop reproduced this. No missed market stop has been established. Recheck all legs against a common read-completion time and preserve stale and future price rejection. Practice also understates option costs, and result pages can disagree across different snapshots. The session memory target is unmet through noon. Local evidence and test boundaries are in `_local/open-2412/session-review.md` and `timing.md`. No production changes.

### 5.94 Local protection, Practice fees and P&L changes · 24 December 2026 IST

The stream evaluator checks all legs at read completion, including after Redis waits. The reproduced local and Redis loss triggers now fire, while future and expired marks stay unavailable. The NFO/BFO Practice calculator itemizes fees against simulated fill prices, charges brokerage once per order, and preserves the per-fill amount on journal replay. Today's eight simulated entries would cost ₹231.10 under this estimate after fill-level rounding. Recorded history stays unchanged.

The overview now reads journal summaries by owner and mode. Two isolated benchmarks of 27 setups returned the same P&L and entry costs with 145 SQL statements instead of 550. Visible strategy pages align refresh times and share a selection rule for single-setup marks. With a local frontend and the deployed API, the three screens agreed in 9 of 14 samples versus 3 of 14 earlier. Asynchronous replies can still differ.

Local checks and exact commands are in `_local/open-2412/fixes.md`. Deployment and end-to-end market verification remain open. The earlier pre-release observations and today's scheduled runs must stay separate from validation of the candidate. Hold funded option qualification until verified.

### 5.95 Market-hour deployment and verification · 24 December 2026, 14:23 IST

API and web release `6db96b271d74` matches the application changes in `3377b7d`. The API switched at 14:18 and the frontend at 14:20. The market runtime stayed up. The oldest sampled Practice protection mark reached 20.57 seconds during restart. All three Practice structures resumed. Over four minutes after restart, 141 of 141 sampled valuations were available, compared with 130 of 144 in the morning sample. This is a short observation. No migration, grant, schedule or historical charge edits. Morning entries and subsequent Practice fills use different fee estimates. Compare both sides under one calculation at close.

One strategy detail request returned HTTP 500 with a proxy socket hang-up. Both browser probes passed on repeat. Across 14 samples each screen matched its latest applicable response, but all three displayed identical amounts only six times. The screens still have separate refreshes. Seven live and ten Practice setups passed mode checks. The 15:01 handoff and intraday exits remain separate checks. No funded options proof. Commands and results are in `_local/release-2412-mark/receipt.md`.

### 5.96 Assistant integration and navigation · 24 December 2026

Local candidate only. [Opus review](../research/2026-12-24-assistant-integration.md) and [implementation](2026-12-24-assistant-unification.md). DeepSeek can select verified public evidence and resolve paraphrases. Strategy summaries stay local. Screeners and Alerts host their respective controls. Passed 643 Python and 206 frontend tests, lint, types, isolated build and 12 synthetic browser checks. No migration, restart, schedule, trading or permission changes.

### 5.97 Public investigations and local notes · 24 December 2026

Local candidate. [Walkthrough](../operations/2026-12-22-ai-workspace.md#investigate-a-move-and-keep-a-research-note). Opus 5.6 High worked on three slices covering runtime skills, NIFTY research and notes. Pi selects instructions for the task. The combined check can read previous-close participation, hourly movement and daily technicals. Shortened the synthesis prompt after reproducing reasoning exhaustion. A synthetic DeepSeek test returned a plan in 1.28s and a cited observation in 4.05s. Jev labelled eight synthetic headlines correctly. These are spot checks. Interactive charts and Markdown export use the saved answer. No new storage, service, trading or schedule changes. Passed 559 Python and 192 frontend tests, lint, types, isolated build and mobile and desktop checks. No release.

### 5.98 Research notebook scope and release inventory · 24 December 2026

Added §4.20 to distinguish released functionality, the two locally tested changes in §§5.96–97 and the proposed persistent notebook. The checkout still contains uncommitted changes. N1–N4 are planned. This was a documentation pass only. No new tests, commit, migration, service restart or production inspection.


### 5.99 Research notebook implementation and checks · 24 December 2026

Local release candidate. [Walkthrough](../operations/2026-12-22-ai-workspace.md#keep-more-than-one-note-on-the-same-day). Opus 5.6 High via Pi handled the notebook UI, template editor, runtime skill and market sections. One of those sessions also reviewed the backend for privacy. Codex integrated PostgreSQL, Journal links, reviews, timing and the existing workflow lease. Fixed strict request ID validation and prevented oversized notes from blocking subsequent scheduled work.

A clean disposable PostgreSQL instance reached `20261224_assistant_notebook`. The focused Assistant and PostgreSQL run passed 944 tests, Journal passed 165 plus 9 legacy database tests, and the affected web suites passed 671. TypeScript, targeted lint and an isolated Next build passed. Chrome at 390 and 1366 pixels saved synthetic evidence, edited and reopened notes against the test API, exported Markdown and opened Templates. Two six-stock samples averaged 1,025 bytes of JSON and 1,422 bytes per database row before indexes and revisions. A synthetic Pi prompt returned the requested three morning sections. Material-change filtering remains unavailable.

The scored comparison uses the user's own measurable rule and Journal assessment. Automatic scoring against the closing price is outside this implementation. Reviews include original source versions and the latest assessment per note and trade. Keep the acceptance items open for a real scheduled cycle, cross-device use and production checks. No commit, push, production write, restart, trading change or external delivery in this pass.

### 5.100 AI quota resilience · 24 December 2026

Local candidate. DeepSeek and Jev now back off independently and resume on new demand. No queued prompts or polling. Exact quick checks remain available locally. An accelerated ten-day provider outage and recovery passed, including concurrent recovery requests. Across ten synthetic trading sessions the disposable PostgreSQL test recorded ten scheduled reviews, no duplicate runs, no notices and no model requests during scheduled processing. Focused checks passed 336 backend and 143 frontend tests. See [operating instructions](../operations/2026-12-22-ai-workspace.md#when-ai-quota-runs-out). No changes to execution, production or schedules.

### 5.101 End-of-day evidence · 24 December 2026 IST

The 15:47 read-only snapshot closes the session checks left open in §5.95. The 15:01 Practice portfolio held its 15 names without a request. Both intraday Practice structures exited all legs by 15:10:10. The weekly Practice condor remained active. The journal recorded 16 Practice fills and two closed trades, with no net calculation errors, unresolved orders or active approvals in that sample. No live fills occurred. The two fee methods used during the day limit direct comparison of the displayed net results.

The 390 market-hours samples showed 1,090.7 MiB median and 1,213.8 MiB maximum across nine services. The sub-1 GiB goal remains open. The local main tracking ref at `2e54d86` contains the eight commits through `e225e3b`. The later Assistant changes remain local. No new deployment or trading qualification in this review.

### 5.102 Notebook and strategy display checks · 25 December 2026 IST

Opus 5.6 High and Sonnet 5.6 High worked through Pi. Integrated the assistant, screeners and alerts changes with the [Research workflow](../operations/2026-12-22-ai-workspace.md#reuse-a-format). Changes only compares two consecutive closes. Opt-in NIFTY range checks use the previous and current closing prices. Scheduled market templates wait for unfinished close data under the existing retry window. Reopening an older review checks for new sources, edits and changed scores. Practice and live figures share a cache selection rule per setup and mode. No change to execution or accounting.

Tests covered unavailable providers, missing calendar dates, locked thresholds, late prices, a single note after a retry, owner separation, period reviews, multiple browser contexts and mobile export. Production history at the time of the check covered 50 of 50 breadth readings and 4 of 30 complete attribution sessions. Leave incomplete comparisons visible. The optimization experiment saved about 15 MiB on a warm cache with inconsistent timings. It stays out of this release. Market-hours RAM, a real recurring cycle and live trading qualification remain open.

### 5.103 Production checks and a separate P&L experiment · 25 December 2026 IST

Released local commit `8c480c7` as API and web `5dbf61639fc0`. Backup integrity checks passed before the single notebook migration. No push. Signed-in reads and access denial passed. The four Practice option contracts resolved after restart. The writer, grants, schedules, active protection and live settings matched the pre-release snapshot. At startup the closed-market NIFTY feed lacked a forward price. Verify quotes and protection with fresh ticks at the next open.

1,912 automated cases passed. Two isolated concurrent schedulers saved one daily and one weekly review without duplicates or delivery. DeepSeek used synthetic public data, and both follow-ups retained the original scope. All 28 after-hours browser comparisons agreed across list, idea and setup. Of 21 single-setup books, 18 had matching amounts. Three live books remained unavailable on both views because of stale 30 September records or missing 10 December position evidence.

A separate latest-mark read optimization keeps every stage carrying an order ID and skips other stages of exited runs for these reads. A read-only comparison matched every field for 29 setup summaries and their trades. The median time over three reads per version went from 1,117 to 677 ms. This is separate from the production release above. Keep the full stored evidence.

### 5.104 Overnight observations and P&L follow-up · 25 December 2026 IST

Through 05:39 IST, 295 one-minute checks found no service restart, change of authority, schedule or protection policy. NIFTY 50 and NIFTY 500 incremental fundamentals completed with zero failures. During the scheduled backup at 02:30, PostgreSQL's reported usage rose by 412 MiB. Active file cache rose by 411 MiB while anonymous memory stayed near 38 MiB. The whole stack exceeded 1 GiB. No database cap or tuning change.

Krishna approved a separate API release of the read projection after checks. The Journal suite passed 175 cases, the portfolio integration passed, and 36 since-entry and eight notebook cases passed. No schema change, correction of old data or trading change. Keep the market-hour comparison open.

### 5.105 Practice price updates during fills · 25 December 2026 IST

A waiting tick could write a position listed before a sale back over the settled position. Both a partial sale and a full exit reproduced the error. The Practice repository now updates only price, unrealized P&L and timestamp for an open row that still matches the listed timestamp. It skips changed rows without publishing. No new query per tick. The PostgreSQL regression and 60 concurrent update trials preserved every fill. The two deterministic in-memory replays also passed.

The Practice unit area passed 51 tests and PostgreSQL option exits passed five. The paper execution suite passed 45 and failed one. The MCX gold roll raised ROLL_PLAN_QUANTITY_MISMATCH at execution.py line 2629 on both the prior commit and this change. Leave the roll unqualified. A read-only comparison found three old Practice option positions and one delivery quantity differing from net fills. Their histories need separate review. No historical edits.

Krishna approved a single restart for the P&L read change and this separate Practice fix after checks, with no push. The deployment waits for the scheduled broker session refresh. No live execution, schedule or schema changes.

### 5.106 Broker session blocks second switch · 25 December 2026 IST

The combined candidate `845b1ae27378` includes `efa0865` and `08bb2f4`. All 29 read-only setup summaries and trade fields matched. Median batch time fell from 1,083 to 604 ms over three samples per version. At 08:14, the API and web were still on `5dbf61639fc0`, all nine services unchanged. No push or change to grants, schedules, protection or historical rows. Stack usage was 1,358 MiB.

The existing token failed the read-only broker check. The 08:00 scheduler had logged 28 HTTP 403 responses after redirects marked successful by 08:14. The final page status check precedes request token extraction in `backend/broker_api/session/kite_auth.py`. A synthetic redirect reproduced this error. No real token content was inspected. Resolve login and verify the same account, open positions, orders and protection before a new switch. See `_local/launch-2512/receipt.md`.

### 5.107 Conversational assistant and specialist tools · 25 December 2026 IST

**Local implementation.** Three Claude Opus 5.6 High sessions via Pi covered Python orchestration, the Pi adapter and the chat UI. One conversation can use up to three of the five public specialists, with source checks and a combined answer. Exact checks and local strategy, portfolio, journal and automation controls retain their own permissions. Chat and Settings share the model preference in this browser. DeepSeek 4.1 Flash remains the default and Jev separately labels headlines.

**Verification.** 1,000 assistant and disposable PostgreSQL tests and 443 frontend tests passed. TypeScript, lint and a separate Next.js build passed. Mobile Chrome confirmed real DeepSeek replies and follow-up memory with a fictional company. A market and news question combined two synthetic sources and identified the dated snapshot. Desktop Chrome retained a changed selection across reload. Evidence is in local file `_local/chat-2512/receipt.md`.

**Still open.** Catalog presence does not establish entitlement for every model. Private specialists link to local views. General chat has no private record access or trading tools. This work is uncommitted and has not been deployed. The broker login and pending production switch in §5.106 are unchanged.

### 5.108 Inline specialists and Newsy coverage · 25 December 2026 IST

**Local app.** Supersedes the link-only behavior in §5.107. Strategy, Journal, Portfolio and Automation now answer inside chat using existing permissions. A follow-up can reuse an explicit selection. Private results stay out of general chat history. Schedule drafts still require confirmation. Portfolio checks live exposure, while Journal covers recorded trades.

**Newsy.** Verified articles from all 17 active Markets & Economy feeds, including three direct Bloomberg feeds. Paused three empty redirect aliases. Holdings and index checks now prefer that category in local code.

**Checks.** 1,059 backend and 460 frontend tests passed. Isolated mobile and desktop Chromium exercised all four with synthetic records and the provider unavailable. Reload did not replay private reads. See `_local/chat-2512/specialists.md`. No app deployment, commit, broker login or live changes.

### 5.109 Assistant question and tool audit · 25 December 2026 IST

[Tool inventory, evidence and proposed fixes](../research/2026-12-25-assistant-tool-audit.md). 565 focused tests passed. A separate 27-question routing audit and controlled synthetic answers exposed three scope substitutions, a mixed screener/news rejection and indistinguishable Kite failure causes. Interactive NIFTY 50 minute gaps have a read-through path. General history queries do not. Findings are open. No app code or deployment changes.

### 5.110 Native Pi tools and shared history · 25 December 2026 IST

[Local implementation and 81-entry MCP review](../research/2026-12-25-assistant-native-tools.md). Ten public tools, at most three reads across two batches, shared app/MCP candles and returns, and filtered screen → news. Reproduced scope substitutions now return limitations. Missing history reports its cause where known. No new service or worker permissions.

1,060 assistant tests passed and one disposable PostgreSQL test was skipped. 106 frontend tests passed, including the installed Pi SDK with mocked streaming transport. Repeated 27 routing checks and six synthetic failure cases. No real provider or broker requests, deployment, commit or push. Remaining limits include dated breadth, historical weights, two-strike options, provider behavior and scheduled candle coverage.

### 5.111 Real DeepSeek, saved Kite history and notebook verification · 25 December 2026 IST

[Verification details](../research/2026-12-25-assistant-native-tools.md#live-model-check--25-december-2026). Fixed named dates, saved daily fallback, historical cutoffs and notebook wording. Two daily answers matched independent calculations. The two intraday prompts reported missing bars without inventing results. Real DeepSeek chose the requested return windows and the after-close notebook template. 1,094 backend and 463 frontend tests passed, plus the isolated provider-backed Notes test.

Fresh Kite history and the account preflight both returned TokenException. Production remains on 5dbf61639fc0 pending reconnection, fresh history checks and the §5.106 release checks. Calendar version 5 missed the November 8 special session. No production data edits or trading changes. Local evidence in `_local/verify-2512/receipt.md`.

### 5.112 Redirect diagnosis and local test · 25 December 2026 IST

The deployed login and token storage files match December 23. The registered landing page returned a Cloudflare challenge for a query with public login status parameters. The observed 403 occurs before the token exchange. Port 8777 logs query parameters and serves no callback route. A [loopback test page](../../scripts/kite_callback.py) passed a synthetic redirect on 127.0.0.1:8778 inside an isolated copy of the API image. It is a blank page only. No production listener, developer-console change, broker login or session write. See [Kite's personal desktop guidance](https://kite.trade/docs/connect/v3/apps/).

### 5.113 Loopback listener deployed separately · 25 December 2026 IST

Krishna approved deployment of the callback only. The independent [Compose project](../../compose.callback.yml) joined the running backend network namespace. The backend followed a synthetic 302 to the listener and received an empty 200 with no cache, no referrer and zero listener log lines. The service bound only to 127.0.0.1:8778. No API restart, new host port, session exchange or broker configuration edit. This leaves §5.111 on hold. A replacement API container needs the listener reattached. Kite's [manual login guidance](https://forum.kite.trade/t/multiple-apps-with-same-redirect-and-postback-url/14821) still applies. Local evidence in `_local/callback-2512/receipt.md`.

### 5.114 Backend port only · 25 December 2026 IST

Supersedes §5.113. Krishna approved a local commit and retirement of the unused callback container and requested that the API restart be held. The listener on 8778 is gone. Production `kite-app` kept its original process. The registered URL was still unchanged at the last owner update.

The [single-port version](../kite-algo-platform-reference.md#3-broker-integration) checks the exact local redirect before any self-request. A synthetic broker redirect, temporary session storage, same-account reuse, account isolation and access-log redaction were tested offline. Docker still maps host 18777 to API 8777. No production switch or live login. Keep the console unchanged until the updated backend is running. Revalidate the broker account, orders, exposure, protection and market connections before the held release. Evidence in `_local/callback-2512/integrated/receipt.md`.

### 5.115 Backend callback deployed · 25 December 2026 IST

Krishna approved the restart and saved the redirect `http://127.0.0.1:8777/broker/callback` before cutover. The previous redirect returned 403 and the old process timed out when following the local redirect. Production now runs the two backend files from `f460d07` on the existing image base. The gateway reattached with its original image ID. The runner, frontend and market runtime stayed up. No extra listener, migration, trading permission or schedule changes.

Startup renewed the session at 13:32:19 IST. A separate read-only Kite check verified the saved account and found zero open net positions and zero pending orders. Both market connections reported connected. The API returned 200 internally for the empty callback and 404 through host port 18777. The test query was absent from access logs. One writer and the active Practice protection matched preflight. The next scheduled renewal and open-market ticks remain unverified. Local release checks are in `_local/callback-2512/release/`.

### 5.116 AI verification after Kite recovery · 25 December 2026 IST

[Verification and evidence](../research/2026-12-25-ai-verification.md). Fresh hourly RSI, both NIFTY windows, scoped news, DeepSeek and notebook checks completed. 493 isolated backend, 9 notebook and 124 UI tests passed. Three separate provider-enabled assertions differed. Hold the AI release pending return-date and saved-price discrepancies. All four alert/screener tasks in the [review](../research/2026-12-25-alerts-screeners-ai-review.md) remain incomplete. Production stays on §5.115. No account changes.

### 5.117 Alert and screener correctness and in-app skills · 25 December 2026 IST

Approved the [agent plan with conditions](2026-12-25-screeners-alerts-ai-master-plan.md#approval). Stage 1 remains open. Local fixes cover rule calculations, verified daily sessions, pause, terminal states, grouped delivery, historical dates, partial data and reviewed alert drafts. [Checks and limitations](../research/2026-12-25-ai-and-screener-fixes.md) include real DeepSeek on previously captured public market data, a temporary notebook and five specialist probes. No deployment or historical repairs. Preserve §5.115. Remaining work includes a source audit, old definitions and subscriptions, bounded IV/OI coverage, real-session delivery and later stages.

### 5.118 Chat drafts and verified Muhurat calendar · 25 December 2026 IST

[Local checks and corrected EMA replay](../research/2026-12-25-ai-and-screener-fixes.md#follow-up-verification--25-december). Assistant drafts preserve EMA/SMA operands and percentage intervals. The options reader labels partial IV/OI coverage. The corrected November session yields 8 upward crosses over 18 sessions, independently confirmed for all 900 stock-days. The AI and calendar changes remain local. Production needs calendar refresh and verification before the EMA scan is restored. No production scan changes.

### 5.119 Historical NSE Budget sessions · 25 December 2026 IST

Local calendar fix for the two [Budget sessions](../kite-algo-platform-reference.md) on 1 February 2025 and 2026. The scheduled refresh can correct older holiday rows even after year rollover. The alerts agent reports both faulty scans archived with history preserved. Keep the EMA scan archived until deployment and calendar verification. No calendar write or production restart in this task.

| File | Change |
|---|---|
| `backend/broker_api/market/nse_calendar_source.py` | Apply dated NSE circulars during generation and merge. |
| `tests/broker_api/test_nse_calendar_source.py` | Check Budget weekends, earlier years, overrides, source references and repeat refresh. |
| `documents/kite-algo-platform-reference.md` | Document the hours, sources and historical limits. |
| `documents/plans/2026-12-17-autonomous-master-plan.md` | Record the verification and scope. |
| `AGENT_MEMORY.md` | Hand off the calendar refresh checks. |

Local commands and results

```sh
timeout 60 bash _local/fix2512/test tests/broker_api/test_nse_calendar_source.py tests/broker_api/test_exchange_calendar.py tests/broker_api/test_daily_candle_finalization.py # 61 passed, 2 SQLAlchemy warnings
PYTHONPATH=. PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/postgres REDIS_URL=redis://127.0.0.1:1/0 .venv/bin/python _local/fix2512/muhurat.py # 900/900 comparisons, 8 upward crosses
```

The offline replay starts in March 2026. It confirms the December result remains unchanged. The February cases use test fixtures.

### 5.120 Assistant delivery and destination settings · 25 December 2026 IST

Local verification of the shared working tree after 5534310, including uncommitted Stage 7 code. No production changes, outbound messages, staging or deployment. Hold release pending a decision on delivery precedence and a regression test. The 120-second Next.js HTTP rewrite timeout applies across proxied API calls. Intraday rules check up to 60 daily qualifiers with a 90-second budget.

- Enabling the skipped tests alone produced 21 setup errors at `test_assistant_delivery_postgres.py:27`. SQLAlchemy could not resolve the hosted execution request table on shared metadata. Preloading the strategy models before pytest gave 21 passes. The standalone fixture still needs isolation.
- The two extra probes reproduced current behavior. Changing strategy news after assistant confirmation made the same ntfy target unavailable. A trigger confirmed after destination quiet hours were configured sent at 10:01 during the 09:30–11:00 quiet period. Only the fake adapter was called. See `backend/assistant/delivery.py` (`_fingerprint`, `_matches`) and `backend/notifications/worker.py` (assistant urgency). Keep actual recipient changes subject to fresh confirmation.
- Files changed here are this progress entry, the handoff in `AGENT_MEMORY.md`, and a local diagnostic in `_local/fix2512/test_channel_scope.py`. No application edits.

With disposable PostgreSQL on localhost port 15433, a fresh schema per test, disabled dotenv and `ASSISTANT_TEST_PG=1`

```sh
timeout 90 .venv/bin/python -c 'import backend.strategies.models, pytest; raise SystemExit(pytest.main(["-q", "--tb=short", "tests/integration/test_assistant_delivery_postgres.py"]))'
timeout 90 .venv/bin/python -m pytest -q --tb=short _local/fix2512/test_channel_scope.py
```

### 5.121 Assistant delivery integration · 25 December 2026 IST

Supersedes the two local delivery issues and test setup blocker in §5.120. Verified on the working tree at `f062f0a`. That commit also removed the global 120-second override. The application now polls slow scan jobs.

- `backend/assistant/delivery.py` excludes destination preferences from recipient identity. Research keeps its confirmed digest times and obeys both quiet windows through the existing worker deadline check. Quiet digests stay in the app. Eligible triggers group afterwards. A recipient or secret reference change still invalidates consent.
- `tests/integration/test_assistant_delivery_postgres.py` creates only the required tables. Added four checks for channel edits, overlapping quiet periods, queued expiration and in-app digests.
- `documents/kite-algo-platform-reference.md` describes the delivery policy.
- `documents/plans/2026-12-17-autonomous-master-plan.md` records the release status and checks.
- `AGENT_MEMORY.md` records the handoff.

First three regression cases failed before the fix. Final checks used disposable PostgreSQL at 127.0.0.1:15433 and a recording adapter. No worker edits, real sends, deployment, migration or trading changes.

```sh
# Isolated database with ASSISTANT_TEST_PG=1 and PYTHON_DOTENV_DISABLED=1
timeout 90 .venv/bin/python -m pytest -q --tb=short tests/integration/test_assistant_delivery_postgres.py # 25 passed
timeout 30 bash _local/fix2512/test tests/assistant/test_delivery.py tests/assistant/test_strategy_monitor.py # 63 passed
```

Next release checks include combined deployment verification, calendar verification, real phone delivery and the five-session trial. Keep the EMA scan archived until the calendar check.

### 5.122 Release and browser sign-in · 25 December 2026 IST

- Deployed the API and frontend with alerts, screeners, assistant changes and calendar corrections in `f90b624`, then browser sign-in in `038cab7`. The gateway reconnected. The existing runner, market service, database and Redis stayed running. No trading permissions, schedules or notification flags changed. No trades were submitted.
- Verified a private backup by reading the archive, checking required tables and verifying the checksum. Startup advanced only from `20261224_assistant_notebook` to `20261225_admin_credential`. The new single-owner table stayed empty. Existing sign-in and access controls passed. No owner password was changed. [New installation and upgrade steps](../getting-started.md#set-your-app-password).
- Release checks included 496 targeted backend checks, 166 frontend checks, 39 SDK example tests, 33 authentication checks including disposable PostgreSQL, 33 market route tests and 47 hosted route tests with simulated brokers. A mobile and desktop browser walkthrough exercised first setup, password change and fresh login with synthetic accounts. Production checks used the existing session, verified protected routes reject anonymous access and checked the watchdog, broker, gateway, callback privacy and both market connections. These checks took place on a holiday.
- [Public guides](../README.md), an [agent maintenance skill](../../.agents/skills/kite-algo-docs/SKILL.md) and [documentation checks](../../.github/workflows/public-docs.yml) are in `7ce2966`. The example in `bea3664` is Practice-only.
- NIFTY session priming failed after five startup attempts. Check fresh quotes and options when trading resumes. The current calendar still reports 1 February 2025 and 8 November 2026 as holidays. Check the next successful refresh, verify both special sessions, then review the archived EMA scan before recreating it with a new baseline. Keep both faulty rules archived for now. Verify live prices, option ticks, holding coverage, phone latency and five complete sessions per the [alert plan](2026-12-25-screeners-alerts-ai-master-plan.md). External AI delivery remains off.

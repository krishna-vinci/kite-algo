# Pi tools and MCP coverage

> Historical test record. The [25 December release](../plans/2026-12-17-autonomous-master-plan.md#5122-release-and-browser-sign-in--25-december-2026-ist) supersedes the deployment status below.

25 December 2026 · Local implementation after the [question audit](2026-12-25-assistant-tool-audit.md). Deployment and a paid provider check remain outstanding.

## What runs where

The app uses the pinned `@earendil-works/pi-ai` 1.10.0 package in the Next.js server. The Pi CLI is a separate installation. No CLI, shell, MCP client, extension or worker credential is required by chat. External clients still go through the existing Go MCP server and worker permissions.

1. The signed-in [chat service](../../backend/assistant/service.py#L246) handles exact questions and private panels first. Direct price checks and supported screener/news combinations work without an AI request.
2. For open public questions FastAPI supplies a fixed [read catalogue](../../backend/assistant/agents.py#L30). The [Pi adapter](../../frontend-next/lib/server/assistant/models.ts) submits tool schemas with the question, then reads streamed tool calls through the SDK. A call is a proposal. The web service has no dispatch route for an arbitrary MCP name.
3. The [conversation adapter](../../frontend-next/lib/server/assistant/conversation.ts) checks names and arguments. The [orchestrator](../../backend/assistant/orchestrator.py#L308) independently checks them again, runs the reads concurrently and can supply their summaries for one additional round. At most three distinct reads run in two batches. Previously read tools are removed. The final answer cannot start more work. Legacy specialist selection remains available for workflows and private panels.
4. The server resolves symbols from the user's text or selected scope. The model may supply return periods only when the question supports those exact periods. It cannot supply an account, credential, URL, executable, SQL or broker operation. Private answers stay outside the public tool loop. Treat free text entered in general chat as visible to the chosen model provider.
5. If interpretation fails, the tool's verified summary remains. Unsupported requests should include the missing requirement. The model is not guaranteed to select every needed tool, and the server does not understand every phrasing.

## Public tool catalogue

| Tool | Purpose | Source and limits |
|---|---|---|
| `breadth` | Advances and declines | Market movers for NIFTY 50 and Bank Nifty versus the previous close |
| `movement` | Intraday constituent performance | Delegated check covers NIFTY 50 over 60 minutes. Direct screens support other windows |
| `technicals` | Daily technical snapshot | EMA 8/16/50 and RSI 14. Direct screens also support custom periods |
| `headlines` | Company or constituent news | Limited 24-hour Newsy sample. Matched headlines cannot prove causality |
| `events` | Upcoming events | India calendar covering two days |
| `straddle` | Same-strike NIFTY option pair | Archived snapshots. No two-strike strangle report |
| `company` | Company facts | Single NSE ticker, local prices and earnings, public news and calendar |
| `brief` | NIFTY summary | Last verified completed close |
| `market_candles` | Historical price ranges, comparative closing changes, EMA and RSI | [Same candle service as MCP](../../backend/market/candles.py#L65). [Chat checks](../../backend/assistant/price_history.py#L128) up to three instruments on completed dates in IST. Intervals are 1m, 5m, 15m, 1h and daily |
| `market_returns` | Compare specified return periods | [Shared return service](../../backend/market/returns.py#L86). 1D means previous close. 1W, 1M, 3M, 6M and 1Y use calendar offsets. The service can use a live price, unlike the completed-date tool |

### Data behavior

- Dated prices use the shared chart cache, then Kite on cache miss. A failed daily request can use saved daily bars with a source warning. The chat does no historical candle ingestion. Older observations are not necessarily in the permanent database. This path does not stitch partial database ranges or verify every missing trading day.
- A period in days means the preceding completed calendar dates for this price tool. Dated technical screens of constituents continue to use trading sessions. Historical summaries display the actual first and last returned bar timestamps, count and coverage caveats. EMA and RSI use the bars returned within the range. No implicit extra warm-up period is fetched.
- A stale, truncated or conflicting candle result is withheld. One failed stock does not invalidate other verified stocks. For single-date prices, a market holiday with no data is not replaced by the prior close.
- The existing interactive constituent path still [supplements missing minutes](../../backend/assistant/minute_history.py#L54). Session unavailable, request failure, unusable bars, empty results and timeout have separate messages. Scheduled movement analysis still needs stored bars.
- For a supported [screen followed by news](../../backend/assistant/service.py#L261), only the filtered table's stocks enter the news check. An empty screen does not expand to all members. A news outage leaves the screen visible. Saving the screen does not schedule this extra news lookup.
- Specific guards stop the reproduced substitutions of NIFTY 50 for NIFTY 500, the latest session for dated breadth, and a straddle for a strangle. A sector index and the same sector within NIFTY 50 have different memberships.

## MCP inventory and access decisions

The [Go catalogue](../../mcp/go/internal/catalog/catalog.json) has 81 entries before [profile and capability filtering](../../mcp/go/internal/policy/policy.go#L110). This is a static exposure review of every entry, not 81 live executions. Read-only status alone does not make a tool safe for external model context. App-native names need not match the transport names. All MCP writes remain outside the assistant. No Go catalogue or permission changes were required.

| Group | MCP tools | In-app decision |
|---|---|---|
| market_data (8) | `market_calendar`, `market_candles`, `market_global`, `market_indices`, `market_movers`, `market_options_snapshot`, `market_returns`, `market_volatility` | Share the candle, returns and mover services. Use existing app checks for events and archived pairs. No generic feed access. |
| market (12) | `get_candles`, `get_current_candle`, `get_historical_candles`, `get_index_constituents`, `get_index_status`, `get_market_calendar`, `get_market_calendar_status`, `get_market_depth`, `get_market_snapshot`, `get_quotes`, `resolve_instruments`, `search_instruments` | Keep instrument resolution and history access in the backend. No worker credentials in chat. |
| indicators (1) | `calculate_indicator` | Use existing Python calculations for supported indicators. No arbitrary model-defined computations. |
| fundamentals (3) | `get_fundamentals_features`, `get_fundamentals_statements`, `get_fundamentals_status` | Use verified dated inputs in company and NIFTY reports. No general statement browser in chat. |
| options (13) | `get_option_chain`, `get_option_greeks`, `get_option_max_pain`, `get_option_mini_chain`, `get_option_pcr`, `get_option_protection`, `get_option_run_state`, `list_option_expiries`, `preview_option_entry`, `preview_option_exit`, `preview_option_strategy`, `replay_option_protection`, `resolve_option_contracts` | Expose only the archived pair check. Leave live chain operations, protection and previews outside the public tools. |
| discovery (7) | `get_account_portfolio`, `get_capabilities`, `get_funds`, `get_run`, `get_run_funds`, `get_run_health`, `list_runs` | Account information stays in owner-scoped views. No direct public-model access. |
| orders (12) | `get_basket`, `get_bracket`, `get_gtt`, `get_order`, `get_order_history`, `list_baskets`, `list_brackets`, `list_gtts`, `list_orders`, `list_trades`, `preview_basket`, `preview_order` | No generic order or preview access. Refer to the local journal for recorded results. |
| runs (5) | `check_run_safety`, `get_run_pnl`, `get_run_protection`, `list_execution_events`, `list_run_timeline` | Use the local strategy and journal panels for permitted evidence. |
| data_write (2) | `refresh_fundamentals`, `request_history` | Excluded from model tools. |
| trade_write (18) | `cancel_bracket`, `cancel_order`, `create_bracket`, `create_gtt`, `create_option_run`, `create_run`, `delete_gtt`, `enter_option_run`, `exit_option_run`, `exit_run`, `log_run_decision`, `modify_gtt`, `modify_order`, `place_basket`, `place_order`, `update_option_protection`, `update_run_protection`, `update_run_risk` | Excluded from model tools. |

### Verification

The 27 routing questions and six controlled failure cases in the audit were repeated with simulated dependencies. The [history tests](../../tests/assistant/test_price_history.py) cover ticker-specific partial results, cache reuse, hourly RSI, conflicting observations, invalid requests and filtering before news. [Native orchestration](../../tests/assistant/test_orchestrator.py) checks the read budget, arguments, rejected tools and scope. [Pi transport](../../frontend-next/lib/server/assistant/tool-transport.test.ts) exercises the installed SDK and OpenCode Go adapter with a mocked HTTP stream. It does not establish live model access or real-world tool selection quality.

1,060 backend tests passed. The PostgreSQL-only case in test_since_entry was skipped. 106 frontend tests passed. TypeScript, ESLint and Ruff passed. The previous failure examples, exact commands and file list are in the local receipt `_local/chat-2512/native-tools.md`.


### Live model check · 25 December 2026

An isolated copy of the Pi route reached DeepSeek 4.1 Flash. The model selected `market_returns` with 1W and 3M for the Infosys comparison. A separate model interpretation of the two-stock price result agreed with both close changes. Exact dated requests use the app calculator directly. A public notebook instruction produced the breadth and leaders sections after close. The test saved, edited, reopened and searched a synthetic note on disposable PostgreSQL.

Kite rejected the active session. The checks used public daily candles copied read-only to the disposable test server. No successful broker passthrough, hourly RSI or gainers-to-news lookup was established. Both incomplete intraday requests explained their missing data. The November sample has 20 bars including the [8 November special session](https://archives.nseindia.com/content/circulars/CMTR76941.pdf). The installed calendar marked that Sunday a holiday. Session-count verification remains separate from the price comparison.

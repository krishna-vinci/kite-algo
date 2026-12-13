# Trader frontend: design (rev 1, draft for owner review)

Date: 13 Dec 2026. Owner: Krishna. UI work by Claude (not delegated).
Goal: the app becomes a trader's terminal, not an admin panel. Built so AI agents can read the same
data later: every number on screen comes from one documented backend endpoint that an agent (MCP)
can call too.

## 1. Principles

1. **Backend owns data, frontend shows it.** The browser never calls Kite, yfinance or biquote
   directly. The backend fetches, caches and normalises; the frontend and MCP read the same endpoint.
2. **Every response says how fresh it is:** `as_of`, `source`, `stale: bool`. A widget whose data is
   stale shows it (greyed value + age), never a silent old number.
3. **One widget failing never breaks the page.** Each section loads on its own query with its own
   loading, empty and error state.
4. **Live where it matters, polled elsewhere.** Index prices, movers and the deck are live (the
   existing price websocket, `backend/api/routers/alerts_market_ws.py`). Global markets, calendar,
   returns and options snapshot are polled (30 s to 15 min).
5. **Page state lives in the URL** (selected index, interval, σ mode), so a link or an agent can open
   the exact view.
6. **No order without the governed path.** The floating ticket sends through the same backend order
   rules as today (confirmation, margin, kill switch). It never adds a new way to reach Kite.

## 2. App shell (every page)

- **Top bar:** index ticker strip (NIFTY, BANK NIFTY, India VIX, GIFT Nifty + pinned extras), market
  status and clock (pre-open / open / closed, time to close), kill switch state.
- **Left rail:** Market (home), Options, Strategies, Portfolio, Journal, Alerts, Safety, Settings.
- **Bottom deck** (collapsible, resizable, remembers height):
  - tabs: Positions (live P&L per position and total), Orders (today, working first), Strategies
    (running ones, today's P&L, last signal), Alerts (latest);
  - one-line summary when collapsed: total P&L, open positions, working orders, red badge on
    problems.
- **Floating order ticket:** opens from anywhere (keyboard `B`/`S`, or from any symbol, chain row or
  position), draggable, stays open across pages. Details in section 5.
- **Command palette** (`Ctrl+K`): jump to a symbol, page, strategy; add an index to the strip.

## 3. Market page (home)

| Section | What it shows | Data |
| --- | --- | --- |
| Index strip | NIFTY, BANK NIFTY, VIX, GIFT Nifty; `+` adds any index for the session (FINNIFTY, MIDCPNIFTY, SENSEX, sector indices) | Kite live ticks |
| Main chart | Candles (TradingView lightweight charts v5), 1m/5m/15m/1h/1D; previous day high/low/close lines; σ levels as lines | Kite historical + live ticks |
| Index movers heatmap | One tile per constituent: size = weight, colour = % move, label = **index points added or taken**; top 5 up / top 5 down; sector totals. NIFTY 50 and BANK NIFTY | Kite live ticks + index baselines (free-float weights, already in Settings → Index Baselines) |
| σ levels | Bell curve with the current price on it; ±1σ, ±2σ, ±3σ in points and price; toggle IV-based (to expiry, from ATM IV / VIX) or history-based (N-day returns) | option chain IV; Kite daily candles |
| Returns table | 1D, 1W, 1M, 3M, 1Y, custom range, for every index on the strip | Kite daily candles |
| Options snapshot | ATM straddle (expected move), PCR, max pain, biggest OI build-up strikes, nearest expiry, expiry countdown | existing option chain backend |
| Breadth | Advancers / decliners for NIFTY 50 and BANK NIFTY | derived from the heatmap data |
| Global | Dow, S&P 500, Nasdaq, US futures, crude, gold, USD/INR, US 10Y, DXY | yfinance, cached server-side 1-5 min |
| Economic calendar | Today and this week, India + US first, importance filter, actual vs forecast vs previous | biquote `/api/calendar` (keyless, 54 countries incl. IN), cached 15 min |

Later (not in this design's first release): earnings calendar (needs a source check: NSE board
meetings or a free feed), FII/DII flows (NSE after close).

### Index points formula (from the old kite-app page, improved)

`points_i = index_prev_close × w_i × r_i`, where `w_i` is the stock's live free-float weight and
`r_i` its return since previous close. The sum of points equals the index move up to rounding; the
page shows the residual so a stale weight is visible.

### σ levels

- IV-based: `σ_points = spot × IV × sqrt(days_to_expiry / 365)`, from the ATM IV of the selected
  expiry (fallback: India VIX for NIFTY).
- History-based: standard deviation of daily log returns over N days (20 default), scaled to the
  chosen horizon (1D, to expiry, 1W).
- The bell curve marks where today's move sits (z-score), e.g. "+1.4σ".

## 4. Backend: market read API (new router, read-only)

All `GET`, cookie-authenticated like the rest of the UI, each also exposed as an MCP tool.

| Endpoint | Returns |
| --- | --- |
| `/api/market/indices?symbols=` | price, change, % change, prev close, day high/low |
| `/api/market/candles?symbol=&interval=&from=&to=` | OHLC candles |
| `/api/market/movers?index=NIFTY 50` | per constituent: weight, ltp, % change, points; sector totals; residual |
| `/api/market/sigma?symbol=&mode=iv|hist&horizon=` | σ, levels, z-score of today's move |
| `/api/market/returns?symbols=&from=&to=` | period returns |
| `/api/market/options-snapshot?underlying=` | straddle, PCR, max pain, OI build-up, expiry |
| `/api/market/global` | global quotes (yfinance) |
| `/api/market/calendar?from=&to=&countries=&importance=` | normalised events (biquote) |

Live updates reuse the existing price websocket; the movers heatmap subscribes to the constituents'
tokens.

## 5. Floating order ticket

- Opens prefilled from a symbol, option chain row or position; or empty with symbol search.
- Fields: symbol, buy/sell, quantity (lots for F&O), product (MIS/NRML/CNC), order type, price.
- **Exits on the ticket (owner decision 13 Dec):** stop-loss (price or points or %), target, trailing
  stop, and an option-structure rupee stop when the ticket holds several option legs.
- **Owner:** default is the built-in **Manual** strategy; a dropdown can attach the order to a running
  strategy instead.
- Shows before send: required margin (Kite basket margin), charges, and whether the kill switch or
  a lane rule would refuse it.

### Backend needed (today there is NO manual order entry; write routes are off by decision)

- A built-in **Manual** hosted strategy per account. Ticket orders go through the existing governed
  path (proposal, admission, execution) as that strategy, so protection, attribution, P&L, the kill
  switch, the Kite position cap and the daily reconciliation all apply with no second order path.
- Stop-loss / target / trailing are app-side protection rules on the resulting position (existing
  protection runtime). Options also get the Kite ATO disaster stop when that flag is on. Equity can
  optionally rest an SL-L order at Kite (SL-M is blocked for options).
- Modify / cancel a working ticket order and edit its stop or target from the bottom deck.
- High-risk backend work: implemented by Codex, reviewed and tested by Claude, its own release.

## 6. Milestones (each one released separately after the owner's yes)

1. **Shell:** bottom deck (positions, orders, strategies, alerts), top strip, command palette.
2. **Market page part 1:** market read API (indices, candles, movers), main chart, heatmap.
3. **Market page part 2:** σ levels, returns table, options snapshot, breadth.
4. **Market page part 3:** global markets, economic calendar.
5. **Floating order ticket:** backend Manual strategy + ticket orders + stop/target/trailing first
   (Codex), then the ticket UI (Claude). Released only after the Monday tests and the supervised run
   show the exit paths work with real money.

Each milestone: backend tests for the new endpoints, vitest for helpers (points formula, σ maths),
Playwright smoke at 1440 px and 390 px, no console errors.

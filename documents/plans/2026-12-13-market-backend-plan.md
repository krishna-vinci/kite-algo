# Market data backend: implementation plan

Design: `documents/plans/2026-12-13-trader-frontend-design.md` sections 1, 3, 4.
Owner decisions (13 Dec): backend first, properly organised; std-dev method from the owner's old
`krishna-vinci/investing-app-personal` (`main.py` `/stock_analysis/{ticker}`), improved; biquote for
the economic calendar; yfinance for US indices and stocks; data must be agent-ready (MCP).

## Goal

One read-only package, `backend/market/`, that serves everything the Market page shows, through
`GET /api/market/*`, each endpoint also an MCP tool. No orders, no writes to trading tables.

## Rules for every endpoint

- Response envelope: `{"data": ..., "as_of": ISO-8601 UTC, "source": "kite|yfinance|biquote|derived",
  "stale": bool, "warnings": [str]}`.
- Upstream calls go through `cache.py`: Redis TTL cache, one in-flight fetch per key, and on upstream
  failure the last good value is returned with `stale: true` and a warning. No value at all: HTTP 503
  `{"code": "MARKET_SOURCE_UNAVAILABLE", "source": ...}`.
- Cookie-authenticated owner session like the other `/api/*` UI routes (copy the dependency used by
  `backend/options/api/market_router.py`).
- Inputs validated (symbols from an allow-list or the instrument catalog; date ranges capped).
- Kite calls reuse the existing system Kite client and rate limits; never a second login.
- Tests use fakes only: no network, no Kite, no yfinance, no biquote.

## Package layout

```
backend/market/
  __init__.py
  envelope.py        MarketResponse model + helpers
  cache.py           Redis TTL cache, single-flight, stale-on-error
  sources/
    kite_source.py   index quotes (LTP/OHLC/prev close), daily + intraday candles (reuse candle storage
                     and kite.historical_data the way backend/api/services/market_data.py does)
    yahoo_source.py  yfinance quotes and daily history (US indices, futures, crude, gold, USDINR, US10Y, DXY)
    biquote_source.py  https://biquote.io/api/calendar (keyless; from/to/countries/importance/type)
  indices.py         index strip
  candles.py         OHLC for chart (1m,5m,15m,1h,1D)
  movers.py          constituents, weights, points, sector totals, breadth
  volatility.py      sigma levels, histogram + normal fit, days-within stats
  returns.py         period returns
  options_snapshot.py  straddle, PCR, max pain, OI build-up (reuse backend/options analytics)
  global_markets.py  yfinance board
  calendar.py        normalised economic events
  router.py          /api/market/* (registered in backend/main.py like the other routers)
```

## Endpoints and exact maths

1. `GET /api/market/indices?symbols=NIFTY 50,NIFTY BANK,INDIA VIX` (default those 3 + any allowed
   index): `[{symbol, ltp, change, change_pct, prev_close, open, high, low}]`. TTL 2 s.
2. `GET /api/market/candles?symbol=&interval=1m|5m|15m|1h|1D&from=&to=`: `[{t, o, h, l, c, v}]`,
   max 2000 bars. TTL 5 s intraday, 1 h daily.
3. `GET /api/market/movers?index=NIFTY 50|NIFTY BANK`: per constituent `{symbol, sector, weight_pct,
   ltp, prev_close, change_pct, points}`; `points = index_prev_close * (weight_pct/100) * (change_pct/100)`
   with live free-float weights from `kite_ticker_tickers` (`backend/broker_api/instruments/index_ingestion.py`,
   `ensure_fresh_live_metrics`); plus `sectors: [{sector, weight_pct, points}]`, `breadth: {advancers,
   decliners, unchanged}`, `index_change_points`, `residual_points = index_change_points - sum(points)`.
   TTL 2 s.
4. `GET /api/market/volatility?symbol=&lookback_years=1|3|5|10&windows=5,22,252&custom_days=30&mode=hist|iv`:
   - daily log returns `r` over the lookback (Kite daily candles; yfinance for non-Kite symbols);
   - **fixed method** (the old code took the std of the rolling-vol series, which is wrong):
     `sigma_N = std(r over the last 252 sessions, ddof=1) * sqrt(N)` for each window N, and also
     `sigma_N_recent = std(last N daily returns) * sqrt(N)`; return both, label which is which;
   - levels per window: `price * exp(±k * sigma_N)` for k = 1, 2, 3, and the same in points;
   - today's z-score: `(today's return) / std(daily r)`;
   - `histogram`: 60 bins of daily returns in %, density; `normal_fit`: mean, std, pdf at bin centres
     (compute the pdf with math/numpy, no scipy);
   - `fluctuation`: share of days within ±1 % and ±2 %, and beyond ±3σ (fat-tail check);
   - `mode=iv` (index only): `sigma_expiry = ATM IV of the nearest expiry * sqrt(days_to_expiry/365)`
     from the existing option chain analytics; fallback India VIX for NIFTY 50; levels as above.
   TTL 60 s.
5. `GET /api/market/returns?symbols=&periods=1D,1W,1M,3M,1Y&from=&to=`: `{symbol: {period: pct}}`,
   custom `from`/`to` adds a `custom` entry. TTL 60 s.
6. `GET /api/market/options-snapshot?underlying=NIFTY|BANKNIFTY&expiry=`: `{expiry, days_to_expiry,
   spot, atm_strike, straddle, expected_move_pct, pcr, max_pain, oi_buildup: [{strike, type, oi,
   oi_change}] top 5 each side}`. Reuse the existing chain / PCR / max-pain code in
   `backend/options/api/market_router.py`; do not duplicate the maths. TTL 5 s.
7. `GET /api/market/global`: fixed board `^DJI ^GSPC ^IXIC ES=F NQ=F CL=F GC=F INR=X ^TNX DX-Y.NYB`
   `[{symbol, name, last, change, change_pct, as_of}]`. TTL 60 s.
8. `GET /api/market/calendar?from=&to=&countries=IN,US&importance=high,medium`: biquote events
   normalised to `{id, time, time_exact, country, currency, name, importance, type, unit, multiplier,
   actual, forecast, previous, revised_previous, source_url}`; nulls kept as null (never 0); date only
   when `timeMode != exact`. TTL 15 min.

## MCP

Register each endpoint as a read-only tool in the Go MCP catalog (`mcp/go/internal/catalog`,
`dispatch/table.go`), following how existing read tools are declared. Tool names `market_indices`,
`market_candles`, `market_movers`, `market_volatility`, `market_returns`, `market_options_snapshot`,
`market_global`, `market_calendar`.

## Dependencies

Add `yfinance` (pinned exact version) to `backend/requirements.txt`. No scipy.

## Tests (`tests/market/`)

- `test_envelope_cache.py`: TTL hit, single-flight, stale-on-error, 503 with no value.
- `test_movers.py`: points formula, sector totals, breadth, residual, on a fixed 3-stock fixture.
- `test_volatility.py`: known series -> sigma, levels, z-score, histogram sums, normal fit; regression
  test proving the old std-of-rolling-vol bug is not used.
- `test_returns.py`, `test_calendar.py` (null handling, timeMode), `test_global.py` (fake yfinance).
- `test_router.py`: each endpoint 200 with fakes, auth required, bad input 422.
- Go: `go test ./internal/catalog/... ./internal/dispatch/...` for the new tools.

## Release

One release after review, after market hours. Read-only feature: no change to trading paths.

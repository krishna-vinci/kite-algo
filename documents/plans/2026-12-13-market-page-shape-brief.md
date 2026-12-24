# Design brief: app shell + Market page (impeccable shape)

Inputs: `frontend-next/PRODUCT.md`, `documents/plans/2026-12-13-trader-frontend-design.md`,
backend `GET /api/market/*` (released 13 Dec). Image probes skipped: this harness has no native image
generation.

## 1. Feature summary

The Market page is the home screen the owner opens at 09:15 and keeps open all day: index candles,
who is moving the index, how far the market can move (sigma), options pulse, global cues and today's
events, all on one 1920x1080 screen. The shell (top strip, left rail, bottom deck) wraps every page.

## 2. Primary user action

Read the market's state in under 5 seconds (direction, who is driving it, how stretched it is), then
act: open a ready-made launch or check a position, without leaving the page.

## 3. Design direction

- **Color strategy: Restrained**, with a disciplined data palette. Tinted neutrals carry the surface;
  colour appears only as meaning: up / down (always with sign or arrow), the heatmap scale, sigma
  bands, and orange reserved for real money. No decorative accent.
- **Theme scene:** the owner at a desk monitor from 09:15 to 15:30, light changing from bright
  daylight to a dim evening room, glancing at moves between other work. Both themes ship, with a
  switch that follows the OS by default. Dark is a tinted ink (the current tokens), light is a warm
  paper, not pure white. Neither is the "real" one; both are tuned equally.
- **Anchors:** Kite web (calm, quick, no decoration); TradingView (chart is the centre, everything a
  key away); finviz map (treemap readability).

## 4. Scope

Production-ready, shipped quality. Breadth: the shell (top strip, left rail, bottom deck shell with
Positions / Orders / Strategies / Alerts tabs reading existing endpoints) and the full Market page.
The floating ready-made launcher is a later milestone; the shell reserves its keyboard shortcut and
dock position.

## 5. Layout strategy (1920x1080, no page scroll)

```
+--------------------------------------------------------------------------------------+
| strip: NIFTY  BANKNIFTY  VIX  GIFT  [+]     market open 03:12 left   kill switch: off |
+----+---------------------------------------------------+-----------------------------+
|rail| MAIN CHART (index switch, interval, prev H/L/C,   | MOVERS                      |
|    | sigma lines)                                      | [Treemap | Leaders/Laggards]|
|    |                                                   | tile size = weight          |
|    |                                                   | colour = % move, label = pts|
|    |                                                   | breadth + residual footer   |
|    +-------------------------+-------------------------+-----------------------------+
|    | SIGMA: bell + histogram | OPTIONS: straddle, PCR, | GLOBAL board  |  EVENTS     |
|    | levels table, z-score   | max pain, OI build-up   | (yfinance)    |  today/week |
|    | hist | IV toggle        | expiry countdown        |               |             |
+----+-------------------------+-------------------------+---------------+-------------+
| bottom deck (collapsed: total P&L | open positions | working orders | alerts badge)   |
+--------------------------------------------------------------------------------------+
```

- Hierarchy: chart and movers are the primary pair (largest, top). Sigma and options are the
  secondary row; global and events the tertiary column. Returns table lives as a compact row under
  the strip's index tiles on hover and as a sigma-panel tab (1D, 1W, 1M, 3M, 1Y, custom).
- Panels are separated by 1px hairlines and spacing, not cards. No nested containers.
- MacBook (1440x900): same grid, the bottom row becomes tabs (Sigma / Options / Global / Events).
- Phone (390): stacked; strip, chart, movers list (leaders/laggards), deck. No sigma/options detail.

## 6. Key states

- **Loading:** skeleton blocks shaped like the final content (tiles, axis, rows); never spinners
  over content.
- **Live:** numbers update in place; a change briefly tints the background of the changed cell
  (150 ms, off under reduced motion).
- **Stale:** value greyed with its age ("42 s old", "as of 15:30"); panel header shows the source.
  Off-hours: a quiet "Market closed, showing 15:30 close" line, not an error.
- **Source down:** panel keeps the last value marked stale; with no value, a one-line reason and a
  retry, rest of page unaffected.
- **Empty:** calendar with no events today shows the next event date; movers with no weights says
  to refresh index baselines in Settings (link).
- **Error input:** custom returns range invalid shows inline message under the field.

## 7. Interaction model

- Index switch (NIFTY / BANKNIFTY) drives chart, movers, sigma and options together; kept in the URL.
- Keyboard: `1` NIFTY, `2` BANKNIFTY, `I` interval cycle, `T` treemap / leaders toggle, `S` sigma
  hist / IV toggle, `D` deck toggle, `Ctrl+K` palette, `L` reserved for the launcher.
- Hover a treemap tile: symbol, weight, % move, points, sector. Click: opens that stock's chart in
  the main chart (back to index with `Esc`).
- Leaders/Laggards tab: two ranked lists (top 10 adding points, top 10 taking points) with points
  bars, plus sector totals.
- Sigma: hover a band shows its price range and points; today's position marked on the bell with
  its z-score.
- Strip `+`: search any index, adds it for the session; `x` removes.
- Deck: click a tab to expand; drag to resize; remembers height locally.

## 8. Content requirements

- Labels in trader language: "pts", "lots", "Max pain", "PCR", "Straddle", "±1σ".
- Every number formatted: Indian digit grouping for rupees, 2 decimals for prices, sign always shown
  on changes, tabular numerals.
- Microcopy: "Market closed, showing 15:30 close"; "Kite prices delayed, 12 s old"; "No events today,
  next: RBI policy on 5 Feb"; "Index weights 2 days old, refresh in Settings".

## 9. Recommended references (impeccable)

spatial-design (dense grid), interaction-design (keyboard model), color-and-contrast (two themes,
data palette), motion-design (live-change tints only), plus the `dataviz` skill for the heatmap scale,
bell curve and chart colours.

## 10. Open questions

- GIFT Nifty: no Kite or yfinance symbol confirmed yet; show it only if a reliable source exists,
  otherwise leave the slot for any pinned index.
- Treemap library: lightweight-charts has no treemap. Use d3-hierarchy (layout only, ~10 KB) and
  render with plain SVG/divs, rather than a heavy chart library.

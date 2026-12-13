# Options page and strategy launcher: design brief (13 Dec 2026)

Status: draft for owner approval. Follows the Market page brief (same tokens, both themes, dense,
one screen on the big monitor, phone works).

## Who and when
Owner on the big monitor during market hours, deciding what to sell or hedge, then launching a
ready-made strategy with its stops. Glances at it on the MacBook and phone to check a running trade.

## Page layout (one screen at 1920)

| Area | What it shows |
| --- | --- |
| Header row | Underlying (NIFTY, BANK NIFTY, FINNIFTY, SENSEX), expiry chips with days left, spot, ATM IV, ATM straddle and expected move (±pts, ±%), PCR, max pain, time to expiry |
| Option chain (centre, main) | Calls left, strike centre, puts right. Per side: OI with an in-cell bar, OI change today (green/red), volume, IV, LTP with % change, delta. Bid/ask on hover. ATM row pinned and highlighted, spot line between strikes, ITM side shaded. Strike range ±10 by default, adjustable. Column set switch: Basic / Greeks (delta, gamma, theta, vega) / OI. Click a price to add the leg (buy or sell) to the builder |
| OI by strike (right top) | Horizontal bars, call OI vs put OI per strike, with today's change as a lighter overlay. Max pain and spot marked. Biggest call wall and put wall labelled |
| IV smile (right middle) | IV by strike for calls and puts, ATM marked. Optional compare with the next expiry |
| Builder and payoff (right bottom, or bottom when legs exist) | Legs picked from the chain, or a ready-made structure. Payoff at expiry and today (T+0), breakevens, max profit, max loss, net premium, net Greeks, margin. σ bands (±1σ, ±2σ from ATM IV) drawn on the payoff chart |

Phone: header figures, then the chain with only LTP, OI, OI change and IV per side, swiped by
strike; charts below.

## Strategy launcher (floating, from any page)

- Opens with `L`, from the chain ("Launch this" on the builder), from the chart or from the deck.
  Draggable, stays open across pages.
- Pick structure: iron condor, short strangle with wings, credit spreads, long straddle/strangle,
  Nifty trend. Underlying, expiry, lots, distance by strikes or delta.
- **Stops follow the strategy family, using the rules the protection compiler already supports**
  (`backend/options/strategy/compiler.py`):
  - Neutral short premium (condor, strangle): lower index boundary and upper index boundary
    (both sides), combined premium stop and combined premium target, basket MTM stop and target.
  - Long volatility (straddle, strangle bought): combined premium stop and target, MTM stop and target.
  - Directional and spreads: MTM stop and target (and an index level where it applies).
  - Defaults are prefilled from the structure (for example ±1σ boundaries, 2× credit premium stop);
    every value is editable and shown in both points and rupees.
- Preview (existing `POST /api/options/ready-made/preview`): exact contracts, premium, payoff,
  breakevens, margin, warnings. **Max loss in rupees in large type above Launch.**
- Tag is required: plan or intuition. Journal groups results by tag.
- Launch goes through the governed path (proposal, admission, execution), so protection, the kill
  switch, the Kite position cap and the daily reconcile all apply. Launch asks for a typed confirm
  for real money.

## Bottom deck follow-up
The Strategies tab shows every active rule of a run, not only the MTM stop: index boundaries
(points away on each side), combined premium stop and target (points away), MTM stop and target
(rupees away).

## Backend pieces
1. The chain gets OI change today, volume, LTP change % and bid/ask. These come from the existing
   batched quotes in `backend/market/sources/kite_source.py` (no extra Kite rate).
2. IV by strike for the next expiry (for the smile comparison): read from the same chain service.
3. Ready-made preview and launch accept the family's protection preferences
   (`StrategyProtectionPreferences`) instead of only `stop_inr` and `target_inr`, and return the
   compiled rules.
4. Hosted ready-made launch from the UI with the owner's confirmation, storing the plan/intuition tag.

## Order of work
1. Options page (chain, OI chart, IV smile, builder): it is read-only, so it is safe to ship any day.
2. Launcher and backend pieces 3-4: built now, released only after Monday's real-money tests pass.
3. Deck follow-up for all rule kinds, together with the launcher.

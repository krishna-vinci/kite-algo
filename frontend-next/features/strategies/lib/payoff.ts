/**
 * Payoff at expiry for a set of option legs, from the legs the strategy holds.
 * Each leg is read as strike + CE/PE from its symbol and priced at its average entry price.
 */

import type { StrategyHolding } from "@/lib/owner/strategies-v2";

export type OptionLeg = { strike: number; kind: "CE" | "PE"; quantity: number; entry: number };

export type Payoff = {
  /** Profit or loss at expiry at each strike, plus the two ends of the chart. Straight lines join them. */
  points: { x: number; y: number }[];
  breakevens: number[];
  /** Null when the legs have no limit on that side. */
  maxProfit: number | null;
  maxLoss: number | null;
  lo: number;
  hi: number;
};

/** NIFTY26D2225800CE and NIFTY26DEC26000CE both end in a five-digit strike and CE or PE. */
export function parseOptionLeg(holding: Pick<StrategyHolding, "symbol" | "quantity" | "average_price">): OptionLeg | null {
  const match = holding.symbol.match(/(\d{5})(CE|PE)$/);
  if (!match || holding.average_price == null || holding.quantity === 0) return null;
  return { strike: Number(match[1]), kind: match[2] as "CE" | "PE", quantity: holding.quantity, entry: holding.average_price };
}

function payoffAt(legs: OptionLeg[], spot: number): number {
  return legs.reduce((sum, leg) => {
    const intrinsic = leg.kind === "CE" ? Math.max(spot - leg.strike, 0) : Math.max(leg.strike - spot, 0);
    return sum + leg.quantity * (intrinsic - leg.entry);
  }, 0);
}

export function buildPayoff(holdings: StrategyHolding[], spot: number | null): Payoff | null {
  const legs = holdings.map(parseOptionLeg);
  if (legs.length === 0 || legs.some((leg) => leg == null)) return null;
  const all = legs as OptionLeg[];
  const strikes = [...new Set(all.map((leg) => leg.strike))].sort((a, b) => a - b);
  const first = strikes[0];
  const last = strikes[strikes.length - 1];
  const pad = Math.max((last - first) * 0.4, first * 0.01, 100);
  let lo = first - pad;
  let hi = last + pad;
  if (spot != null) {
    lo = Math.min(lo, spot - pad / 2);
    hi = Math.max(hi, spot + pad / 2);
  }
  const xs = [lo, ...strikes, hi];
  const points = xs.map((x) => ({ x, y: payoffAt(all, x) }));

  const breakevens: number[] = [];
  for (let i = 1; i < points.length; i += 1) {
    const a = points[i - 1];
    const b = points[i];
    if (a.y === 0) breakevens.push(a.x);
    else if (a.y * b.y < 0) breakevens.push(a.x + ((0 - a.y) * (b.x - a.x)) / (b.y - a.y));
  }
  if (points[points.length - 1].y === 0) breakevens.push(points[points.length - 1].x);

  const callSlope = all.filter((leg) => leg.kind === "CE").reduce((sum, leg) => sum + leg.quantity, 0);
  const putSlope = all.filter((leg) => leg.kind === "PE").reduce((sum, leg) => sum + leg.quantity, 0);
  const ys = points.map((point) => point.y);
  return {
    points,
    breakevens: [...new Set(breakevens.map((value) => Math.round(value * 10) / 10))],
    maxProfit: callSlope > 0 || putSlope > 0 ? null : Math.max(...ys),
    maxLoss: callSlope < 0 || putSlope < 0 ? null : Math.min(...ys),
    lo,
    hi,
  };
}

import { todayPayoff } from "@/features/options/lib/black-scholes";
import { totalPayoff, type PayoffLeg } from "@/features/options/lib/payoff";

export type Band = { k: 1 | 2; low: number; high: number };

export type PayoffView = {
  xMin: number;
  xMax: number;
  yMin: number;
  yMax: number;
  expiry: { x: number; y: number }[];
  today: { x: number; y: number }[];
  bands: Band[];
};

/** Net money in for the legs: sold premium counts as credit, bought premium as debit. Positive is a credit. */
export function netPremium(legs: PayoffLeg[]): number {
  return legs.reduce((sum, leg) => sum + (leg.side === "SELL" ? 1 : -1) * leg.premium * leg.lots * leg.lotSize, 0);
}

/** ±1σ and ±2σ price bands around the spot, `sigma` in points. Empty when it is not known. */
export function sigmaBands(spot: number | null, sigma: number | null): Band[] {
  if (spot == null || sigma == null || !(sigma > 0)) return [];
  return [
    { k: 2, low: spot - 2 * sigma, high: spot + 2 * sigma },
    { k: 1, low: spot - sigma, high: spot + sigma },
  ];
}

/**
 * Sampled curves for the chart: P&L at expiry and the approximate P&L today (Black-Scholes, each leg at its
 * own implied volatility). The price axis spans the strikes and the 2.5σ range around the spot.
 */
export function buildPayoffView(
  legs: PayoffLeg[],
  opts: { spot: number | null; sigma: number | null; years: number; fallbackVol: number; samples?: number; include?: number[] },
): PayoffView | null {
  if (legs.length === 0) return null;
  const marks = [...legs.map((leg) => leg.strike), ...(opts.spot != null ? [opts.spot] : [])];
  const reach = opts.sigma != null && opts.sigma > 0 ? 2.5 * opts.sigma : (Math.max(...marks) - Math.min(...marks)) * 0.6 + Math.max(...marks) * 0.02;
  const centre = opts.spot ?? marks.reduce((a, b) => a + b, 0) / marks.length;
  const extra = (opts.include ?? []).filter((v) => Number.isFinite(v) && v > 0);
  const xMin = Math.max(1, Math.min(Math.min(...marks, ...extra) - reach * 0.2, centre - reach));
  const xMax = Math.max(Math.max(...marks, ...extra) + reach * 0.2, centre + reach);
  const n = opts.samples ?? 120;
  const xs = Array.from({ length: n + 1 }, (_, i) => xMin + ((xMax - xMin) * i) / n);
  const expiry = xs.map((x) => ({ x, y: totalPayoff(legs, x) }));
  const today = xs.map((x) => ({ x, y: todayPayoff(legs, x, opts.years, opts.fallbackVol) }));
  const ys = [...expiry, ...today].map((p) => p.y).concat(0);
  const lo = Math.min(...ys);
  const hi = Math.max(...ys);
  const pad = Math.max((hi - lo) * 0.08, 1);
  return { xMin, xMax, yMin: lo - pad, yMax: hi + pad, expiry, today, bands: sigmaBands(opts.spot, opts.sigma) };
}

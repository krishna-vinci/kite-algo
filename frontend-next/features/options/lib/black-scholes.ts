import type { PayoffLeg } from "@/features/options/lib/payoff";

/** Assumed annual risk-free rate for the today curve. */
export const RISK_FREE_RATE = 0.07;

/** Standard normal CDF (Abramowitz and Stegun 26.2.17, error below 1e-7). */
export function normalCdf(x: number): number {
  const t = 1 / (1 + 0.2316419 * Math.abs(x));
  const d = 0.3989422804014327 * Math.exp((-x * x) / 2);
  const p = d * t * (0.31938153 + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))));
  return x >= 0 ? 1 - p : p;
}

/** Black-Scholes price of a European option. `years` and `vol` are annual figures (vol as a decimal). */
export function blackScholes(type: "CE" | "PE", spot: number, strike: number, years: number, vol: number, rate = RISK_FREE_RATE): number {
  if (spot <= 0 || strike <= 0) return 0;
  const intrinsic = type === "CE" ? Math.max(spot - strike, 0) : Math.max(strike - spot, 0);
  if (years <= 0 || vol <= 0) return intrinsic;
  const root = vol * Math.sqrt(years);
  const d1 = (Math.log(spot / strike) + (rate + (vol * vol) / 2) * years) / root;
  const d2 = d1 - root;
  const discounted = strike * Math.exp(-rate * years);
  return type === "CE" ? spot * normalCdf(d1) - discounted * normalCdf(d2) : discounted * normalCdf(-d2) - spot * normalCdf(-d1);
}

/**
 * P&L of the legs if the price were `spot` right now, each leg valued by Black-Scholes with its own
 * implied volatility (or `fallbackVol`). An approximation: no dividends, flat volatility.
 */
export function todayPayoff(legs: PayoffLeg[], spot: number, years: number, fallbackVol: number): number {
  return legs.reduce((total, leg) => {
    const value = blackScholes(leg.optionType, spot, leg.strike, years, leg.iv && leg.iv > 0 ? leg.iv : fallbackVol);
    const perUnit = leg.side === "BUY" ? value - leg.premium : leg.premium - value;
    return total + perUnit * leg.lots * leg.lotSize;
  }, 0);
}

/** Years to 15:30 IST on the expiry day, floored so the model never divides by zero. */
export function yearsToExpiry(expiry: string, now: Date): number {
  const ms = Date.parse(`${expiry}T15:30:00+05:30`) - now.getTime();
  return Math.max(ms, 0) / (365 * 86_400_000);
}

/** One-standard-deviation move in points over the time left: spot * iv * sqrt(years). */
export function sigmaPoints(spot: number, iv: number, years: number): number {
  return spot * iv * Math.sqrt(Math.max(years, 0));
}

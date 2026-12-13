import { describe, expect, it } from "vitest";

import { blackScholes, normalCdf, sigmaPoints, todayPayoff, yearsToExpiry } from "@/features/options/lib/black-scholes";
import { totalPayoff, type PayoffLeg } from "@/features/options/lib/payoff";

const leg = (over: Partial<PayoffLeg>): PayoffLeg => ({ id: "l", optionType: "CE", side: "BUY", strike: 100, premium: 10, lots: 1, lotSize: 1, ...over });

describe("Black-Scholes", () => {
  it("prices the textbook case (S 100, K 100, 1 year, 20% vol, 5% rate)", () => {
    expect(blackScholes("CE", 100, 100, 1, 0.2, 0.05)).toBeCloseTo(10.4506, 3);
    expect(blackScholes("PE", 100, 100, 1, 0.2, 0.05)).toBeCloseTo(5.5735, 3);
  });

  it("obeys put-call parity", () => {
    const c = blackScholes("CE", 120, 100, 0.5, 0.3, 0.07);
    const p = blackScholes("PE", 120, 100, 0.5, 0.3, 0.07);
    expect(c - p).toBeCloseTo(120 - 100 * Math.exp(-0.07 * 0.5), 6);
  });

  it("is intrinsic value at expiry", () => {
    expect(blackScholes("CE", 110, 100, 0, 0.2)).toBe(10);
    expect(blackScholes("PE", 110, 100, 0, 0.2)).toBe(0);
  });

  it("has a sane normal CDF", () => {
    expect(normalCdf(0)).toBeCloseTo(0.5, 6);
    expect(normalCdf(1.96)).toBeCloseTo(0.975, 3);
    expect(normalCdf(-1.96)).toBeCloseTo(0.025, 3);
  });
});

describe("today curve", () => {
  const legs = [leg({ optionType: "CE", side: "SELL", strike: 100, premium: 10, lots: 2, lotSize: 50 }), leg({ id: "p", optionType: "PE", side: "BUY", strike: 95, premium: 4, lots: 1, lotSize: 50, iv: 0.25 })];

  it("equals the expiry payoff when no time is left", () => {
    for (const spot of [80, 95, 100, 120]) expect(todayPayoff(legs, spot, 0, 0.2)).toBeCloseTo(totalPayoff(legs, spot), 6);
  });

  it("values a sold call at a fixed case: 1 year, 20% vol, spot at the strike", () => {
    // d1 = 0.45, d2 = 0.25 at a 7% rate gives a call worth 11.5415, so a call sold at 10 is 1.5415 under water.
    const one = [leg({ side: "SELL", strike: 100, premium: 10, lots: 1, lotSize: 1 })];
    expect(todayPayoff(one, 100, 1, 0.2)).toBeCloseTo(10 - blackScholes("CE", 100, 100, 1, 0.2), 8);
    expect(todayPayoff(one, 100, 1, 0.2)).toBeCloseTo(-1.5415, 3);
  });

  it("uses each leg's own volatility and falls back for the rest", () => {
    const withIv = [leg({ iv: 0.4 })];
    const without = [leg({})];
    expect(todayPayoff(withIv, 100, 0.25, 0.1)).toBeGreaterThan(todayPayoff(without, 100, 0.25, 0.1));
  });
});

describe("sigma and time", () => {
  it("scales the move with the square root of time", () => {
    expect(sigmaPoints(25000, 0.16, 1)).toBeCloseTo(4000, 6);
    expect(sigmaPoints(25000, 0.16, 0.25)).toBeCloseTo(2000, 6);
    expect(sigmaPoints(25000, 0.16, -1)).toBe(0);
  });

  it("counts years to 15:30 IST on the expiry day and never goes negative", () => {
    const now = new Date("2026-12-14T06:00:00Z");
    expect(yearsToExpiry("2026-12-17", now)).toBeCloseTo((3 * 86400 + 4 * 3600) / (365 * 86400), 8);
    expect(yearsToExpiry("2026-12-01", now)).toBe(0);
  });
});

import { describe, expect, it } from "vitest";

import { buildPayoffView, netPremium, sigmaBands } from "@/features/options/lib/payoff-view";
import type { PayoffLeg } from "@/features/options/lib/payoff";
import { ivPercent, smileGeometry } from "@/features/options/lib/iv-smile";

const leg = (over: Partial<PayoffLeg>): PayoffLeg => ({ id: "l", optionType: "CE", side: "BUY", strike: 25900, premium: 100, lots: 1, lotSize: 75, ...over });

describe("builder maths", () => {
  it("nets sold premium as credit and bought premium as debit", () => {
    expect(netPremium([leg({ side: "SELL", premium: 150 }), leg({ side: "BUY", optionType: "PE", premium: 100 })])).toBe((150 - 100) * 75);
    expect(netPremium([leg({ side: "BUY" })])).toBe(-7500);
  });

  it("draws ±1σ and ±2σ around the spot, or nothing without a volatility", () => {
    const bands = sigmaBands(25900, 200);
    expect(bands.map((b) => [b.k, b.low, b.high])).toEqual([[2, 25500, 26300], [1, 25700, 26100]]);
    expect(sigmaBands(25900, null)).toEqual([]);
    expect(sigmaBands(null, 200)).toEqual([]);
  });

  it("samples both curves over a range that holds the strikes and the 2.5σ reach", () => {
    const view = buildPayoffView([leg({})], { spot: 25900, sigma: 200, years: 0.01, fallbackVol: 0.15, samples: 10 })!;
    expect(view.expiry).toHaveLength(11);
    expect(view.today).toHaveLength(11);
    expect(view.xMin).toBeLessThanOrEqual(25400);
    expect(view.xMax).toBeGreaterThanOrEqual(26400);
    expect(view.yMin).toBeLessThan(0);
    expect(buildPayoffView([], { spot: 1, sigma: 1, years: 0, fallbackVol: 0.1 })).toBeNull();
  });
});

describe("smile geometry", () => {
  it("turns decimal IVs into percent and ignores empty points", () => {
    expect(ivPercent(0.14)).toBeCloseTo(14);
    expect(ivPercent(14)).toBe(14);
    expect(ivPercent(null)).toBeNull();
    const geo = smileGeometry([{ expiry: "2026-12-17", atm_strike: 25900, atm_iv: 0.15, available: true, strikes: [{ strike: 25800, ce_iv: 0.16, pe_iv: null }, { strike: 25900, ce_iv: 0.15, pe_iv: 0.15 }] }])!;
    expect(geo.lines.map((l) => [l.side, l.points.length])).toEqual([["ce", 2], ["pe", 1]]);
    expect(geo.xMin).toBe(25800);
    expect(smileGeometry([{ expiry: "x", atm_strike: null, atm_iv: null, strikes: [] }])).toBeNull();
  });
});

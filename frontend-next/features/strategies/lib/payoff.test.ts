import { describe, expect, it } from "vitest";

import { buildPayoff, parseOptionLeg } from "@/features/strategies/lib/payoff";
import { leg, strategyRowV2 } from "@/tests/strategy-v2";

describe("payoff at expiry", () => {
  it("reads strike and kind from weekly and monthly symbols", () => {
    expect(parseOptionLeg(leg({ symbol: "NIFTY26D2225800CE" }))).toMatchObject({ strike: 25800, kind: "CE" });
    expect(parseOptionLeg(leg({ symbol: "NIFTY26DEC25500PE" }))).toMatchObject({ strike: 25500, kind: "PE" });
    expect(parseOptionLeg(leg({ symbol: "NIFTYBEES" }))).toBeNull();
    expect(parseOptionLeg(leg({ average_price: null }))).toBeNull();
  });

  it("works out the iron condor: capped profit and loss, two break-evens", () => {
    const payoff = buildPayoff(strategyRowV2().holdings, 25778);
    expect(payoff).not.toBeNull();
    // Credit (21.40 + 24.60 - 9.10 - 14.30) x 65 is the most it can make.
    expect(payoff?.maxProfit).toBeCloseTo((21.4 + 24.6 - 9.1 - 14.3) * 65, 4);
    // The wings are 100 wide, so the most it can lose is (100 - credit) x 65.
    expect(payoff?.maxLoss).toBeCloseTo(-(100 - (21.4 + 24.6 - 9.1 - 14.3)) * 65, 4);
    expect(payoff?.breakevens).toHaveLength(2);
    expect(payoff?.lo).toBeLessThan(25500);
    expect(payoff?.hi).toBeGreaterThan(26100);
  });

  it("says there is no fixed limit for a bought call", () => {
    const payoff = buildPayoff([leg({ symbol: "NIFTY26D2226000CE", quantity: 65, average_price: 40 })], null);
    expect(payoff?.maxProfit).toBeNull();
    expect(payoff?.maxLoss).toBeCloseTo(-40 * 65, 4);
  });

  it("draws nothing when a leg is a share or has no entry price", () => {
    expect(buildPayoff([leg(), leg({ symbol: "NIFTYBEES" })], null)).toBeNull();
    expect(buildPayoff([], null)).toBeNull();
  });
});

import { describe, expect, it } from "vitest";

import { applyPick, contractKey } from "@/features/options/lib/legs";
import type { PayoffLeg } from "@/features/options/lib/payoff";

const leg = (over: Partial<PayoffLeg> = {}): PayoffLeg => ({ id: "a", optionType: "CE", side: "BUY", strike: 25900, premium: 130, lots: 1, lotSize: 75, ...over });

describe("B and S on the chain", () => {
  it("adds a new contract as one lot", () => {
    expect(applyPick([], leg({ side: "SELL" }))).toEqual([leg({ side: "SELL", lots: 1 })]);
    expect(applyPick([leg()], leg({ optionType: "PE", id: "b" }))).toHaveLength(2);
    expect(applyPick([leg()], leg({ strike: 26000, id: "c" }))).toHaveLength(2);
  });

  it("adds a lot when B is pressed on a bought leg", () => {
    const [bought] = applyPick([leg({ lots: 1 })], leg({ id: "x", premium: 999 }));
    expect(bought).toMatchObject({ side: "BUY", lots: 2, premium: 130, id: "a" });
  });

  it("nets S against a bought leg, down to nothing and then to a sold leg", () => {
    const sell = leg({ side: "SELL", id: "s" });
    const two = [leg({ lots: 2 })];
    const one = applyPick(two, sell);
    expect(one).toEqual([leg({ lots: 1 })]);
    expect(applyPick(one, sell)).toEqual([]);
    expect(applyPick(applyPick(one, sell), sell)).toEqual([leg({ side: "SELL", lots: 1, id: "s" })]);
  });

  it("flips a sold leg back with B and adds lots with S", () => {
    const sold = [leg({ side: "SELL", lots: 2 })];
    expect(applyPick(sold, leg({ side: "SELL" }))[0]).toMatchObject({ side: "SELL", lots: 3 });
    expect(applyPick(sold, leg({ side: "BUY" }))[0]).toMatchObject({ side: "SELL", lots: 1 });
  });

  it("names a contract by strike and type", () => {
    expect(contractKey(25900, "ce")).toBe("25900:CE");
    expect(contractKey(25900, "PE")).toBe("25900:PE");
  });
});

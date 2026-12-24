import { describe, expect, it } from "vitest";

import { legRows, outcomeParts, runNet } from "@/features/ideas/lib/run";
import { trade } from "@/tests/journal-trade";

describe("run drawer model", () => {
  it("builds a leg from its opening and closing fills", () => {
    const base = trade();
    const closing = { ...base.legs[0].fills[0], trade_id: "t9", side: "SELL", price: 46.2, at: "2026-12-16T05:18:00Z" };
    const rows = legRows({ legs: [{ ...base.legs[0], fills: [...base.legs[0].fills, closing] }, base.legs[1]] });
    expect(rows).toHaveLength(2);
    expect(rows[0]).toMatchObject({ side: "Bought", quantity: 65, entry: 41.2, exit: 46.2 });
    expect(rows[0].pnl).toBeCloseTo(5 * 65, 4);
    expect(rows[1]).toMatchObject({ side: "Sold", exit: null, pnl: null });
  });

  it("has an outcome only for a closed run", () => {
    expect(outcomeParts(trade())?.reason).toBe("Target");
    expect(outcomeParts(trade({ status: "open", exit: null }))).toBeNull();
  });

  it("uses the mark for an open run and net for a closed one", () => {
    expect(runNet(trade())).toBe(trade().pnl.net);
    expect(runNet(trade({ status: "open", pnl: { ...trade().pnl, gross: 208, net: null } }))).toBe(208);
  });
});

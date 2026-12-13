import { describe, expect, it } from "vitest";

import { heatCapFor, parseMoversPeriod, rankMovers, sectorTotals, topSector } from "@/features/market/lib/movers";
import type { MoverStock } from "@/features/market/types";

function stock(symbol: string, points: number | null): MoverStock {
  return { symbol, sector: "Banks", weight_pct: 5, ltp: 1, prev_close: 1, change_pct: 0, points };
}

describe("rankMovers", () => {
  it("splits into those adding and those taking points, biggest first", () => {
    const { leaders, laggards, maxAbs } = rankMovers(
      [stock("A", 4), stock("B", -9), stock("C", 7), stock("D", 0), stock("E", null), stock("F", -2)],
      2,
    );
    expect(leaders.map((s) => s.symbol)).toEqual(["C", "A"]);
    expect(laggards.map((s) => s.symbol)).toEqual(["B", "F"]);
    expect(maxAbs).toBe(9);
  });
});

describe("sectors", () => {
  const sectors = [
    { sector: "IT", weight_pct: 10, points: -12 },
    { sector: "Banks", weight_pct: 30, points: 61 },
    { sector: "Auto", weight_pct: 6, points: 0 },
  ];
  it("finds the sector with the largest move", () => {
    expect(topSector(sectors)?.sector).toBe("Banks");
    expect(topSector([{ sector: "X", weight_pct: 1, points: 0 }])).toBeNull();
  });
  it("orders sector totals by size of contribution", () => {
    expect(sectorTotals(sectors).map((s) => s.sector)).toEqual(["Banks", "IT", "Auto"]);
  });
});

describe("movers period", () => {
  it("parses the URL value and defaults to 1D", () => {
    expect(parseMoversPeriod("1M")).toBe("1M");
    expect(parseMoversPeriod("5Y")).toBe("1D");
    expect(parseMoversPeriod(null)).toBe("1D");
  });
  it("widens the colour scale for longer periods", () => {
    expect(heatCapFor("1D")).toBeLessThan(heatCapFor("1W"));
    expect(heatCapFor("1M")).toBeLessThan(heatCapFor("1Y"));
  });
});

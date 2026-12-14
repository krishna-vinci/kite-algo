import { describe, expect, it } from "vitest";

import { heatCapFor, heaviest, parseMoversPeriod, rankMovers, recomputeMovers, sectorTotals, topSector } from "@/features/market/lib/movers";
import type { MoverStock, MoversData } from "@/features/market/types";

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

describe("movers from ticks", () => {
  const row = (symbol: string, sector: string, weight: number, prev: number, ltp: number): MoverStock => ({
    symbol, sector, weight_pct: weight, ltp, prev_close: prev, change_pct: (ltp / prev - 1) * 100, points: 25000 * (weight / 100) * (ltp / prev - 1),
  });
  const data: MoversData = {
    index: "NIFTY 50", index_ltp: 25100, index_prev_close: 25000, index_change_points: 100, residual_points: 0,
    stocks: [row("HDFCBANK", "Banks", 10, 1000, 1010), row("ICICIBANK", "Banks", 8, 1000, 1000), row("INFY", "IT", 6, 1500, 1485), row("TCS", "IT", 4, 4000, 4000)],
    sectors: [], breadth: { advancers: 1, decliners: 1, unchanged: 2 },
  };

  it("applies the points rule: index prev close x weight x return", () => {
    const next = recomputeMovers(data, new Map([["HDFCBANK", 1030]]), 25200);
    const hdfc = next.stocks.find((s) => s.symbol === "HDFCBANK")!;
    expect(hdfc.change_pct).toBeCloseTo(3, 8);
    expect(hdfc.points).toBeCloseTo(25000 * 0.1 * 0.03, 8);
    expect(hdfc.ltp).toBe(1030);
  });

  it("leaves stocks without a tick as the server sent them", () => {
    const next = recomputeMovers(data, new Map([["HDFCBANK", 1030]]));
    expect(next.stocks.find((s) => s.symbol === "INFY")).toBe(data.stocks[2]);
  });

  it("recomputes breadth, sector totals and the residual from the new prices and the live index", () => {
    const next = recomputeMovers(data, new Map([["ICICIBANK", 990], ["TCS", 4040]]), 25150);
    expect(next.breadth).toEqual({ advancers: 2, decliners: 2, unchanged: 0 });
    const banks = next.sectors.find((s) => s.sector === "Banks")!;
    expect(banks.weight_pct).toBe(18);
    expect(banks.points).toBeCloseTo(25000 * 0.1 * 0.01 + 25000 * 0.08 * -0.01, 8);
    expect(next.index_change_points).toBe(150);
    const total = next.stocks.reduce((sum, s) => sum + (s.points ?? 0), 0);
    expect(next.residual_points).toBeCloseTo(150 - total, 8);
  });

  it("returns the data itself when nothing has ticked", () => {
    expect(recomputeMovers(data, new Map())).toBe(data);
  });

  it("subscribes to the heaviest stocks first", () => {
    expect(heaviest(data.stocks, 2).map((s) => s.symbol)).toEqual(["HDFCBANK", "ICICIBANK"]);
    expect(heaviest(data.stocks, 0)).toEqual([]);
    expect(heaviest([{ ...data.stocks[0], weight_pct: null }], 5)).toEqual([]);
  });
});

import { describe, expect, it } from "vitest";

import { labelFor, layoutTreemap } from "@/features/market/lib/treemap";
import type { MoverStock } from "@/features/market/types";

function stock(symbol: string, weight: number | null): MoverStock {
  return { symbol, sector: "Banks", weight_pct: weight, ltp: 100, prev_close: 99, change_pct: 1, points: 1 };
}

describe("layoutTreemap", () => {
  const stocks = [stock("HDFCBANK", 40), stock("ICICIBANK", 30), stock("SBIN", 20), stock("PNB", 10), stock("NOWEIGHT", null)];

  it("sizes tiles by weight and keeps them inside the box", () => {
    const tiles = layoutTreemap(stocks, 800, 400, 0);
    expect(tiles.map((t) => t.symbol).sort()).toEqual(["HDFCBANK", "ICICIBANK", "PNB", "SBIN"]);
    const area = (symbol: string) => {
      const t = tiles.find((tile) => tile.symbol === symbol)!;
      return t.w * t.h;
    };
    expect(area("HDFCBANK") / area("PNB")).toBeGreaterThan(3.5);
    expect(area("HDFCBANK") / area("PNB")).toBeLessThan(4.5);
    for (const t of tiles) {
      expect(t.x).toBeGreaterThanOrEqual(0);
      expect(t.y).toBeGreaterThanOrEqual(0);
      expect(t.x + t.w).toBeLessThanOrEqual(800);
      expect(t.y + t.h).toBeLessThanOrEqual(400);
    }
  });

  it("returns nothing for an empty or zero-size box", () => {
    expect(layoutTreemap([], 800, 400)).toEqual([]);
    expect(layoutTreemap(stocks, 0, 400)).toEqual([]);
    expect(layoutTreemap([stock("A", null)], 800, 400)).toEqual([]);
  });

  it("prints a label only where it fits", () => {
    expect(labelFor({ w: 120, h: 80 })).toBe("full");
    expect(labelFor({ w: 90, h: 48 })).toBe("points");
    expect(labelFor({ w: 50, h: 24 })).toBe("symbol");
    expect(labelFor({ w: 20, h: 20 })).toBeNull();
  });
});

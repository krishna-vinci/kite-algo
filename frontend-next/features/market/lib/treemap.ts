import { hierarchy, treemap, treemapSquarify } from "d3-hierarchy";

import type { MoverStock } from "@/features/market/types";

export type TileRect = { symbol: string; x: number; y: number; w: number; h: number; stock: MoverStock };

/**
 * Squarified treemap of an index's constituents: tile area = index weight.
 * d3-hierarchy only computes the rectangles; the page renders plain divs.
 * Stocks without a weight are left out (the footer's residual shows what the weights miss).
 */
export function layoutTreemap(stocks: MoverStock[], width: number, height: number, gap = 1): TileRect[] {
  if (width <= 0 || height <= 0) return [];
  const sized = stocks.filter((s) => s.weight_pct != null && s.weight_pct > 0);
  if (sized.length === 0) return [];
  const root = hierarchy<{ stock?: MoverStock; children?: { stock: MoverStock }[] }>({
    children: sized.map((stock) => ({ stock })),
  })
    .sum((d) => d.stock?.weight_pct ?? 0)
    .sort((a, b) => (b.value ?? 0) - (a.value ?? 0));
  treemap<{ stock?: MoverStock }>().tile(treemapSquarify).size([width, height]).paddingInner(gap).round(true)(root);
  return (root.leaves() as unknown as { x0: number; y0: number; x1: number; y1: number; data: { stock: MoverStock } }[]).map(
    (leaf) => ({
      symbol: leaf.data.stock.symbol,
      x: leaf.x0,
      y: leaf.y0,
      w: leaf.x1 - leaf.x0,
      h: leaf.y1 - leaf.y0,
      stock: leaf.data.stock,
    }),
  );
}

/**
 * Biggest label that still fits in a tile: symbol, points and % ("full"), symbol and points
 * ("points": the % is dropped before the points are ever cut), the symbol alone, or nothing.
 */
export function labelFor(tile: Pick<TileRect, "w" | "h">): "full" | "points" | "symbol" | null {
  if (tile.w >= 78 && tile.h >= 62) return "full";
  if (tile.w >= 66 && tile.h >= 44) return "points";
  if (tile.w >= 34 && tile.h >= 18) return "symbol";
  return null;
}

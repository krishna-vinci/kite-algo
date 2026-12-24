import type { MoverSector, MoverStock, MoversData, MoversPeriod } from "@/features/market/types";

export type RankedMovers = { leaders: MoverStock[]; laggards: MoverStock[]; maxAbs: number };

/** Top `n` adding points and top `n` taking points (zero and unknown are in neither list). */
export function rankMovers(stocks: MoverStock[], n = 10): RankedMovers {
  const known = stocks.filter((s) => s.points != null && Number.isFinite(s.points));
  const leaders = known
    .filter((s) => (s.points as number) > 0)
    .sort((a, b) => (b.points as number) - (a.points as number))
    .slice(0, n);
  const laggards = known
    .filter((s) => (s.points as number) < 0)
    .sort((a, b) => (a.points as number) - (b.points as number))
    .slice(0, n);
  const maxAbs = Math.max(0, ...leaders.map((s) => s.points as number), ...laggards.map((s) => -(s.points as number)));
  return { leaders, laggards, maxAbs };
}

/** Sector with the largest absolute contribution, or null when no sector has points. */
export function topSector(sectors: MoverSector[]): MoverSector | null {
  let best: MoverSector | null = null;
  for (const sector of sectors) {
    if (!Number.isFinite(sector.points)) continue;
    if (best == null || Math.abs(sector.points) > Math.abs(best.points)) best = sector;
  }
  return best && Math.abs(best.points) > 0 ? best : null;
}

/** Sectors by contribution, biggest mover first, for the sector totals list. */
export function sectorTotals(sectors: MoverSector[]): MoverSector[] {
  return [...sectors].sort((a, b) => Math.abs(b.points) - Math.abs(a.points));
}

export const MOVERS_PERIODS: MoversPeriod[] = ["1D", "1W", "1M", "1Y"];

export function parseMoversPeriod(value: string | null | undefined): MoversPeriod {
  return MOVERS_PERIODS.find((period) => period === value) ?? "1D";
}

/** Treemap colours saturate at this % move: longer periods move further. */
export function heatCapFor(period: MoversPeriod): number {
  return { "1D": 3, "1W": 5, "1M": 8, "1Y": 25 }[period];
}

/** The constituents worth a live subscription: the heaviest `count`, since they move the index most. */
export function heaviest(stocks: MoverStock[], count: number): MoverStock[] {
  return [...stocks].filter((s) => (s.weight_pct ?? 0) > 0).sort((a, b) => (b.weight_pct ?? 0) - (a.weight_pct ?? 0)).slice(0, Math.max(0, count));
}

/**
 * Today's movers with newer prices applied. Each stock with a price moves to `price / prev_close - 1`,
 * and adds `index_prev_close * weight * move` points (the same rule the server uses); stocks without a
 * price keep the server's figures. Breadth, sector totals and the residual follow. `indexLtp` is the
 * index's own newest price when known.
 */
export function recomputeMovers(data: MoversData, prices: ReadonlyMap<string, number>, indexLtp?: number | null): MoversData {
  if (prices.size === 0 && indexLtp == null) return data;
  const stocks = data.stocks.map((stock) => {
    const price = prices.get(stock.symbol);
    if (price == null || !stock.prev_close) return stock;
    const change_pct = (price / stock.prev_close - 1) * 100;
    const points = stock.weight_pct != null ? data.index_prev_close * (stock.weight_pct / 100) * (change_pct / 100) : null;
    return { ...stock, ltp: price, change_pct, points };
  });
  const sectors = new Map<string, MoverSector>();
  for (const stock of stocks) {
    const entry = sectors.get(stock.sector) ?? { sector: stock.sector, weight_pct: 0, points: 0 };
    entry.weight_pct += stock.weight_pct ?? 0;
    entry.points += stock.points ?? 0;
    sectors.set(stock.sector, entry);
  }
  const changes = stocks.map((s) => s.change_pct).filter((c): c is number => c != null);
  const index_ltp = indexLtp ?? data.index_ltp;
  const index_change_points = index_ltp - data.index_prev_close;
  const total = stocks.reduce((sum, s) => sum + (s.points ?? 0), 0);
  return {
    ...data,
    stocks,
    sectors: [...sectors.values()].sort((a, b) => b.weight_pct - a.weight_pct),
    breadth: {
      advancers: changes.filter((c) => c > 0).length,
      decliners: changes.filter((c) => c < 0).length,
      unchanged: changes.filter((c) => c === 0).length,
    },
    index_ltp,
    index_change_points,
    residual_points: index_change_points - total,
  };
}

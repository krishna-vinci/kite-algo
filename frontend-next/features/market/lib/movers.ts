import type { MoverSector, MoverStock, MoversPeriod } from "@/features/market/types";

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

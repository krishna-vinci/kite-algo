"use client";

import { points } from "@/features/market/lib/format";
import { rankMovers, sectorTotals } from "@/features/market/lib/movers";
import type { MoverStock, MoversData } from "@/features/market/types";
import { cn } from "@/lib/utils";

function Column({
  title,
  rows,
  max,
  tone,
  onSelect,
}: Readonly<{ title: string; rows: MoverStock[]; max: number; tone: "up" | "down"; onSelect: (symbol: string) => void }>) {
  return (
    <section aria-label={title} className="min-w-0">
      <h3 className="mb-1.5 text-xs text-muted-foreground">{title}</h3>
      {rows.length === 0 ? (
        <p className="text-[13px] text-muted-foreground">None right now.</p>
      ) : (
        <ol className="space-y-1">
          {rows.map((stock) => {
            const value = stock.points as number;
            return (
              <li key={stock.symbol}>
                <button
                  type="button"
                  onClick={() => onSelect(stock.symbol)}
                  className="grid w-full grid-cols-[minmax(0,92px)_minmax(0,1fr)_56px] items-center gap-2 rounded-sm py-0.5 text-left hover:bg-secondary/60"
                >
                  <span className="truncate text-[13px]">{stock.symbol}</span>
                  <span aria-hidden className="h-2 min-w-px">
                    <span
                      className={cn("block h-full rounded-sm", tone === "up" ? "bg-gain" : "bg-loss")}
                      style={{ width: `${max > 0 ? (Math.abs(value) / max) * 100 : 0}%` }}
                    />
                  </span>
                  <span className={cn("text-right text-[13px] tabular-nums", tone === "up" ? "text-gain" : "text-loss")}>
                    {points(value)}
                  </span>
                </button>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}

/** Top 10 adding points and top 10 taking points, with sector totals. */
export function LeadersLaggards({ movers, onSelect, showSectors }: Readonly<{ movers: MoversData; onSelect: (symbol: string) => void; showSectors: boolean }>) {
  const { leaders, laggards, maxAbs } = rankMovers(movers.stocks, 10);
  const sectors = sectorTotals(movers.sectors).filter((sector) => Math.abs(sector.points) >= 0.05);
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto">
      <div className="grid gap-x-6 gap-y-4 sm:grid-cols-2">
        <Column title="Adding points" rows={leaders} max={maxAbs} tone="up" onSelect={onSelect} />
        <Column title="Taking points" rows={laggards} max={maxAbs} tone="down" onSelect={onSelect} />
      </div>
      {showSectors && sectors.length > 0 ? (
        <section aria-label="Sector totals">
          <h3 className="mb-1.5 text-xs text-muted-foreground">By sector</h3>
          <ul className="grid grid-cols-2 gap-x-6 gap-y-0.5 text-[13px]">
            {sectors.slice(0, 8).map((sector) => (
              <li key={sector.sector} className="flex justify-between gap-2">
                <span className="truncate">{sector.sector}</span>
                <span className={cn("tabular-nums", sector.points > 0 ? "text-gain" : "text-loss")}>{points(sector.points)}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}

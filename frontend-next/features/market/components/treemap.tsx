"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { heatColor, type ThemeName } from "@/features/market/lib/heat-color";
import { percent, pts, share } from "@/features/market/lib/format";
import { labelFor, layoutTreemap, type TileRect } from "@/features/market/lib/treemap";
import type { MoverStock } from "@/features/market/types";
import { cn } from "@/lib/utils";

type TreemapProps = Readonly<{
  stocks: MoverStock[];
  theme: ThemeName;
  /** % move at which the colour is fully saturated. */
  heatCap: number;
  selected: string | null;
  onSelect: (symbol: string) => void;
}>;

function useSize() {
  const ref = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      setSize((current) => (current.w === Math.round(width) && current.h === Math.round(height) ? current : { w: Math.round(width), h: Math.round(height) }));
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return { ref, size };
}

function tileSummary(stock: MoverStock): string {
  return `${stock.symbol}, ${pts(stock.points)}, ${percent(stock.change_pct)}, weight ${share(stock.weight_pct)}, ${stock.sector}`;
}

/** Tile size is the stock's weight in the index, colour its % move, label the points it adds or takes. */
export function Treemap({ stocks, theme, heatCap, selected, onSelect }: TreemapProps) {
  const { ref, size } = useSize();
  const tiles = useMemo(() => layoutTreemap(stocks, size.w, size.h, 1), [stocks, size.w, size.h]);
  const [active, setActive] = useState<TileRect | null>(null);

  return (
    <div ref={ref} className="relative min-h-[260px] w-full flex-1" onMouseLeave={() => setActive(null)}>
      {tiles.map((tile) => {
        const heat = heatColor(tile.stock.change_pct, theme, heatCap);
        const label = labelFor(tile);
        return (
          <button
            key={tile.symbol}
            type="button"
            aria-label={tileSummary(tile.stock)}
            aria-pressed={selected === tile.symbol}
            onClick={() => onSelect(tile.symbol)}
            onMouseEnter={() => setActive(tile)}
            onFocus={() => setActive(tile)}
            onBlur={() => setActive(null)}
            className={cn(
              "absolute flex flex-col justify-between overflow-hidden p-1.5 text-left transition-[filter] hover:brightness-110 focus-visible:z-10",
              selected === tile.symbol && "z-10 ring-2 ring-foreground ring-inset",
            )}
            style={{ left: tile.x, top: tile.y, width: tile.w, height: tile.h, background: heat.background, color: heat.color }}
          >
            {label ? <span className="truncate text-xs leading-tight font-semibold">{tile.symbol}</span> : null}
            {label === "full" || label === "points" ? (
              <span className="flex flex-col leading-tight tabular-nums">
                <span className={cn("font-semibold whitespace-nowrap", label === "full" ? "text-[15px]" : "text-xs")}>{pts(tile.stock.points)}</span>
                {label === "full" ? (
                  <span className="text-[11px] whitespace-nowrap" style={{ color: heat.colorDim }}>
                    {percent(tile.stock.change_pct, 1)}
                  </span>
                ) : null}
              </span>
            ) : null}
          </button>
        );
      })}
      {active ? <Tooltip tile={active} width={size.w} /> : null}
    </div>
  );
}

function Tooltip({ tile, width }: Readonly<{ tile: TileRect; width: number }>) {
  const { stock } = tile;
  const flip = tile.x + tile.w / 2 > width / 2;
  return (
    <div
      aria-hidden
      className="pointer-events-none absolute z-20 w-44 rounded-md border bg-popover p-2.5 text-xs text-popover-foreground shadow-md"
      style={{
        top: Math.max(0, tile.y + 6),
        ...(flip ? { right: Math.max(0, width - tile.x + 4) } : { left: tile.x + tile.w + 4 }),
      }}
    >
      <div className="text-[13px] font-semibold">{stock.symbol}</div>
      <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 tabular-nums">
        <dt className="text-muted-foreground">Weight</dt>
        <dd className="text-right">{share(stock.weight_pct, 2)}</dd>
        <dt className="text-muted-foreground">Move</dt>
        <dd className="text-right">{percent(stock.change_pct)}</dd>
        <dt className="text-muted-foreground">Points</dt>
        <dd className="text-right">{pts(stock.points, 2)}</dd>
        <dt className="text-muted-foreground">Sector</dt>
        <dd className="text-right">{stock.sector}</dd>
      </dl>
    </div>
  );
}

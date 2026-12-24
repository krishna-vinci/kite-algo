import type { ReactNode } from "react";

import { modeWord } from "@/features/ideas/lib/model";
import { cn } from "@/lib/utils";

/** "Real" in orange or "Practice". Orange is for real money only. */
export function ModeTag({ mode }: Readonly<{ mode: string }>) {
  const live = mode === "live";
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center rounded-sm border px-1.5 py-px text-xs font-medium whitespace-nowrap",
        live ? "border-live-border bg-live-soft text-live" : "border-border text-muted-foreground",
      )}
    >
      {modeWord(mode)}
    </span>
  );
}

/** A grid cell that names itself when the row is stacked on a narrow screen. */
export function Cell({ label, className, children }: Readonly<{ label: string; className?: string; children: ReactNode }>) {
  return (
    <span className={cn("min-w-0", className)}>
      <span className="mr-1.5 text-xs text-dim @3xl:hidden">{label}</span>
      {children}
    </span>
  );
}

/** A small equity line, green above zero at the end and red below. No axes. */
export function Sparkline({ values, width = 84, height = 30, label = "Equity curve" }: Readonly<{ values: number[]; width?: number; height?: number; label?: string }>) {
  if (values.length < 2) return <span className="text-dim">–</span>;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const range = max - min || 1;
  const points = values.map((value, index) => [(index / (values.length - 1)) * width, 2 + (1 - (value - min) / range) * (height - 4)] as const);
  const line = points.map(([x, y], index) => `${index ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`).join("");
  const up = values[values.length - 1] >= 0;
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={label} className="block">
      <path d={`${line}L${width} ${height}L0 ${height}Z`} className={up ? "fill-gain/10" : "fill-loss/10"} />
      <path d={line} fill="none" strokeWidth={1.6} strokeLinejoin="round" className={up ? "stroke-gain" : "stroke-loss"} />
    </svg>
  );
}

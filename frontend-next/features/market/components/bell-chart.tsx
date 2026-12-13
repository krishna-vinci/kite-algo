"use client";

import { useState } from "react";

import { signed, sigmaZ, whole } from "@/features/market/lib/format";
import type { BellModel } from "@/features/market/lib/sigma";
import type { SigmaLevels } from "@/features/market/types";

const W = 300;
const H = 112;
const BASE = 100;
const TOP = 14;

type BellChartProps = Readonly<{
  bell: BellModel;
  /** Levels the readout describes when a band is hovered. */
  levels: SigmaLevels | null;
  horizonLabel: string;
  label: string;
}>;

type Band = "1sd" | "2sd";

/** Histogram of daily moves, the normal curve, ±1σ and ±2σ bands, and where today's move sits. */
export function BellChart({ bell, levels, horizonLabel, label }: BellChartProps) {
  const [band, setBand] = useState<Band | null>(null);
  const x = (value: number) => ((value - bell.min) / (bell.max - bell.min)) * W;
  const y = (density: number) => BASE - (density / bell.yMax) * (BASE - TOP);
  const curve = bell.curve.map((p, i) => `${i === 0 ? "M" : "L"}${x(p.x).toFixed(1)} ${y(p.y).toFixed(1)}`).join("");
  const band1 = [x(bell.mean - bell.std), x(bell.mean + bell.std)];
  const band2 = [x(bell.mean - 2 * bell.std), x(bell.mean + 2 * bell.std)];
  const todayX = x(bell.today);
  const labelRight = todayX < W * 0.65;

  const readout =
    band && levels
      ? `±${band === "1sd" ? 1 : 2}σ ${horizonLabel}: ${whole(levels[band].lower)} to ${whole(levels[band].upper)} (${signed(levels[band].lower_points, 0)} / ${signed(levels[band].upper_points, 0)} pts)`
      : null;

  return (
    <div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        preserveAspectRatio="xMidYMid meet"
        role="img"
        aria-label={label}
        className="block h-[150px] w-full"
        onMouseLeave={() => setBand(null)}>
        <rect
          x={band2[0]}
          y={0}
          width={band2[1] - band2[0]}
          height={BASE}
          style={{ fill: "var(--blue)", fillOpacity: band === "2sd" ? 0.18 : 0.08 }}
          onMouseEnter={() => setBand("2sd")}
        />
        <rect
          x={band1[0]}
          y={0}
          width={band1[1] - band1[0]}
          height={BASE}
          style={{ fill: "var(--blue)", fillOpacity: band === "1sd" ? 0.26 : 0.14 }}
          onMouseEnter={() => setBand("1sd")}
        />
        {bell.bars.map((bar) => (
          <rect
            key={bar.x0}
            x={x(bar.x0) + 0.5}
            y={y(bar.d)}
            width={Math.max(0.5, x(bar.x1) - x(bar.x0) - 1)}
            height={BASE - y(bar.d)}
            style={{ fill: "var(--dim)", fillOpacity: 0.55 }}
            pointerEvents="none"
          />
        ))}
        <path d={curve} fill="none" strokeWidth={1.5} style={{ stroke: "var(--blue)" }} pointerEvents="none" />
        <line x1={0} x2={W} y1={BASE} y2={BASE} strokeWidth={1} style={{ stroke: "var(--border)" }} pointerEvents="none" />
        <line x1={todayX} x2={todayX} y1={4} y2={BASE} strokeWidth={1.5} style={{ stroke: "var(--text)" }} pointerEvents="none" />
        <text
          x={labelRight ? todayX + 4 : todayX - 4}
          y={12}
          textAnchor={labelRight ? "start" : "end"}
          fontSize={10}
          style={{ fill: "var(--text)" }}
          pointerEvents="none"
        >
          today {sigmaZ(bell.z)}
        </text>
        <text x={2} y={H - 1} fontSize={8} style={{ fill: "var(--dim)" }} pointerEvents="none">
          {signed(bell.min, 1)}%
        </text>
        <text x={W - 2} y={H - 1} fontSize={8} textAnchor="end" style={{ fill: "var(--dim)" }} pointerEvents="none">
          {signed(bell.max, 1)}%
        </text>
      </svg>
      <p className="min-h-4 text-xs text-muted-foreground" aria-live="polite">
        {readout ?? `Hover a band for its range. Today's move is ${signed(bell.todayRaw)}%.`}
      </p>
    </div>
  );
}

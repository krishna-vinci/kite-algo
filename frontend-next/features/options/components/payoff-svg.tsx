"use client";

import { useId } from "react";

import { signedRupees } from "@/lib/format";
import { whole } from "@/features/market/lib/format";
import type { PayoffView } from "@/features/options/lib/payoff-view";

const L = 6;
const R = 6;
const T = 10;
const B = 20;

function compact(value: number): string {
  const abs = Math.abs(value);
  const sign = value < 0 ? "−" : "";
  if (abs >= 1e7) return `${sign}${(abs / 1e7).toFixed(1)}Cr`;
  if (abs >= 1e5) return `${sign}${(abs / 1e5).toFixed(1)}L`;
  if (abs >= 1e3) return `${sign}${(abs / 1e3).toFixed(0)}K`;
  return `${sign}${Math.round(abs)}`;
}

/** Profit and loss against the price: at expiry (solid), today (dashed), the σ bands, breakevens and the spot. */
export type IndexLevel = { x: number; label: string };

export function PayoffSvg({
  view,
  spot,
  breakevens,
  levels = [],
  width: W = 420,
  height: H = 210,
}: Readonly<{ view: PayoffView; spot: number | null; breakevens: number[]; /** Index exit levels, drawn as vertical lines. */ levels?: IndexLevel[]; width?: number; height?: number }>) {
  const id = useId();
  const x = (value: number) => L + ((value - view.xMin) / (view.xMax - view.xMin)) * (W - L - R);
  const y = (value: number) => H - B - ((value - view.yMin) / (view.yMax - view.yMin)) * (H - B - T);
  const zero = y(0);
  const line = (points: { x: number; y: number }[]) => points.map((p, i) => `${i === 0 ? "M" : "L"}${x(p.x).toFixed(1)} ${y(p.y).toFixed(1)}`).join("");
  const area = `${line(view.expiry)}L${x(view.xMax).toFixed(1)} ${zero.toFixed(1)}L${x(view.xMin).toFixed(1)} ${zero.toFixed(1)}Z`;
  const ticks = [view.xMin, (view.xMin + view.xMax) / 2, view.xMax];
  const end = view.expiry[view.expiry.length - 1].y;

  return (
    <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Profit and loss at expiry and today. At the right edge ${signedRupees(end)}.`} className="block">
      <defs>
        <clipPath id={`${id}-up`}>
          <rect x={0} y={0} width={W} height={Math.max(0, zero)} />
        </clipPath>
        <clipPath id={`${id}-down`}>
          <rect x={0} y={Math.max(0, zero)} width={W} height={H} />
        </clipPath>
      </defs>
      {view.bands.map((band) => (
        <g key={band.k}>
          <rect
            x={x(band.low)}
            y={T}
            width={Math.max(0, x(band.high) - x(band.low))}
            height={H - B - T}
            style={{ fill: "var(--blue)", fillOpacity: band.k === 1 ? 0.12 : 0.06 }}
          />
          <text x={x(band.high) - 2} y={T + 8} textAnchor="end" fontSize={8.5} style={{ fill: "var(--blue)" }}>
            {band.k === 1 ? "+1σ" : "+2σ"}
          </text>
        </g>
      ))}
      <path d={area} clipPath={`url(#${id}-up)`} style={{ fill: "var(--green)", fillOpacity: 0.16 }} />
      <path d={area} clipPath={`url(#${id}-down)`} style={{ fill: "var(--red)", fillOpacity: 0.16 }} />
      <line x1={L} x2={W - R} y1={zero} y2={zero} style={{ stroke: "var(--muted)" }} strokeWidth={0.8} />
      {levels
        .filter((level) => level.x >= view.xMin && level.x <= view.xMax)
        .map((level, i) => (
          <g key={`lv${i}`}>
            <line x1={x(level.x)} x2={x(level.x)} y1={T} y2={H - B} strokeWidth={1.2} strokeDasharray="5 3" style={{ stroke: "var(--red)" }} />
            <text x={x(level.x) + (x(level.x) > W / 2 ? -3 : 3)} y={T + 20} textAnchor={x(level.x) > W / 2 ? "end" : "start"} fontSize={9} style={{ fill: "var(--red)" }}>
              {level.label} {whole(level.x)}
            </text>
          </g>
        ))}
      {spot != null ? (
        <g>
          <line x1={x(spot)} x2={x(spot)} y1={T} y2={H - B} strokeDasharray="3 3" style={{ stroke: "var(--text)", strokeOpacity: 0.6 }} />
          <text x={x(spot) + 3} y={H - B - 4} fontSize={9} style={{ fill: "var(--text)" }}>
            Spot {whole(spot)}
          </text>
        </g>
      ) : null}
      <path d={line(view.today)} fill="none" strokeWidth={1.4} strokeDasharray="4 3" style={{ stroke: "var(--blue)" }} />
      <path d={line(view.expiry)} fill="none" strokeWidth={1.8} style={{ stroke: "var(--text)" }} />
      {breakevens
        .filter((b) => b >= view.xMin && b <= view.xMax)
        .map((b, i) => (
          <g key={`be${i}`}>
            <circle cx={x(b)} cy={zero} r={3} style={{ fill: "var(--bg)", stroke: "var(--text)" }} strokeWidth={1.2} />
            <text x={x(b)} y={zero - 6} textAnchor="middle" fontSize={9} style={{ fill: "var(--text)" }}>
              {whole(b)}
            </text>
          </g>
        ))}
      <text x={L + 2} y={T + 8} fontSize={9} style={{ fill: "var(--dim)" }}>
        {compact(view.yMax)}
      </text>
      <text x={L + 2} y={H - B - 3} fontSize={9} style={{ fill: "var(--dim)" }}>
        {compact(view.yMin)}
      </text>
      {ticks.map((tick, i) => (
        <text key={`t${i}`} x={x(tick)} y={H - 6} textAnchor={i === 0 ? "start" : i === 2 ? "end" : "middle"} fontSize={9} style={{ fill: "var(--dim)" }}>
          {whole(Math.round(tick))}
        </text>
      ))}
    </svg>
  );
}

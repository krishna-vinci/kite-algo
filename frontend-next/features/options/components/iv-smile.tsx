"use client";

import { share, shortDate, whole } from "@/features/market/lib/format";
import { ivPercent, smileGeometry } from "@/features/options/lib/iv-smile";
import type { IvSmile } from "@/lib/options/types";

const L = 34;
const R = 10;
const T = 12;
const B = 22;

/** Implied volatility by strike: calls in blue, puts in grey, the nearer expiry solid and the next one dashed. */
export function IvSmileChart({ smiles, width: W = 420, height: H = 170 }: Readonly<{ smiles: IvSmile[]; width?: number; height?: number }>) {
  const geo = smileGeometry(smiles);
  if (!geo) return <p className="text-[13px] text-muted-foreground">No implied volatility to draw for this expiry yet.</p>;
  const { lines, xMin, xMax, yMin, yMax } = geo;
  const x = (strike: number) => L + ((strike - xMin) / Math.max(xMax - xMin, 1)) * (W - L - R);
  const y = (iv: number) => H - B - ((iv - yMin) / Math.max(yMax - yMin, 0.01)) * (H - B - T);
  const first = smiles[0];
  const atm = first?.atm_strike ?? null;
  const atmIv = ivPercent(first?.atm_iv ?? null);
  const yTicks = [yMin, (yMin + yMax) / 2, yMax];
  const xTicks = [xMin, (xMin + xMax) / 2, xMax];
  const names = smiles.map((s) => s.expiry).join(" and ");

  return (
    <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Implied volatility by strike for ${names}. ${atmIv != null ? `At the money ${atmIv.toFixed(1)} percent.` : ""}`} className="block">
      {yTicks.map((tick, i) => (
        // Keyed by position, not value: the values move with every refresh and would remount the labels.
        <g key={`y${i}`}>
          <line x1={L} x2={W - R} y1={y(tick)} y2={y(tick)} style={{ stroke: "var(--border-soft)" }} />
          <text x={L - 4} y={y(tick) + 3} textAnchor="end" fontSize={9} style={{ fill: "var(--dim)" }}>
            {share(tick, 0)}
          </text>
        </g>
      ))}
      {xTicks.map((tick, i) => (
        <text key={`x${i}`} x={x(tick)} y={H - 6} textAnchor={i === 0 ? "start" : i === 2 ? "end" : "middle"} fontSize={9} style={{ fill: "var(--dim)" }}>
          {whole(Math.round(tick))}
        </text>
      ))}
      {atm != null && atm >= xMin && atm <= xMax ? (
        <g>
          <line x1={x(atm)} x2={x(atm)} y1={T} y2={H - B} strokeDasharray="3 3" style={{ stroke: "var(--text)", strokeOpacity: 0.6 }} />
          <text x={x(atm) + 4} y={T + 7} fontSize={9.5} style={{ fill: "var(--text)" }}>
            ATM {whole(atm)}
            {atmIv != null ? ` ${atmIv.toFixed(1)}%` : ""}
          </text>
        </g>
      ) : null}
      {lines.map((l) => {
        const second = smiles.length > 1 && l.expiry === smiles[1].expiry;
        const puts = l.side === "pe";
        const d = l.points.map((p, i) => `${i === 0 ? "M" : "L"}${x(p.strike).toFixed(1)} ${y(p.iv).toFixed(1)}`).join("");
        return (
          <path
            key={l.key}
            d={d}
            data-side={l.side}
            data-expiry={l.expiry}
            fill="none"
            strokeWidth={second ? 1.4 : 2}
            strokeDasharray={puts ? "5 3" : undefined}
            style={{ stroke: puts ? "var(--text)" : "var(--blue)", strokeOpacity: second ? 0.5 : 0.95 }}
          />
        );
      })}
    </svg>
  );
}

function Swatch({ dashed, color, opacity = 1 }: Readonly<{ dashed?: boolean; color: string; opacity?: number }>) {
  return (
    <svg width={26} height={8} aria-hidden className="shrink-0">
      <line x1={0} x2={26} y1={4} y2={4} strokeWidth={2} strokeDasharray={dashed ? "5 3" : undefined} style={{ stroke: color, strokeOpacity: opacity }} />
    </svg>
  );
}

/** Calls are a solid blue line, puts a dashed line; with two expiries the next one is the fainter pair. */
export function SmileLegend({ smiles }: Readonly<{ smiles: IvSmile[] }>) {
  return (
    <ul aria-label="Legend" className="flex flex-wrap items-center gap-x-4 gap-y-0.5 text-xs text-muted-foreground">
      <li className="flex items-center gap-1.5">
        <Swatch color="var(--blue)" />
        Calls
      </li>
      <li className="flex items-center gap-1.5">
        <Swatch color="var(--text)" dashed />
        Puts
      </li>
      {smiles.length > 1 ? (
        <>
          <li>{shortDate(smiles[0].expiry)}: strong</li>
          <li>{shortDate(smiles[1].expiry)}: faint</li>
        </>
      ) : null}
    </ul>
  );
}

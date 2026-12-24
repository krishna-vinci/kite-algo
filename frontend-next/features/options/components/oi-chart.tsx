"use client";

import { oiCompact, signedOi, whole } from "@/features/market/lib/format";
import { cleanStrikes, findWalls, maxProfileOi } from "@/features/options/lib/oi-profile";
import type { OiProfile } from "@/lib/options/types";

const TOP = 6;
const MIN_ROW = 12;
const MAX_ROW = 22;
/** A refresh slides the bars to their new length instead of snapping. */
const BAR_MOTION = "transition-[x,width] duration-300 ease-out motion-reduce:transition-none";

/**
 * Open interest by strike: calls grow to the left, puts to the right. Today's change is a lighter,
 * narrower bar on top (outlined when open interest fell). Max pain, the spot and both walls are marked.
 */
export function OiChart({ profile, spot, width: W = 420, height = 300 }: Readonly<{ profile: OiProfile; spot: number | null; width?: number; height?: number }>) {
  const rows = cleanStrikes(profile);
  const max = maxProfileOi(rows);
  const maxChange = Math.max(0, ...rows.flatMap((r) => [Math.abs(r.ce_oi_change ?? 0), Math.abs(r.pe_oi_change ?? 0)]));
  const scale = Math.max(max, maxChange);
  const walls = findWalls(profile, spot);
  const painStrike = profile.max_pain ?? null;
  const MID = W / 2;
  const BAR_MAX = Math.max(40, MID - 46);
  // Rows share the height when they fit; otherwise the chart is taller than the box and scrolls.
  const ROW = Math.min(MAX_ROW, Math.max(MIN_ROW, (height - TOP * 2) / Math.max(rows.length, 1)));
  const total = rows.length * ROW + TOP * 2;
  const len = (value: number | null | undefined) => (scale > 0 && value ? Math.max(1, (Math.abs(value) / scale) * BAR_MAX) : 0);
  const spotAfter = spot == null ? -1 : rows.reduce((found, r, i) => (r.strike <= spot && i < rows.length - 1 && rows[i + 1].strike > spot ? i : found), -1);

  return (
    <svg
      width={W} height={total} viewBox={`0 0 ${W} ${total}`}
      role="img"
      aria-label={`Open interest by strike. Call wall ${whole(walls.call)}, put wall ${whole(walls.put)}${painStrike != null ? `, max pain ${whole(painStrike)}` : ""}`}
      className="block"
    >
      <line x1={MID} x2={MID} y1={TOP} y2={total - TOP} style={{ stroke: "var(--border)" }} />
      {rows.map((row, i) => {
        const y = TOP + i * ROW;
        const ce = len(row.ce_oi);
        const pe = len(row.pe_oi);
        const isPain = painStrike != null && Math.abs(row.strike - painStrike) < 1e-6;
        const ceChange = row.ce_oi_change ?? 0;
        const peChange = row.pe_oi_change ?? 0;
        return (
          <g key={row.strike}>
            {isPain ? <rect x={0} y={y} width={W} height={ROW} style={{ fill: "var(--accent)", fillOpacity: 0.1 }} /> : null}
            <rect className={BAR_MOTION} x={MID - 34 - ce} y={y + 2} width={ce} height={ROW - 4} style={{ fill: "var(--blue)", fillOpacity: 0.55 }} />
            <rect className={BAR_MOTION} x={MID + 34} y={y + 2} width={pe} height={ROW - 4} style={{ fill: "var(--dim)", fillOpacity: 0.6 }} />
            {ceChange !== 0 ? (
              <rect
                className={BAR_MOTION}
                x={MID - 34 - len(ceChange)}
                y={y + 4.5}
                width={len(ceChange)}
                height={ROW - 9}
                style={ceChange > 0 ? { fill: "var(--text)", fillOpacity: 0.45 } : { fill: "none", stroke: "var(--text)", strokeOpacity: 0.7 }}
              />
            ) : null}
            {peChange !== 0 ? (
              <rect
                className={BAR_MOTION}
                x={MID + 34}
                y={y + 4.5}
                width={len(peChange)}
                height={ROW - 9}
                style={peChange > 0 ? { fill: "var(--text)", fillOpacity: 0.45 } : { fill: "none", stroke: "var(--text)", strokeOpacity: 0.7 }}
              />
            ) : null}
            <text x={MID} y={y + ROW - 4} textAnchor="middle" fontSize={9.5} style={{ fill: isPain ? "var(--text)" : "var(--muted)", fontWeight: isPain ? 600 : 400 }}>
              {whole(row.strike)}
            </text>
            {row.strike === walls.call ? (
              <text
                x={ce >= 96 ? MID - 38 : MID - 38 - ce - 4}
                y={y + ROW - 4}
                textAnchor="end"
                fontSize={9}
                style={{ fill: "var(--text)", fontWeight: 600 }}
              >
                Call wall {oiCompact(row.ce_oi)}
              </text>
            ) : null}
            {row.strike === walls.put ? (
              <text
                x={pe >= 96 ? MID + 38 : MID + 38 + pe + 4}
                y={y + ROW - 4}
                textAnchor="start"
                fontSize={9}
                style={{ fill: "var(--text)", fontWeight: 600 }}
              >
                Put wall {oiCompact(row.pe_oi)}
              </text>
            ) : null}
            {isPain ? (
              <text x={4} y={y + ROW - 4} fontSize={9} style={{ fill: "var(--muted)" }}>
                Max pain
              </text>
            ) : null}
            {i === spotAfter && spot != null ? (
              <g>
                <line x1={0} x2={W} y1={y + ROW} y2={y + ROW} strokeWidth={1.5} style={{ stroke: "var(--text)" }} />
                <text x={W - 4} y={y + ROW - 2} textAnchor="end" fontSize={9} style={{ fill: "var(--text)" }}>
                  Spot {whole(spot)}
                </text>
              </g>
            ) : null}
          </g>
        );
      })}
    </svg>
  );
}

/** One line under the chart: totals and ratios the profile carries. */
export function OiSummary({ profile }: Readonly<{ profile: OiProfile }>) {
  const rows = cleanStrikes(profile);
  const ce = rows.reduce((sum, r) => sum + (r.ce_oi ?? 0), 0);
  const pe = rows.reduce((sum, r) => sum + (r.pe_oi ?? 0), 0);
  const ceChange = rows.reduce((sum, r) => sum + (r.ce_oi_change ?? 0), 0);
  const peChange = rows.reduce((sum, r) => sum + (r.pe_oi_change ?? 0), 0);
  return (
    <dl className="flex flex-wrap gap-x-5 gap-y-0.5 text-xs text-muted-foreground tabular-nums">
      <div className="flex gap-1.5">
        <dt>Call OI</dt>
        <dd className="text-foreground">
          {oiCompact(ce)} <span className="text-muted-foreground">{signedOi(ceChange)}</span>
        </dd>
      </div>
      <div className="flex gap-1.5">
        <dt>Put OI</dt>
        <dd className="text-foreground">
          {oiCompact(pe)} <span className="text-muted-foreground">{signedOi(peChange)}</span>
        </dd>
      </div>
      {profile.pcr_oi != null ? (
        <div className="flex gap-1.5">
          <dt>PCR (OI)</dt>
          <dd className="text-foreground">{profile.pcr_oi.toFixed(2)}</dd>
        </div>
      ) : null}
      {profile.pcr_oi_change != null ? (
        <div className="flex gap-1.5">
          <dt>PCR (change)</dt>
          <dd className="text-foreground">{profile.pcr_oi_change.toFixed(2)}</dd>
        </div>
      ) : null}
    </dl>
  );
}

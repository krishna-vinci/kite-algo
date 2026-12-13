import type { IvSmile, IvSmilePoint } from "@/lib/options/types";

/** Volatility arrives as a decimal (0.138); a figure above 3 is already a percentage. Returns percent. */
export function ivPercent(value: number | null | undefined): number | null {
  if (value == null || !Number.isFinite(value) || value <= 0) return null;
  return value > 3 ? value : value * 100;
}

export type SmileLine = { key: string; expiry: string; side: "ce" | "pe"; points: { strike: number; iv: number }[] };

function line(smile: IvSmile, side: "ce" | "pe"): SmileLine {
  const key = side === "ce" ? "ce_iv" : "pe_iv";
  const points = (smile.strikes ?? [])
    .map((p: IvSmilePoint) => ({ strike: p.strike, iv: ivPercent(p[key]) }))
    .filter((p): p is { strike: number; iv: number } => p.iv != null && Number.isFinite(p.strike))
    .sort((a, b) => a.strike - b.strike);
  return { key: `${smile.expiry}:${side}`, expiry: smile.expiry, side, points };
}

/** A 404 (route not served yet) or 503 (no chain data) is "not available", not a failure to alarm about. */
export function isUnavailable(error: unknown): boolean {
  const status = (error as { status?: number } | null)?.status;
  return status === 404 || status === 503;
}

/** Lines for the chart (calls and puts per expiry) and the shared axis ranges. Null when nothing can be drawn. */
export function smileGeometry(smiles: IvSmile[]): { lines: SmileLine[]; xMin: number; xMax: number; yMin: number; yMax: number } | null {
  const lines = smiles.flatMap((smile) => [line(smile, "ce"), line(smile, "pe")]).filter((l) => l.points.length > 0);
  if (lines.length === 0) return null;
  const strikes = lines.flatMap((l) => l.points.map((p) => p.strike));
  const ivs = lines.flatMap((l) => l.points.map((p) => p.iv));
  const lo = Math.min(...ivs);
  const hi = Math.max(...ivs);
  const pad = Math.max((hi - lo) * 0.12, 0.5);
  return { lines, xMin: Math.min(...strikes), xMax: Math.max(...strikes), yMin: Math.max(0, lo - pad), yMax: hi + pad };
}

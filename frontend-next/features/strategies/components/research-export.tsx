"use client";

import { Button } from "@/components/ui/button";
import type { StrategyReport } from "@/features/strategies/components/strategy-reports";

// Read by examples/research/compare_portfolio.py. Only these report fields ever leave the page:
// no title, summary, series, job/run/decision ids or any other strategy-written column.
const NUMBER_FIELDS = ["close", "rank", "target_weight", "target_quantity", "filled_quantity", "fill_price", "fee"] as const;
const MAX_ROWS = 500;
const SYMBOL = /^(?:(?:NSE|BSE):)?[A-Z0-9][A-Z0-9&_. -]{0,31}$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const PRICE_BASIS = /^[A-Za-z0-9 _.,+/-]{1,80}$/;
const DIGEST = /^[0-9a-f]{64}$/;
const SIDE = /^(?:BUY|SELL)$/;

/** "Target weight" and "target_weight" are the same recorded field. */
const fields = (record: object | null | undefined) =>
  new Map<string, unknown>(Object.entries(record ?? {}).map(([k, v]) => [k.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_"), v]));
const matching = (value: unknown, pattern: RegExp) => (typeof value === "string" && pattern.test(value) ? value : null);

/** A fingerprint instead of the platform's version id. Null (unknown) where the browser cannot hash. */
async function versionFingerprint(id: string): Promise<string | null> {
  if (!id || !globalThis.crypto?.subtle) return null;
  const hash = await globalThis.crypto.subtle.digest("SHA-256", new TextEncoder().encode(id));
  return `sha256:${Array.from(new Uint8Array(hash), (b) => b.toString(16).padStart(2, "0")).join("")}`;
}

export async function researchExport(report: StrategyReport) {
  const metrics = fields(report.metrics);
  const rows = (Array.isArray(report.rows) ? report.rows : []).flatMap((raw) => {
    if (!raw || typeof raw !== "object") return [];
    const row = fields(raw);
    const symbol = matching(row.get("symbol") ?? row.get("stock"), SYMBOL);
    if (!symbol) return [];
    const out: Record<string, string | number> = { symbol };
    for (const name of NUMBER_FIELDS) {
      const value = row.get(name);
      if (typeof value === "number" && Number.isFinite(value)) out[name] = value;
    }
    const side = matching(row.get("side"), SIDE);
    if (side) out.side = side;
    return [out];
  });
  return {
    format: "portfolio-decision/1",
    mode: report.mode,
    recorded_at: report.recorded_at,
    strategy_version: await versionFingerprint(report.version_id),
    // Never inferred: the time a report was recorded is not the time its data ended.
    cutoff: matching(metrics.get("data_cutoff"), DATE),
    price_basis: matching(metrics.get("price_basis"), PRICE_BASIS),
    universe_digest: matching(metrics.get("universe_digest"), DIGEST),
    rows: rows.slice(0, MAX_ROWS),
  };
}

/** Saves one decision to the user's device. It makes no request and runs nothing. */
export function ResearchExport({ report }: Readonly<{ report: StrategyReport }>) {
  async function download() {
    const data = await researchExport(report);
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `decision-${data.cutoff ?? "cutoff-unknown"}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <Button type="button" variant="outline" size="sm" onClick={() => void download()}>Download for research</Button>
      <span className="text-xs text-muted-foreground">Compare with research on your computer. Missing details stay unknown.</span>
    </div>
  );
}

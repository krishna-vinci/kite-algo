/** Sorting the strategy comparison table. Missing numbers always sort last, whichever way the table runs. */

import type { AnalyticsRow, PerformanceMetrics } from "@/lib/journal/v3";

export type SortKey =
  | "name"
  | "trades"
  | "win_rate"
  | "net"
  | "expectancy"
  | "avg_win"
  | "avg_loss"
  | "profit_factor"
  | "max_drawdown"
  | "recovery_factor"
  | "excluded_trades"
  | "avg_holding_seconds"
  | "slippage"
  | "charges";

export type SortState = { key: SortKey; dir: "asc" | "desc" };

export const COLUMNS: { key: SortKey; label: string; numeric: boolean }[] = [
  { key: "name", label: "Strategy", numeric: false },
  { key: "trades", label: "Trades", numeric: true },
  { key: "win_rate", label: "Win rate", numeric: true },
  { key: "net", label: "Net result", numeric: true },
  { key: "expectancy", label: "Expectancy", numeric: true },
  { key: "avg_win", label: "Average win", numeric: true },
  { key: "avg_loss", label: "Average loss", numeric: true },
  { key: "profit_factor", label: "Profit factor", numeric: true },
  { key: "max_drawdown", label: "Biggest fall", numeric: true },
  { key: "recovery_factor", label: "Recovery", numeric: true },
  { key: "excluded_trades", label: "Left out", numeric: true },
  { key: "avg_holding_seconds", label: "Holding time", numeric: true },
  { key: "slippage", label: "Slippage", numeric: true },
  { key: "charges", label: "Charges", numeric: true },
];

function valueOf(row: AnalyticsRow, key: SortKey): number | string | null {
  if (key === "name") return row.name.toLowerCase();
  const value = (row.metrics as PerformanceMetrics)[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function sortRows(rows: AnalyticsRow[], sort: SortState): AnalyticsRow[] {
  const sign = sort.dir === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    const left = valueOf(a, sort.key);
    const right = valueOf(b, sort.key);
    if (left == null && right == null) return a.name.localeCompare(b.name);
    if (left == null) return 1;
    if (right == null) return -1;
    if (typeof left === "string" || typeof right === "string") return sign * String(left).localeCompare(String(right));
    return sign * (left - right) || a.name.localeCompare(b.name);
  });
}

/** Clicking the sorted column flips it; a new column starts with the biggest first (names start A to Z). */
export function nextSort(current: SortState, key: SortKey): SortState {
  if (current.key === key) return { key, dir: current.dir === "asc" ? "desc" : "asc" };
  return { key, dir: key === "name" ? "asc" : "desc" };
}

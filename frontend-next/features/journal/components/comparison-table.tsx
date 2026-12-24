"use client";

import Link from "next/link";
import { useMemo, useState } from "react";

import { Empty, LoadError, LoadingRows, Surface } from "@/components/shared/page";
import { Pnl, TypeChip } from "@/features/strategies/components/strategy-parts";
import { COLUMNS, nextSort, sortRows, type SortKey, type SortState } from "@/features/journal/lib/comparison";
import { duration, moneyOrDash, percentOf, ratio } from "@/lib/journal/format";
import type { AnalyticsRow, JournalEnvironment, PerformanceMetrics } from "@/lib/journal/v3";
import { cn } from "@/lib/utils";

function cell(key: SortKey, metrics: PerformanceMetrics) {
  switch (key) {
    case "trades":
      return metrics.trades;
    case "win_rate":
      return percentOf(metrics.win_rate);
    case "net":
      return <Pnl value={metrics.net} className="font-medium" />;
    case "expectancy":
      return <Pnl value={metrics.expectancy} />;
    case "avg_win":
      return <Pnl value={metrics.avg_win} />;
    case "avg_loss":
      return <Pnl value={metrics.avg_loss} />;
    case "profit_factor":
      return ratio(metrics.profit_factor);
    case "max_drawdown":
      return moneyOrDash(metrics.max_drawdown);
    case "recovery_factor":
      return ratio(metrics.recovery_factor);
    case "excluded_trades":
      return metrics.excluded_trades == null ? "–" : metrics.excluded_trades;
    case "avg_holding_seconds":
      return duration(metrics.avg_holding_seconds);
    case "slippage":
      return <Pnl value={metrics.slippage} />;
    case "charges":
      return moneyOrDash(metrics.charges);
    default:
      return null;
  }
}

function RowName({ row, filters }: Readonly<{ row: AnalyticsRow; filters: string }>) {
  const single = row.strategy_ids.length === 1 ? row.strategy_ids[0] : null;
  const href = row.key.startsWith("si_")
    ? `/strategies/ideas/${encodeURIComponent(row.key)}`
    : single
      ? `/strategies/${encodeURIComponent(single)}?${filters}`
      : null;
  return (
    <div className="min-w-[11rem]">
      {href ? (
        <Link href={href} className="font-medium hover:underline">
          {row.name}
        </Link>
      ) : (
        <span className="font-medium">{row.name}</span>
      )}
      <div className="mt-0.5 flex flex-wrap items-center gap-1.5">
        <TypeChip kind={row.strategy_type === "code" ? "code" : "options_trade"} />
        {row.strategy_ids.length > 1 ? <span className="text-xs text-dim">{row.strategy_ids.length} setups</span> : null}
      </div>
    </div>
  );
}

/** One row for each strategy (or template), the same numbers as its Performance tab. Account totals are only the last row. */
export function ComparisonTable({
  query, kind, environment, from, to,
}: Readonly<{
  kind: "all" | "options" | "code";
  environment: JournalEnvironment;
  from: string;
  to: string;
  query: { data: { rows: AnalyticsRow[]; account_total: PerformanceMetrics } | undefined; isLoading: boolean; refetch: () => unknown };
}>) {
  const [sort, setSort] = useState<SortState>({ key: "net", dir: "desc" });
  const rows = useMemo(
    () => sortRows((query.data?.rows ?? []).filter((row) => kind === "all" || row.strategy_type === kind), sort),
    [query.data, kind, sort],
  );
  const filters = new URLSearchParams({ tab: "performance", environment, from, to }).toString();

  if (query.isLoading) {
    return (
      <Surface>
        <LoadingRows rows={4} />
      </Surface>
    );
  }
  if (!query.data) {
    return (
      <Surface>
        <LoadError what="the comparison" onRetry={() => void query.refetch()} />
      </Surface>
    );
  }
  if (rows.length === 0) {
    return (
      <Surface>
        <Empty title="No closed trades in this period">Results appear here after a strategy closes a trade. Try a longer period.</Empty>
      </Surface>
    );
  }

  return (
    <Surface>
      <div className="overflow-x-auto">
        <table className="w-full text-[13px]">
          <thead>
            <tr className="border-b text-xs text-dim">
              {COLUMNS.map((column) => (
                <th
                  key={column.key}
                  scope="col"
                  aria-sort={sort.key === column.key ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}
                  className={cn("px-2 py-2 font-normal whitespace-nowrap", column.numeric ? "text-right" : "text-left")}
                >
                  <button
                    type="button"
                    onClick={() => setSort(nextSort(sort, column.key))}
                    className={cn("rounded-sm hover:text-foreground", sort.key === column.key && "font-medium text-foreground")}
                  >
                    {column.label}
                    {sort.key === column.key ? <span aria-hidden>{sort.dir === "asc" ? " ↑" : " ↓"}</span> : null}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.key} className="border-b hover:bg-secondary/40">
                {COLUMNS.map((column) => (
                  <td key={column.key} className={cn("px-2 py-2.5 align-top tabular-nums", column.numeric ? "text-right" : "text-left")}>
                    {column.key === "name" ? <RowName row={row} filters={filters} /> : cell(column.key, row.metrics)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr className="bg-secondary/30 font-medium">
              {COLUMNS.map((column) => (
                <td key={column.key} className={cn("px-2 py-2.5 tabular-nums", column.numeric ? "text-right" : "text-left")}>
                  {column.key === "name" ? "All strategies together" : cell(column.key, query.data!.account_total)}
                </td>
              ))}
            </tr>
          </tfoot>
        </table>
      </div>
      <p className="px-3 py-2 text-xs text-dim">
        {environment === "paper"
          ? "Charges are the app's practice estimate. No broker charged them."
          : "Charges are what the journal recorded. These totals do not say which are estimates or final."}{" "}
        A zero charge on a closed trade means none was recorded.
      </p>
    </Surface>
  );
}

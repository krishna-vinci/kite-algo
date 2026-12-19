import { describe, expect, it } from "vitest";

import { nextSort, sortRows } from "@/features/journal/lib/comparison";
import type { AnalyticsRow, PerformanceMetrics } from "@/lib/journal/v3";

const metrics = (over: Partial<PerformanceMetrics>): PerformanceMetrics => ({
  trades: 1, wins: 1, win_rate: 1, gross: 0, charges: 0, net: 0, expectancy: null, avg_win: null, avg_loss: null, profit_factor: null,
  max_drawdown: 0, avg_holding_seconds: null, slippage: null, by_exit_reason: {}, best_trade: null, worst_trade: null,
  equity_curve: { per_trade: [], per_day: [] }, ...over,
});
const row = (name: string, over: Partial<PerformanceMetrics>): AnalyticsRow => ({ key: name, name, strategy_type: "code", strategy_ids: [name], metrics: metrics(over) });

describe("strategy comparison sorting", () => {
  const rows = [row("b", { net: 10, profit_factor: null }), row("a", { net: -5, profit_factor: 2 }), row("c", { net: 30, profit_factor: 1 })];

  it("sorts by a column, biggest first by default", () => {
    expect(sortRows(rows, { key: "net", dir: "desc" }).map((r) => r.name)).toEqual(["c", "b", "a"]);
    expect(sortRows(rows, { key: "net", dir: "asc" }).map((r) => r.name)).toEqual(["a", "b", "c"]);
  });

  it("always puts a missing number last", () => {
    expect(sortRows(rows, { key: "profit_factor", dir: "desc" }).map((r) => r.name)).toEqual(["a", "c", "b"]);
    expect(sortRows(rows, { key: "profit_factor", dir: "asc" }).map((r) => r.name)).toEqual(["c", "a", "b"]);
  });

  it("sorts the new recovery and left-out columns, with an older server's missing values last", () => {
    const mixed = [row("old", {}), row("x", { recovery_factor: 1.5, excluded_trades: 2 }), row("y", { recovery_factor: 3, excluded_trades: 0 })];
    expect(sortRows(mixed, { key: "recovery_factor", dir: "desc" }).map((r) => r.name)).toEqual(["y", "x", "old"]);
    expect(sortRows(mixed, { key: "excluded_trades", dir: "asc" }).map((r) => r.name)).toEqual(["y", "x", "old"]);
  });

  it("sorts names A to Z first and flips the sorted column on a second click", () => {
    expect(nextSort({ key: "net", dir: "desc" }, "name")).toEqual({ key: "name", dir: "asc" });
    expect(nextSort({ key: "net", dir: "desc" }, "net")).toEqual({ key: "net", dir: "asc" });
    expect(nextSort({ key: "net", dir: "desc" }, "trades")).toEqual({ key: "trades", dir: "desc" });
    expect(sortRows(rows, { key: "name", dir: "asc" }).map((r) => r.name)).toEqual(["a", "b", "c"]);
  });
});

import { describe, expect, it } from "vitest";

import { deckStrategies, todayPnl, totalDayPnl, isWorkingOrder, readinessProblems, sortOrders, sortPositions, summarize, tabForKey, tabInfo } from "@/features/deck/lib/deck-model";
import type { Portfolio, PortfolioOrder, PortfolioPosition, StrategyOverview } from "@/lib/owner/types";

function order(id: string, status: string, placed: string, over: Partial<PortfolioOrder> = {}): PortfolioOrder {
  return {
    order_id: id, placed_at: placed, symbol: "NIFTYBEES", exchange: "NSE", product: "CNC", side: "BUY", order_type: "LIMIT",
    quantity: 10, filled_quantity: 0, average_price: 0, price: 100, trigger_price: 0, status, message: null, strategy: null, ...over,
  };
}

function position(symbol: string, quantity: number, pnl: number, day_pnl?: number | null): PortfolioPosition {
  return { day_pnl, symbol, exchange: "NSE", product: "MIS", quantity, average_price: 100, last_price: 101, pnl, bought_today: 0, sold_today: 0, strategies: [] };
}

function portfolio(over: Partial<Portfolio>): Portfolio {
  return { as_of: "", stale: false, funds: { available: 0, opening: 0, collateral: 0, used: 0 }, holdings: [], mutual_funds: { available: true, stale: false, as_of: null, holdings: [], sips: [], orders: [] }, positions: [], orders: [], ...over };
}

function strategy(id: string, over: Partial<StrategyOverview> = {}): StrategyOverview {
  return {
    strategy_id: id, name: id, description: null, enabled: true, mode: "live", approval: "auto", created_at: null, last_run: null, last_request: null,
    awaiting_approval: 0, unresolved: 0, option_runs_needing_owner: 0, schedule: null, holding: [], fills: null, realized_pnl: null, ...over,
  };
}

describe("deck summary", () => {
  const p = portfolio({
    positions: [position("A", 50, 1200), position("B", -25, -450.5), position("C", 0, 300)],
    orders: [order("1", "OPEN", "2026-12-14T04:00:00Z"), order("2", "COMPLETE", "2026-12-14T04:01:00Z"), order("3", "REJECTED", "2026-12-14T04:02:00Z"), order("4", "TRIGGER PENDING", "2026-12-14T04:03:00Z")],
  });

  it("adds up P&L and counts open positions and working orders", () => {
    const summary = summarize({ portfolio: p, problems: [] });
    expect(summary.totalPnl).toBeCloseTo(1049.5);
    expect(summary.openPositions).toBe(2);
    expect(summary.workingOrders).toBe(2);
  });

  it("counts the same failed checks as the top bar and sends each to a tab", () => {
    const checks = [
      { key: "ticks", text: "Live prices have stopped", state: "problem" as const },
      { key: "stuck_work", text: "An order has been open for too long", state: "problem" as const },
      { key: "heartbeats", text: "A background job has stopped", state: "problem" as const },
      { key: "broker", text: "Connected", state: "ok" as const },
      { key: "backups", text: "Market closed", state: "resting" as const },
    ];
    const problems = readinessProblems(checks);
    expect(problems.map((x) => [x.key, x.tab])).toEqual([["ticks", "positions"], ["stuck_work", "orders"], ["heartbeats", "strategies"]]);
    expect(summarize({ portfolio: p, problems }).problems).toHaveLength(3);
  });

  it("is unknown, not zero, before the portfolio loads", () => {
    const summary = summarize({ portfolio: undefined, problems: [] });
    expect(summary.totalPnl).toBeNull();
    expect(summary.openPositions).toBeNull();
  });

  it("counts the rows each tab shows and flags the ones that need the owner", () => {
    const now = new Date("2026-12-14T06:00:00Z");
    const recovery = strategy("s1", { last_run: { job_id: "j", strategy_id: "s1", status: "recovery_required", execution_mode: "live", scheduled: false, replacement_blocked: true, started_at: null, finished_at: null, last_line: null } });
    const info = tabInfo({ portfolio: p, strategies: [recovery, strategy("idle", { enabled: false })], alerts: undefined, now });
    expect(info.positions).toEqual({ count: 3, attention: false });
    expect(info.orders).toEqual({ count: 4, attention: true });
    expect(info.strategies).toEqual({ count: 1, attention: true });
    expect(info.alerts).toEqual({ count: null, attention: false });
    expect(tabInfo({ portfolio: undefined, strategies: undefined, alerts: [], now }).alerts.count).toBe(0);
  });
});

describe("P&L today", () => {
  const list = [position("A", 5, 900, 400), position("B", 5, -100, -50), position("C", 0, 0, null)];
  it("prefers the account figure the loss cap uses", () => {
    expect(todayPnl(-1250.5, list)).toBe(-1250.5);
  });
  it("falls back to the sum of day P&L, then to P&L", () => {
    expect(todayPnl(null, list)).toBe(350);
    expect(totalDayPnl(list)).toBe(350);
    expect(todayPnl(undefined, [position("A", 5, 900), position("B", 5, -100)])).toBe(800);
    expect(totalDayPnl([position("A", 5, 900)])).toBeNull();
  });
  it("shows the account figure on the collapsed line", () => {
    const p = portfolio({ positions: list });
    expect(summarize({ portfolio: p, problems: [], accountDayPnl: 77 }).totalPnl).toBe(77);
    expect(summarize({ portfolio: p, problems: [], accountDayPnl: null }).totalPnl).toBe(350);
  });
});

describe("deck ordering", () => {
  it("lists working orders first, then the rest, newest first", () => {
    const sorted = sortOrders([
      order("done-new", "COMPLETE", "2026-12-14T05:00:00Z"),
      order("open-old", "OPEN", "2026-12-14T03:00:00Z"),
      order("trigger-new", "TRIGGER PENDING", "2026-12-14T04:00:00Z"),
      order("rejected", "REJECTED", "2026-12-14T04:30:00Z"),
    ]);
    expect(sorted.map((o) => o.order_id)).toEqual(["trigger-new", "open-old", "done-new", "rejected"]);
    expect(isWorkingOrder(order("x", "CANCELLED AMO", ""))).toBe(false);
  });

  it("sorts positions by the size of the result, up or down", () => {
    expect(sortPositions([position("A", 1, 100), position("B", 1, -900), position("C", 1, 400)]).map((x) => x.symbol)).toEqual(["B", "C", "A"]);
  });

  it("puts strategies needing a check first and skips idle ones and old failures", () => {
    const now = new Date("2026-12-14T06:00:00Z");
    const rows = deckStrategies(
      [
        strategy("quiet", { enabled: false }),
        strategy("holds", { holding: [{ symbol: "X", exchange: "NSE", product: "CNC", quantity: 5, average_price: 10 }] }),
        strategy("old-failure", { last_run: { job_id: "j", strategy_id: "old-failure", status: "failed", execution_mode: "live", scheduled: false, replacement_blocked: false, started_at: null, finished_at: null, last_line: null } }),
        strategy("broken", { last_run: { job_id: "j", strategy_id: "broken", status: "recovery_required", execution_mode: "live", scheduled: false, replacement_blocked: true, started_at: null, finished_at: null, last_line: null } }),
      ],
      now,
    );
    expect(rows.map((r) => r.strategy.strategy_id)).toEqual(["broken", "holds"]);
  });

  it("switches tabs by number", () => {
    expect(tabForKey("3")).toBe("strategies");
    expect(tabForKey("9")).toBeNull();
  });
});

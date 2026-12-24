import { describe, expect, it } from "vitest";

import { dockRows } from "@/features/strategies/lib/v2-model";
import { totalPnl, todayPnl, totalDayPnl, isWorkingOrder, readinessProblems, sortOrders, sortPositions, summarize, tabForKey, tabInfo } from "@/features/deck/lib/deck-model";
import type { Portfolio, PortfolioOrder, PortfolioPosition } from "@/lib/owner/types";
import { codeRowV2, strategyRowV2 } from "@/tests/strategy-v2";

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

describe("deck summary", () => {
  const p = portfolio({
    positions: [position("A", 50, 1200), position("B", -25, -450.5), position("C", 0, 300)],
    orders: [order("1", "OPEN", "2026-12-14T04:00:00Z"), order("2", "COMPLETE", "2026-12-14T04:01:00Z"), order("3", "REJECTED", "2026-12-14T04:02:00Z"), order("4", "TRIGGER PENDING", "2026-12-14T04:03:00Z")],
  });

  it("keeps profit since entry separate and counts open positions and working orders", () => {
    const summary = summarize({ portfolio: p, problems: [] });
    expect(summary.totalPnl).toBeNull();
    expect(totalPnl(p.positions)).toBeCloseTo(1049.5);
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
    const stuck = strategyRowV2({ strategy_id: "s1", needs_action: { code: "EXIT_STUCK", text: "The exit is stuck." } });
    const info = tabInfo({ portfolio: p, strategies: [stuck, codeRowV2({ strategy_id: "idle", tab: "paused", state: "paused", holdings: [] })], alerts: undefined });
    expect(info.positions).toEqual({ count: 3, attention: false });
    expect(info.orders).toEqual({ count: 4, attention: true });
    expect(info.strategies).toEqual({ count: 1, attention: true });
    expect(info.alerts).toEqual({ count: null, attention: false });
    expect(tabInfo({ portfolio: undefined, strategies: undefined, alerts: [] }).alerts.count).toBe(0);
  });
});

describe("P&L today", () => {
  const list = [position("A", 5, 900, 400), position("B", 5, -100, -50), position("C", 0, 0, 0)];
  it("prefers the account figure the loss cap uses", () => {
    expect(todayPnl(-1250.5, list)).toBe(-1250.5);
  });
  it("uses only complete daily figures as a fallback", () => {
    expect(todayPnl(null, list)).toBe(350);
    expect(totalDayPnl(list)).toBe(350);
    expect(todayPnl(undefined, [position("A", 5, 900), position("B", 5, -100)])).toBeNull();
    expect(todayPnl(null, [...list, position("D", 0, 800, null)])).toBeNull();
    expect(todayPnl(null, [])).toBeNull();
    expect(totalDayPnl([position("A", 5, 900)])).toBeNull();
  });
  it("shows the account figure on the collapsed line", () => {
    const p = portfolio({ positions: list });
    expect(summarize({ portfolio: undefined, problems: [], accountDayPnl: 0 }).totalPnl).toBe(0);
    expect(summarize({ portfolio: { ...p, stale: true }, problems: [] }).totalPnl).toBeNull();
    expect(summarize({ portfolio: p, problems: [], accountDayPnl: 77 }).totalPnl).toBe(77);
    expect(summarize({ portfolio: p, problems: [], accountDayPnl: null }).totalPnl).toBe(350);
  });
  it("does not count a finished row that still carries a stale need", () => {
    const stale = strategyRowV2({ strategy_id: "f", tab: "done", state: "done", holdings: [], needs_action: { code: "POSITION_UNACCOUNTED", text: "x" } });
    expect(summarize({ portfolio: portfolio({}), problems: [], strategies: [stale] }).needsAction).toBe(0);
  });
  it("counts active strategies and those that need the owner, but not an approval", () => {
    const summary = summarize({
      portfolio: portfolio({}),
      problems: [],
      strategies: [
        strategyRowV2({ strategy_id: "a", needs_action: { code: "EXIT_STUCK", text: "x" } }),
        codeRowV2({ strategy_id: "b", needs_action: { code: "APPROVAL_WAITING", text: "x" } }),
      ],
    });
    expect((summary.liveRuns ?? 0) + (summary.practiceRuns ?? 0)).toBe(2);
    expect(summary.needsAction).toBe(1);
    expect(summarize({ portfolio: undefined, problems: [] }).liveRuns).toBeNull();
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

  it("lists the strategies holding or running something, real money first, and leaves out the rest", () => {
    const rows = dockRows([
      codeRowV2({ strategy_id: "paper", mode: "paper" }),
      codeRowV2({ strategy_id: "quiet", tab: "scheduled", state: "scheduled", holdings: [] }),
      strategyRowV2({ strategy_id: "live" }),
      strategyRowV2({ strategy_id: "waiting", state: "waiting_approval", holdings: [] }),
    ]);
    expect(rows.map((row) => row.strategy_id)).toEqual(["live", "paper"]);
  });

  it("switches tabs by number", () => {
    expect(tabForKey("1")).toBe("strategies");
    expect(tabForKey("9")).toBeNull();
  });
});

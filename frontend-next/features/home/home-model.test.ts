import { describe, expect, it } from "vitest";

import { buildActivity, buildNeeds, homeHeadline } from "./home-model";
import { orderSentence } from "@/features/portfolio/order-text";
import { readinessChecks } from "@/features/platform/lib/readiness";
import type { Portfolio, PortfolioOrder } from "@/lib/owner/types";
import { DAILY_SCHEDULE, strategyOverview } from "@/tests/strategy-overview";

const NOW = new Date("2026-12-08T12:00:00Z");
const crashed = {
  ...strategyOverview().last_run!,
  status: "recovery_required",
  replacement_blocked: true,
};
const READY = { entry_open: true, checks: {} };

function order(partial: Partial<PortfolioOrder> = {}): PortfolioOrder {
  return {
    order_id: "o-1",
    placed_at: "2026-12-08T12:52:06+05:30",
    symbol: "NIFTYBEES",
    exchange: "NSE",
    product: "CNC",
    side: "BUY",
    order_type: "LIMIT",
    quantity: 3,
    filled_quantity: 3,
    average_price: 297.33,
    price: 300,
    trigger_price: 0,
    status: "COMPLETE",
    message: null,
    strategy: null,
    ...partial,
  };
}

describe("Needs you", () => {
  it("leaves out an old paper test but never a real-money one", () => {
    const needs = (strategies: ReturnType<typeof strategyOverview>[]) =>
      buildNeeds({ strategies, checks: [], unresolvedOrders: 0, now: NOW });
    expect(needs([strategyOverview({ last_run: crashed })])).toEqual([]);
    expect(needs([strategyOverview({ last_run: crashed, mode: "live" })])).toHaveLength(1);
    expect(needs([strategyOverview({ last_run: crashed, schedule: DAILY_SCHEDULE })])).toHaveLength(1);
  });

  it("says what a failed check stops", () => {
    const checks = readinessChecks({
      entry_open: false,
      checks: { broker: { status: "down", age_s: null, detail: "expired", gates_entries: true } },
    });
    const [need] = buildNeeds({ strategies: [], checks, unresolvedOrders: 0, now: NOW });
    expect(need.text).toBe("Kite login has expired. Nothing can be bought or sold until the app logs in again.");
  });

  it("shows a calendar warning as a heads-up, not a need", () => {
    const checks = readinessChecks({
      entry_open: true,
      checks: { calendar: { status: "warn", age_s: null, detail: "NSE trading calendar ends on 2026-12-31", gates_entries: false } },
    });
    expect(checks[0].state).toBe("warn");
    expect(checks[0].text).toBe("Trading calendar ends on 31 Dec 2026. The app adds next year when NSE publishes it.");
    expect(buildNeeds({ strategies: [], checks, unresolvedOrders: 0, now: NOW })).toEqual([]);
  });
});

describe("headline", () => {
  const base = { readinessFailed: false, needs: 0, now: NOW };
  const overview = { strategies: [strategyOverview({ schedule: DAILY_SCHEDULE })], recent_runs: [] };

  it("is calm only when the checks pass and nothing waits", () => {
    expect(homeHeadline({ ...base, readiness: READY, overview })).toEqual({
      title: "All good",
      detail: "Next: Nifty trend, tomorrow, 9:30 am.",
    });
    expect(homeHeadline({ ...base, readiness: READY, overview, needs: 1 }).title).toBe("One thing needs you");
    expect(homeHeadline({ ...base, readiness: { ...READY, entry_open: false }, overview }).title).toBe(
      "Buying is blocked",
    );
  });

  it("never promises selling while Kite is disconnected", () => {
    const broker = { status: "down", age_s: null, detail: "expired", gates_entries: true };
    const headline = homeHeadline({ ...base, readiness: { entry_open: false, checks: { broker } }, overview });
    expect(headline.title).toBe("Kite is not connected");
    expect(headline.detail).toMatch(/^Nothing can be bought or sold/);
  });

  it("does not guess when the status cannot be read", () => {
    const headline = homeHeadline({ ...base, readiness: READY, readinessFailed: true, overview });
    expect(headline.title).toMatch(/not known/);
  });
});

describe("order wording", () => {
  it("says bought only for what Kite filled", () => {
    expect(orderSentence(order())).toBe("Bought 3 NIFTYBEES at ₹297.33");
    expect(orderSentence(order({ status: "OPEN", filled_quantity: 0 }))).toBe("Buy order for 3 NIFTYBEES is open");
    expect(orderSentence(order({ status: "OPEN", filled_quantity: 1 }))).toBe(
      "Bought 1 NIFTYBEES at ₹297.33 (1 of 3 done)",
    );
    expect(orderSentence(order({ status: "REJECTED", filled_quantity: 0, message: "No funds" }))).toBe(
      "Buy order for 3 NIFTYBEES was rejected: No funds",
    );
  });
});

it("merges today's runs and orders, newest first", () => {
  const { title, items } = buildActivity({
    overview: {
      strategies: [],
      recent_runs: [{ ...strategyOverview().last_run!, strategy_name: "Nifty trend" }],
    },
    portfolio: { orders: [order()] } as Portfolio,
    now: NOW,
  });
  expect(title).toBe("Today");
  expect(items.map((item) => item.text)).toEqual(["Bought 3 NIFTYBEES at ₹297.33", "Done: holding 0"]);
});

it("a strategy that repeats itself every few minutes is listed once", () => {
  const run = { ...strategyOverview().last_run!, strategy_name: "Every 5 minutes" };
  const at = (minutes: number) => new Date(Date.parse(run.started_at as string) - minutes * 60_000).toISOString();
  const { items } = buildActivity({
    overview: {
      strategies: [],
      recent_runs: [
        { ...run, job_id: "older", started_at: at(10) },
        { ...run, job_id: "newest", started_at: at(0) },
        { ...run, job_id: "middle", started_at: at(5) },
      ],
    },
    portfolio: undefined,
    now: NOW,
  });
  expect(items.map((item) => item.key)).toEqual(["newest"]);
});

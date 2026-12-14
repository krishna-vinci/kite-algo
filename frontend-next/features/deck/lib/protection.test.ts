import { describe, expect, it } from "vitest";

import { combine, mergeRows, ruleRows, stopAndTarget } from "@/features/deck/lib/protection";
import type { OptionRunDetail } from "@/lib/hosted-strategies/types";

function detail(rules: unknown[] | undefined, mtm: number | null): OptionRunDetail {
  return {
    run: {} as never,
    edges: [],
    frozen: { protection_policy: rules ? { naked: false, rules } : null, max_loss: null, expiry_policy: null },
    refusals: [],
    greeks: {} as never,
    pnl: { available: mtm != null, reason: null, premium: null, mtm },
  } as OptionRunDetail;
}

const stop = (amount: number) => ({ key: "stop_loss", metric: "strategy_mtm", role: "hard_stop", operator: "lte", threshold: -amount, action: "exit" });
const target = (amount: number) => ({ key: "profit_target", metric: "strategy_mtm", role: "profit_target", operator: "gte", threshold: amount, action: "exit" });

describe("stop and target", () => {
  it("shows the stop as a positive amount with the rupees left to it", () => {
    const result = stopAndTarget(detail([stop(3000), target(2000)], 940));
    expect(result.stop).toEqual({ amount: 3000, away: 3940 });
    expect(result.target).toEqual({ amount: 2000, away: 1060 });
  });

  it("goes negative once a level is passed", () => {
    expect(stopAndTarget(detail([stop(3000)], -3200)).stop?.away).toBe(-200);
  });

  it("shows nothing for a run with no rule, and no distance without a P&L", () => {
    expect(stopAndTarget(detail(undefined, 100))).toEqual({ stop: null, target: null });
    expect(stopAndTarget(detail([], 100))).toEqual({ stop: null, target: null });
    expect(stopAndTarget(detail([stop(3000)], null)).stop).toEqual({ amount: 3000, away: null });
  });

  it("ignores rules on other metrics", () => {
    expect(stopAndTarget(detail([{ ...stop(3000), metric: "delta" }], 0)).stop).toBeNull();
  });

  it("keeps the nearest limit across several runs", () => {
    const merged = combine([stopAndTarget(detail([stop(3000)], 0)), stopAndTarget(detail([stop(1000)], 0))]);
    expect(merged.stop).toEqual({ amount: 1000, away: 1000 });
    expect(merged.target).toBeNull();
  });
});

const rule = (over: Record<string, unknown>) => ({ metric: "strategy_mtm", role: "hard_stop", operator: "lte", threshold: 0, action: "exit", ...over });

describe("every rule of a run, with its distance", () => {
  const neutral = [
    rule({ key: "neutral-lower-emergency", metric: "index_ltp", role: "hard_stop", operator: "lte", threshold: 25650 }),
    rule({ key: "neutral-upper-emergency", metric: "index_ltp", role: "hard_stop", operator: "gte", threshold: 26150 }),
    rule({ key: "neutral-combined-stop", metric: "combined_premium", role: "hard_stop", operator: "gte", threshold: 120, distance_now: 38 }),
    rule({ key: "neutral-combined-target", metric: "combined_premium_change_pct", role: "profit_target", operator: "lte", threshold: -50, distance_now: -3 }),
    rule({ key: "neutral-mtm-stop", threshold: -4000 }),
    rule({ key: "neutral-mtm-target", role: "profit_target", operator: "gte", threshold: 2500 }),
    rule({ key: "trail", role: "trailing_stop", metric: "strategy_mtm", threshold: 0, activate_at: 1500, trail_by: 800, current_stop: 700, activated: true }),
  ];

  it("reads index levels against the index price, MTM rules against the P&L, and uses the server's own distance when given", () => {
    const rows = ruleRows(detail(neutral, 940), { indexLtp: 25900 });
    const by = Object.fromEntries(rows.map((r) => [r.key, r]));
    expect(by["neutral-lower-emergency"]).toMatchObject({ label: "Index lower", unit: "index", threshold: 25650, away: 250 });
    expect(by["neutral-upper-emergency"]).toMatchObject({ label: "Index upper", away: 250 });
    expect(by["neutral-combined-stop"]).toMatchObject({ label: "Premium stop", unit: "pts", away: 38 });
    expect(by["neutral-combined-target"]).toMatchObject({ label: "Premium target", unit: "pct", away: -3 });
    expect(by["neutral-mtm-stop"]).toMatchObject({ label: "Stop", unit: "inr", threshold: 4000, away: 4940 });
    expect(by["neutral-mtm-target"]).toMatchObject({ label: "Target", threshold: 2500, away: 1560 });
  });

  it("carries the trailing stop's start, distance and where its stop is now", () => {
    const row = ruleRows(detail(neutral, 940), { indexLtp: 25900 }).find((r) => r.key === "trail")!;
    expect(row.label).toBe("Trailing");
    expect(row.trailing).toEqual({ startAt: 1500, trailBy: 800, stopNow: 700, active: true });
    const plain = ruleRows(detail([rule({ key: "t", role: "trailing_stop", activate_at: 1500, trail_by: 800 })], 0), { indexLtp: null })[0];
    expect(plain.trailing).toEqual({ startAt: 1500, trailBy: 800, stopNow: null, active: null });
  });

  it("leaves a distance empty when the live value is unknown", () => {
    const rows = ruleRows(detail(neutral, null), { indexLtp: null });
    expect(rows.find((r) => r.key === "neutral-lower-emergency")!.away).toBeNull();
    expect(rows.find((r) => r.key === "neutral-mtm-stop")!.away).toBeNull();
  });

  it("keeps, across several runs, the rule nearest to firing", () => {
    const a = ruleRows(detail([rule({ key: "x", threshold: -1000 })], 500), { indexLtp: null });
    const b = ruleRows(detail([rule({ key: "x", threshold: -3000 })], 500), { indexLtp: null });
    expect(mergeRows([a, b])).toHaveLength(1);
    expect(mergeRows([a, b])[0].away).toBe(1500);
  });
});

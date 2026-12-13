import { describe, expect, it } from "vitest";

import { combine, stopAndTarget } from "@/features/deck/lib/protection";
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

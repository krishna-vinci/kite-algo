import { describe, expect, it } from "vitest";

import { bestIndex, curveValues, entryText, exitsText, nextText, nextWhen } from "@/features/ideas/lib/model";
import type { SetupRow } from "@/lib/strategy-ideas/types";

const setup = (over: Partial<SetupRow> = {}): SetupRow => ({
  id: "hs_1", label: "NIFTY", underlying: "NIFTY", entry: { kind: "time", at: "09:20" }, exits: null, lots: 1, mode: "paper",
  trades: 1, win_rate: 1, net: 1, state: "idle", open_run: null, next_run_at: null, ...over,
});

describe("ideas model", () => {
  it("names one-off and timed entries", () => {
    expect(entryText({ kind: "one_off" })).toBe("One-off");
    expect(entryText({ kind: "time", at: "09:20" })).toBe("09:20");
  });

  it("writes the builder exits in few words", () => {
    expect(exitsText({ time_exit: "15:10", premium_stop_pct: 100, premium_target_pct: 80, index_lower: 25733, index_upper: 25836 })).toBe(
      "Range 25,733–25,836 · Stop 100% · Target 80% · Time 15:10",
    );
    expect(exitsText(null)).toBe("–");
  });

  it("shows One-off instead of a next run, and the open run first", () => {
    expect(nextText(setup({ entry: { kind: "one_off" } }))).toEqual({ kind: "text", text: "One-off" });
    expect(nextText(setup({ open_run: { id: "t", option_run_id: null, opened_at: null, net: 1 } })).kind).toBe("open");
    expect(nextText(setup({ next_run_at: "2026-12-18T03:50:00Z" })).text).toMatch(/^Next /);
  });

  it("says Tmrw for the next IST day", () => {
    expect(nextWhen("2026-12-18T03:50:00Z", new Date("2026-12-17T05:00:00Z"))).toBe("Tmrw 09:20");
  });

  it("starts a sparkline from zero and ranks the best", () => {
    expect(curveValues({ per_trade: [{ net: 5, equity: 5 }], per_day: [] })).toEqual([0, 5]);
    expect(curveValues(null)).toEqual([]);
    expect(bestIndex([1, 5, null])).toBe(1);
    expect(bestIndex([-3, -1], false)).toBe(0);
  });
});

import { describe, expect, it } from "vitest";

import {
  entryText,
  exitText,
  incidentText,
  indexText,
  rangeText,
  reviewLines,
  slippageText,
  tradeResult,
  whenText,
} from "@/features/journal/lib/day-model";
import { rangeFor, rangeForPeriod } from "@/features/journal/lib/ranges";
import { trade } from "@/tests/journal-trade";

describe("a trade's story", () => {
  it("writes the entry: time, who approved it, the size and what was bought and sold", () => {
    expect(entryText(trade())).toBe("10:06. Approved by you. 1 lot. Bought 26000 CE, 65 at ₹41.20, sold 26100 CE, 65 at ₹14.80.");
  });

  it("writes the exit with the rule that fired, its level and the live value", () => {
    expect(exitText(trade())).toBe("10:47. Target rule fired: level ₹330, live value ₹331.");
    expect(exitText(trade({ exit: { reason: "trailing", rule: "trailing", level: 24.4, value: 23.7, unit: "percent", triggered_at: "2026-12-16T05:17:58Z" } }))).toContain("level 24.4%, live value 23.7%");
    expect(exitText(trade({ exit: { reason: "owner", rule: null, level: null, value: null, unit: null, triggered_at: "2026-12-16T05:17:58Z" } }))).toBe("10:47. You used Exit now.");
    expect(exitText(trade({ exit: null }))).toMatch(/did not record which rule/);
    expect(exitText(trade({ closed_at: null, exit: null }))).toBe("Not closed yet.");
  });

  it("writes time, drawdown, index move and slippage", () => {
    expect(whenText(trade())).toBe("10:06 to 10:48");
    expect(whenText(trade({ closed_at: null }))).toBe("10:06 to now");
    expect(whenText(trade({ closed_at: "2026-12-17T05:18:00Z" }))).toBe("Wed 16 Dec 10:06 to Thu 17 Dec 10:48");
    expect(rangeText(trade())).toBe("Best +₹331.50. Biggest fall ₹46.");
    expect(rangeText(trade({ max_gain: null, max_drawdown: null }))).toBe("Not recorded");
    expect(indexText(trade())).toBe("+34 pts (25,712 to 25,746)");
    expect(slippageText(trade())).toBe("−₹26 (fills were worse than planned)");
    expect(slippageText(trade({ slippage: null }))).toBe("Not recorded");
  });

  it("shows the result after charges for a closed trade and the mark for an open one", () => {
    expect(tradeResult(trade())).toEqual({ value: 309.5, note: "Closed by target. +₹331.50 before ₹22 charges" });
    const open = trade({ status: "open", pnl: { gross: 208, charges: null, net: null, realized: 0, unrealized: 208, as_of: null, freshness: "stale", day: null } });
    expect(tradeResult(open)).toEqual({ value: 208, note: "open, price not fresh, before charges" });
  });

  it("writes incidents and splits the review into lines", () => {
    expect(incidentText({ kind: "stage_refusal", reason: "price_outside_band", count: 3, at: null })).toBe("3 times: Stage refusal (price outside band).");
    expect(reviewLines("1 closed trade, ₹201.65 net. Exit reasons: target 1. 0 positions carried.")).toEqual([
      "1 closed trade, ₹201.65 net.",
      "Exit reasons: target 1.",
      "0 positions carried.",
    ]);
  });
});

describe("date ranges", () => {
  const now = new Date("2026-12-16T06:00:00Z");
  it("counts whole IST dates, both ends included", () => {
    expect(rangeFor("7d", now)).toEqual({ from: "2026-12-10", to: "2026-12-16" });
    expect(rangeFor("30d", now).from).toBe("2026-11-17");
    expect(rangeFor("all", now).to).toBe("2026-12-16");
    expect(rangeForPeriod("day", now)).toEqual({ from: "2026-12-16", to: "2026-12-16" });
    expect(rangeForPeriod("year", now).from).toBe("2025-12-17");
    expect(rangeForPeriod(null, now)).toEqual(rangeFor("30d", now));
  });
  it("uses the IST day, not the UTC day", () => {
    expect(rangeFor("7d", new Date("2026-12-15T20:00:00Z")).to).toBe("2026-12-16");
  });
});

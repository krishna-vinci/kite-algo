import { describe, expect, it } from "vitest";

import { missedRun, needsStatus, runMessage, strategyResult, strategyStatus } from "./overview";
import { DAILY_SCHEDULE, strategyOverview } from "@/tests/strategy-overview";
import { codeRowV2 } from "@/tests/strategy-v2";

const NOW = new Date("2026-12-08T12:00:00Z");
const run = strategyOverview().last_run!;
const bees = { symbol: "NIFTYBEES", exchange: "NSE", product: "CNC", quantity: 2, average_price: 290 };

describe("strategyStatus", () => {
  it("says when a scheduled strategy runs next", () => {
    const status = strategyStatus(strategyOverview({ schedule: DAILY_SCHEDULE }), NOW);
    expect(status).toMatchObject({ kind: "scheduled", sentence: "Next run tomorrow, 9:30 am." });
  });

  it("puts an unknown order result above everything else, even when switched off", () => {
    const status = strategyStatus(strategyOverview({ enabled: false, unresolved: 1, awaiting_approval: 1 }), NOW);
    expect(status.kind).toBe("attention");
    expect(status.sentence).toMatch(/result of one order is not known/);
  });

  it("does not let a switched-off strategy hide what it holds", () => {
    expect(strategyStatus(strategyOverview({ enabled: false }), NOW).kind).toBe("off");
    expect(strategyStatus(strategyOverview({ enabled: false, holding: [bees] }), NOW)).toMatchObject({
      kind: "attention",
      sentence: "Switched off, but it still holds 2 NIFTYBEES.",
    });
  });

  it("shows the reason a run crashed", () => {
    const status = strategyStatus(
      strategyOverview({
        schedule: DAILY_SCHEDULE,
        last_run: {
          ...run,
          status: "recovery_required",
          replacement_blocked: true,
          last_line: "hosted child failed: KiteAlgoWorkerError: Instrument not found",
        },
      }),
      NOW,
    );
    expect(status.kind).toBe("attention");
    expect(status.sentence).toBe("The last run stopped with an error: Instrument not found");
  });

  it("reports a refused order only while the strategy is meant to keep trading", () => {
    const refused = {
      last_request: { status: "refused", refusal_code: "MARGIN_INSUFFICIENT", at: null, job_id: "j-1" },
    };
    expect(strategyStatus(strategyOverview({ ...refused, schedule: DAILY_SCHEDULE }), NOW).sentence).toMatch(
      /not enough cash/,
    );
    expect(strategyStatus(strategyOverview(refused), NOW).kind).toBe("idle");
  });

  it("does not invite an approval after the run behind it crashed", () => {
    const status = strategyStatus(strategyOverview({ awaiting_approval: 1, last_run: { ...run, status: "failed" } }), NOW);
    expect(status.kind).toBe("attention");
    expect(status.sentence).toMatch(/cannot be approved now/);
    expect(status.href).not.toBe("/strategies/approvals");
  });

  it("takes a real need from the live row, never a plain approval", () => {
    expect(needsStatus(codeRowV2({ needs_action: { code: "EXIT_STUCK", text: "The exit has not finished." } }))).toMatchObject({
      kind: "attention", sentence: "The exit has not finished.",
    });
    expect(needsStatus(codeRowV2({ needs_action: { code: "APPROVAL_WAITING", text: "x" } }))).toBeNull();
    expect(needsStatus(undefined)).toBeNull();
  });

  it("never calls a paused schedule scheduled", () => {
    const status = strategyStatus(strategyOverview({ schedule: { ...DAILY_SCHEDULE, paused: true } }), NOW);
    expect(status).toMatchObject({ kind: "idle", label: "Paused" });
  });
});

describe("missedRun", () => {
  const skipped = (skip_reason: string, due_at = "2026-12-08T04:30:00+00:00") =>
    strategyOverview({
      schedule: { ...DAILY_SCHEDULE, last_occurrence: { due_at, status: "skipped", skip_reason } },
    });

  it("ignores market holidays and runs that were caught up later", () => {
    expect(missedRun(skipped("market_holiday"))).toBeNull();
    expect(missedRun(skipped("misfire_beyond_grace", "2026-12-07T04:00:00+00:00"))).toBeNull();
  });

  it("explains a run the app slept through", () => {
    expect(missedRun(skipped("misfire_beyond_grace"))).toBe("the app was not running at that time");
  });
});

describe("strategyResult", () => {
  it("adds the open part to closed trades", () => {
    const strategy = strategyOverview({ fills: 3, realized_pnl: 10, holding: [bees] });
    expect(strategyResult(strategy, new Map([["NIFTYBEES", 295]]))).toEqual({ value: 20, complete: true });
  });

  it("says the result is partial without a price, and unknown when trades do not pair up", () => {
    const strategy = strategyOverview({ fills: 3, realized_pnl: 10, holding: [bees] });
    expect(strategyResult(strategy, new Map())).toEqual({ value: 10, complete: false });
    expect(strategyResult({ ...strategy, realized_pnl: null }, new Map())).toBeNull();
  });
});

it("turns a log line into a sentence without internal ids", () => {
  expect(runMessage("[nifty-trend] no order: history is old")).toBe("No order: history is old");
  expect(runMessage("request 3159645e-0283-4bec-bdd8-7beec199b9a5 is executed")).toBe("Request is executed");
  expect(runMessage("")).toBeNull();
});

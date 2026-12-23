import { describe, expect, it } from "vitest";

import {
  archiveAction,
  dockRows,
  exitOrders,
  filterRows,
  legName,
  nearestExitText,
  rowActions,
  sortRows,
  rowDetail,
  outcomeShort,
  needsYou,
  stateView,
  stripFigures,
  tabCounts,
} from "@/features/strategies/lib/v2-model";
import { codeRowV2, leg, lowerRule, strategyRowV2 } from "@/tests/strategy-v2";

const done = strategyRowV2({ strategy_id: "done", tab: "done", state: "done", holdings: [], holds_text: "", outcome_text: "Target +₹331", nearest_exit: null, pnl: { today: 331, total: 331, realized: 331, unrealized: 0, as_of: null } });
const waiting = strategyRowV2({
  strategy_id: "wait",
  state: "waiting_approval",
  holdings: [],
  holds_text: "",
  pnl: { today: null, total: null, realized: null, unrealized: null, as_of: null },
  pending_approval: { request_id: "req_1", summary: "Buys 25900 CE.", max_loss_inr: 3120 },
  needs_action: { code: "APPROVAL_WAITING", text: "Waiting." },
});
const paper = codeRowV2({ strategy_id: "paper", mode: "paper", pnl: { today: -0.4, total: -1.5, realized: 0, unrealized: -1.5, as_of: null } });

describe("list tabs and filters", () => {
  const rows = [strategyRowV2(), codeRowV2(), paper, waiting, done, strategyRowV2({ strategy_id: "old", tab: "archived", archived_at: "2026-12-15T05:00:00Z", holdings: [] })];

  it("counts each tab after the filters", () => {
    expect(tabCounts(rows)).toEqual({ active: 4, scheduled: 0, paused: 0, done: 1, archived: 1 });
    expect(tabCounts(filterRows(rows, "practice", "all")).active).toBe(1);
    expect(tabCounts(filterRows(rows, "live", "code")).active).toBe(1);
    expect(filterRows(rows, "all", "options_trade").every((row) => row.type === "options_trade")).toBe(true);
  });

  it("puts a stuck action first, then real money, then the biggest mover", () => {
    const stuck = codeRowV2({ strategy_id: "stuck", needs_action: { code: "EXIT_STUCK", text: "x" }, pnl: { today: 1, total: 1, realized: 0, unrealized: 1, as_of: null } });
    const ordered = sortRows([paper, codeRowV2({ pnl: { today: -29, total: -16, realized: 0, unrealized: -16, as_of: null } }), strategyRowV2(), waiting, stuck]);
    expect(ordered.map((row) => row.strategy_id)).toEqual(["stuck", "hs_condor", "hs_trend", "wait", "paper"]);
  });
});

describe("summary strip", () => {
  it("sums real-money rows, counts approvals separately and leaves out archived and unknown results", () => {
    const strip = stripFigures([strategyRowV2(), codeRowV2(), waiting, paper, done, strategyRowV2({ strategy_id: "old", tab: "archived", pnl: { today: 999, total: 999, realized: 0, unrealized: 0, as_of: null } })], "all");
    expect(strip.scope).toBe("live");
    expect(strip.pnlToday).toBe(208 - 29 + 331);
    expect(strip.holding).toBe(2);
    expect(strip.approvals).toBe(1);
    expect(strip.needsAction).toBe(0);
    expect(strip.unknown).toBe(0);
  });

  it("follows the practice filter and counts rows whose result is not known", () => {
    const unknown = codeRowV2({ strategy_id: "u", mode: "paper", pnl: { today: null, total: null, realized: null, unrealized: null, as_of: null } });
    const strip = stripFigures([paper, unknown, strategyRowV2()], "practice");
    expect(strip.scope).toBe("practice");
    expect(strip.pnlToday).toBeCloseTo(-0.4);
    expect(strip.unknown).toBe(1);
  });

  it("counts a stuck exit under needs action", () => {
    expect(stripFigures([codeRowV2({ needs_action: { code: "EXIT_STUCK", text: "x" } })], "all").needsAction).toBe(1);
  });
});

describe("state words", () => {
  it("uses one short word per state", () => {
    expect(stateView(strategyRowV2()).label).toBe("Holding");
    expect(stateView(strategyRowV2({ state: "done" })).label).toBe("Done");
    expect(stateView(strategyRowV2({ state: "exiting" }))).toEqual({ label: "Exiting", tone: "wait" });
    expect(stateView(strategyRowV2({ state: "error" })).tone).toBe("red");
    expect(stateView(waiting).label).toBe("Waiting");
  });

  it("keeps the sentences for the tooltip: next run for scheduled rows, what needs you, details", () => {
    const scheduled = codeRowV2({ tab: "scheduled", state: "scheduled", holdings: [] });
    expect(rowDetail(scheduled)).toBe("Next run tomorrow 09:30.\nLast run 09:30: no order needed, holding 6");
    expect(rowDetail(codeRowV2())).toContain("Holds: 6 NIFTYBEES");
    expect(rowDetail(codeRowV2({ needs_action: { code: "EXIT_STUCK", text: "The exit has not finished." } }))).toContain("Needs you: The exit has not finished.");
  });

  it("gives a finished row one short outcome, or none", () => {
    expect(outcomeShort({ outcome_text: "Target +₹331", raw_error: null })).toBe("Target +₹331");
    expect(outcomeShort({ outcome_text: "Closed", raw_error: null })).toBe("Closed");
    expect(outcomeShort({ outcome_text: "Finished.", raw_error: null })).toBe("");
    expect(outcomeShort({ outcome_text: "The broker rejected the order.", raw_error: "ORDER_REJECTED" })).toBe("Stopped");
  });

  it("counts only a real need: never an approval, a finished or an archived row", () => {
    const stuck = { code: "EXIT_STUCK", text: "x" };
    expect(needsYou({ tab: "active", needs_action: stuck })).toBe(true);
    expect(needsYou({ tab: "done", needs_action: stuck })).toBe(false);
    expect(needsYou({ tab: "archived", needs_action: stuck })).toBe(false);
    expect(needsYou({ tab: "active", needs_action: { code: "APPROVAL_WAITING", text: "x" } })).toBe(false);
  });

  it("writes the nearest exit as its label, level and distance", () => {
    expect(nearestExitText(lowerRule)).toBe("Range lower 25,733, 45 pts away");
    expect(nearestExitText({ ...lowerRule, level: 330, unit: "inr", label: "Target", distance_text: "₹120 to go" })).toBe("Target ₹330, ₹120 to go");
    expect(nearestExitText(null)).toBe("");
  });
});

describe("row buttons", () => {
  it("offers Exit now, Pause and Edit exits on an open options trade", () => {
    const actions = rowActions(strategyRowV2());
    expect(actions).toMatchObject({ exit: true, pause: "pause", edit: "exits", approve: false });
    expect(actions.archive.enabled).toBe(false);
    expect(actions.archive.reason).toMatch(/Exit first/);
  });

  it("offers Resume when the schedule is off, and nothing about a schedule when there is none", () => {
    expect(rowActions(strategyRowV2({ schedule_enabled: false })).pause).toBe("resume");
    expect(rowActions(strategyRowV2({ schedule_enabled: null })).pause).toBeNull();
  });

  it("sends a code strategy to its own settings, not the exits sheet", () => {
    expect(rowActions(codeRowV2()).edit).toBe("settings");
  });

  it("offers only Approve and Reject while a trade waits", () => {
    expect(rowActions(waiting)).toMatchObject({ approve: true, reject: true, exit: false, pause: null });
  });

  it("offers Reject but not Approve when the run behind a request is gone", () => {
    const stale = { ...waiting, blocked_approvals: { req_1: "The run stopped." }, needs_action: { code: "APPROVAL_STALE", text: "The run stopped." } };
    expect(rowActions(stale)).toMatchObject({ approve: false, reject: true });
    expect(needsYou(stale)).toBe(true);
    expect(stripFigures([stale], "all")).toMatchObject({ approvals: 0, needsAction: 1 });
    expect(rowDetail(stale).match(/The run stopped\./g)).toHaveLength(1);
  });

  it("keeps Exit now while a trade waits on a strategy that holds something", () => {
    const holding = strategyRowV2({ pending_approval: waiting.pending_approval });
    expect(rowActions(holding)).toMatchObject({ approve: true, reject: true, exit: true });
  });

  it("offers Unarchive on archived rows and the journal on done rows", () => {
    expect(rowActions(strategyRowV2({ tab: "archived", holdings: [] })).unarchive).toBe(true);
    expect(rowActions(done)).toMatchObject({ journal: true, exit: false });
  });

  it("allows archive only when the strategy is flat and has no run going", () => {
    expect(archiveAction(done).enabled).toBe(true);
    expect(archiveAction({ ...done, has_active_job: true }).reason).toMatch(/run is going/);
    expect(archiveAction({ ...done, state: "exiting" }).enabled).toBe(false);
  });
});

describe("dock rows and exit orders", () => {
  it("lists holding or running rows, real money first, and not a row waiting for approval", () => {
    expect(dockRows([paper, waiting, done, strategyRowV2()]).map((row) => row.strategy_id)).toEqual(["hs_condor", "paper"]);
  });

  it("buys the shorts back first, then sells the longs", () => {
    const orders = exitOrders(strategyRowV2().holdings);
    expect(orders.map((order) => `${order.action} ${order.symbol}`)).toEqual([
      "Buy back NIFTY26D2226000CE",
      "Buy back NIFTY26D2225600PE",
      "Sell NIFTY26D2226100CE",
      "Sell NIFTY26D2225500PE",
    ]);
    expect(orders[0].quantity).toBe(65);
  });

  it("names a leg by strike and kind", () => {
    expect(legName(leg())).toBe("Sold 26000 CE");
    expect(legName({ symbol: "NIFTYBEES", quantity: 6 })).toBe("Bought NIFTYBEES");
  });
});

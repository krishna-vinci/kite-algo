import { describe, expect, it } from "vitest";

import { ApiClientError } from "@/lib/api/client";
import {
  changeSentence,
  changedKeys,
  checkForm,
  errorCode,
  hasErrors,
  istMinutes,
  spotFromRules,
  toExits,
  toForm,
} from "@/features/strategies/lib/exits";
import type { OptionExits } from "@/lib/owner/strategies-v2";
import { lowerRule } from "@/tests/strategy-v2";

const exits: OptionExits = {
  index_lower: 25733,
  index_upper: 25836,
  premium_stop_pct: 100,
  premium_target_pct: 80,
  trailing_pct: { activate_pct: 80, giveback_pct: 30 },
  time_exit: "12:30",
  max_loss_inr: 3000,
};
const context = { spot: 25778, nowMinutes: 11 * 60 + 31 };

describe("exit form", () => {
  it("round-trips the exits through text fields", () => {
    expect(toExits(toForm(exits))).toEqual(exits);
  });

  it("switches a rule off when its field is emptied, and drops trailing unless it has both numbers", () => {
    const form = { ...toForm(exits), premium_stop_pct: "", trail_giveback: "" };
    const body = toExits(form);
    expect(body.premium_stop_pct).toBeNull();
    expect(body.trailing_pct).toBeNull();
    expect(body.index_lower).toBe(25733);
  });

  it("accepts the rules as they are", () => {
    expect(hasErrors(checkForm(toForm(exits), context))).toBe(false);
  });

  it("keeps the limits on either side of the index", () => {
    const low = checkForm({ ...toForm(exits), index_lower: "25800" }, context);
    expect(low.index_lower.error).toMatch(/below the index now \(25,778\)/);
    const high = checkForm({ ...toForm(exits), index_upper: "25700" }, context);
    expect(high.index_upper.error).toMatch(/above the index now/);
    const crossed = checkForm({ ...toForm(exits), index_lower: "25700", index_upper: "25690" }, { spot: null, nowMinutes: 0 });
    expect(crossed.index_lower.error).toMatch(/below the upper level/);
  });

  it("says how far the limit sits from the index", () => {
    expect(checkForm(toForm(exits), context).index_lower.hint).toBe("45 pts below the index now.");
  });

  it("asks for both trailing numbers or neither", () => {
    const checks = checkForm({ ...toForm(exits), trail_giveback: "" }, context);
    expect(checks.trail_giveback.error).toMatch(/both trailing fields/);
  });

  it("refuses a time that is not later today, and a percentage out of range", () => {
    expect(checkForm({ ...toForm(exits), time_exit: "11:00" }, context).time_exit.error).toMatch(/after now \(11:31\)/);
    expect(checkForm({ ...toForm(exits), time_exit: "12:30" }, context).time_exit.hint).toBe("59 min from now.");
    expect(checkForm({ ...toForm(exits), premium_target_pct: "150" }, context).premium_target_pct.error).toBe("Use 1 to 100.");
    expect(checkForm({ ...toForm(exits), trail_giveback: "100" }, context).trail_giveback.error).toBe("Use 1 to 99.");
    expect(checkForm({ ...toForm(exits), max_loss_inr: "0" }, context).max_loss_inr.error).toBe("At least ₹1.");
  });

  it("lists what changed and writes it as one sentence", () => {
    const base = toForm(exits);
    const draft = { ...base, index_lower: "25700", time_exit: "" };
    expect(changedKeys(base, draft)).toEqual(["index_lower", "time_exit"]);
    expect(changeSentence(base, draft)).toBe("Range lower 25,733 to 25,700, Time exit 12:30 IST to Off");
  });

  it("reads the index now from the rule that is measured against it", () => {
    expect(spotFromRules([lowerRule])).toBe(25778);
    expect(spotFromRules([{ ...lowerRule, unit: "inr" }])).toBeNull();
  });

  it("reads minutes after midnight in IST", () => {
    expect(istMinutes(new Date("2026-12-16T06:01:00Z"))).toBe(11 * 60 + 31);
  });

  it("reads the code of a v2 error", () => {
    const error = new ApiClientError(409, { detail: { code: "OPTION_EXITS_STALE", message: "Reload them." } });
    expect(errorCode(error)).toBe("OPTION_EXITS_STALE");
    expect(errorCode(new Error("x"))).toBeNull();
  });
});

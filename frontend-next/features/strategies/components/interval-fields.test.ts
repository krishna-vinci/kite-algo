import { describe, expect, it } from "vitest";

import { intervalPayload, intervalProblem } from "./interval-fields";
import { scheduleCadenceLabel } from "../lib/format";

const draft = { atTime: "09:20", windowEnd: "15:10", intervalMinutes: "5" };

describe("every few minutes", () => {
  it("accepts a normal day and names what is wrong otherwise", () => {
    expect(intervalProblem(draft)).toBeNull();
    expect(intervalProblem({ ...draft, intervalMinutes: "0" })).toMatch(/1 minute/);
    expect(intervalProblem({ ...draft, windowEnd: "09:00" })).toMatch(/last run/);
    expect(intervalProblem({ ...draft, atTime: "9:20" })).toMatch(/09:20/);
  });

  it("sends numbers and reads back in plain words", () => {
    expect(intervalPayload(draft)).toEqual({ at_time: "09:20", window_end: "15:10", interval_minutes: 5 });
    expect(
      scheduleCadenceLabel({ schedule_kind: "interval", timezone: "Asia/Kolkata", ...intervalPayload(draft) }),
    ).toBe("Every 5 minutes from 09:20 to 15:10 on market days");
  });
});

import { describe, expect, it } from "vitest";

import { sessionState } from "@/features/market/lib/market-hours";

// 2026-12-14 is a Monday. 03:45Z is 09:15 IST.
describe("sessionState", () => {
  it("is open from 09:15 to 15:30 IST on weekdays and counts down to the close", () => {
    expect(sessionState(new Date("2026-12-14T03:44:00Z")).open).toBe(false);
    const open = sessionState(new Date("2026-12-14T03:45:00Z"));
    expect(open.open).toBe(true);
    expect(open.msToClose).toBe(6 * 3_600_000 + 15 * 60_000);
    expect(sessionState(new Date("2026-12-14T10:00:00Z")).open).toBe(false);
  });

  it("is closed at weekends", () => {
    expect(sessionState(new Date("2026-12-13T06:00:00Z")).open).toBe(false);
  });

  it("lets the server veto a holiday but never open a closed session", () => {
    expect(sessionState(new Date("2026-12-14T06:00:00Z"), true).open).toBe(false);
    expect(sessionState(new Date("2026-12-14T06:00:00Z"), false).open).toBe(true);
    expect(sessionState(new Date("2026-12-14T12:00:00Z"), false).open).toBe(false);
  });
});

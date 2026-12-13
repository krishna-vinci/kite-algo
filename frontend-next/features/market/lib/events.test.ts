import { describe, expect, it } from "vitest";

import { eventFigures, eventPeriod, eventValue, upcomingEvents } from "@/features/market/lib/events";
import type { CalendarEvent } from "@/features/market/types";

function event(over: Partial<CalendarEvent>): CalendarEvent {
  return {
    id: 1, time: "2026-12-14T05:00:00Z", time_exact: true, period: null, country: "IN", currency: "INR", name: "CPI",
    importance: "high", unit: "%", multiplier: null, digits: 1, actual: null, forecast: 5.1, previous: 5.5, revised_previous: null, ...over,
  };
}

describe("calendar events", () => {
  it("writes figures with their unit and leaves missing ones out", () => {
    expect(eventValue(5.1, event({}))).toBe("5.1%");
    expect(eventValue(215, event({ unit: "USD", multiplier: "thousand", digits: 0 }))).toBe("215K USD");
    expect(eventValue(null, event({}))).toBe("–");
    expect(eventFigures(event({}))).toBe("fc 5.1% · prev 5.5%");
    expect(eventFigures(event({ actual: 5.2 }))).toBe("act 5.2% · fc 5.1% · prev 5.5%");
  });

  it("reads the source's unit and multiplier words", () => {
    const base = { currency: "USD", digits: 2 };
    expect(eventValue(16.83, { ...base, unit: "percent", multiplier: "none" })).toBe("16.83%");
    expect(eventValue(215, { ...base, unit: "USD", multiplier: "thousand", digits: 0 })).toBe("215K USD");
    expect(eventValue(4.2, { ...base, unit: "USD", multiplier: "billion", digits: 1 })).toBe("4.2B USD");
    expect(eventValue(3.5, { ...base, unit: "none", multiplier: "million", digits: 1 })).toBe("3.5M");
    expect(eventValue(12.29, { ...base, unit: "percent", multiplier: "none" })).not.toMatch(/none|percent/);
  });

  it("shows the reference period as a month", () => {
    expect(eventPeriod("2026-11-01T00:00:00Z")).toBe("Nov");
    expect(eventPeriod("2026-11")).toBe("Nov");
    expect(eventPeriod("Q3")).toBe("Q3");
    expect(eventPeriod(null)).toBe("");
  });

  it("keeps today and later, and names the next event when today is empty", () => {
    const now = new Date("2026-12-14T06:00:00Z");
    const events = [
      event({ id: 1, time: "2026-12-13T05:00:00Z" }),
      event({ id: 2, time: "2026-12-14T05:00:00Z" }),
      event({ id: 3, time: "2026-12-16", time_exact: false, name: "RBI policy" }),
    ];
    const view = upcomingEvents(events, now);
    expect(view.upcoming.map((e) => e.id)).toEqual([2, 3]);
    expect(view.today).toBe(1);
    expect(view.next).toBeNull();
    const empty = upcomingEvents(events.slice(2), now);
    expect(empty.today).toBe(0);
    expect(empty.next?.name).toBe("RBI policy");
  });
});

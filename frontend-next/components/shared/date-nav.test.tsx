import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DateNav, type DateNavView } from "./date-nav";

const onChange = vi.fn();

function click(date: string, view: DateNavView, button: string) {
  render(<DateNav date={date} view={view} onChange={onChange} />);
  fireEvent.click(screen.getByRole("button", { name: button }));
  return onChange.mock.lastCall?.[0];
}

beforeEach(() => {
  onChange.mockReset();
  vi.useFakeTimers({ toFake: ["Date"] });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllEnvs();
});

describe("DateNav", () => {
  it.each([
    // [instant, day in India]
    ["2026-12-31T18:29:59Z", "2026-12-31"], // 23:59:59 IST
    ["2026-12-31T18:30:00Z", "2027-01-01"], // 00:00 IST
    ["2026-12-31T23:59:00Z", "2027-01-01"], // 05:29 IST
    ["2027-01-01T00:00:00Z", "2027-01-01"], // 05:30 IST
  ])("at %s, Today is %s on any device", (instant, today) => {
    vi.setSystemTime(new Date(instant));
    for (const zone of ["UTC", "America/New_York", "Asia/Kolkata", "Pacific/Auckland"]) {
      vi.stubEnv("TZ", zone);
      expect(click("2026-06-15", "day", "Go to today")).toBe(today);
      cleanup();
      render(<DateNav date={today} view="day" onChange={onChange} />);
      expect(screen.getByRole("button", { name: "Go to today" })).toBeDisabled();
      cleanup();
    }
  });

  it.each<[string, DateNavView, string, string]>([
    ["2027-01-01", "day", "Previous", "2026-12-31"],
    ["2026-12-31", "day", "Next", "2027-01-01"],
    ["2026-12-30", "week", "Next", "2027-01-06"],
    ["2027-01-15", "month", "Previous", "2026-12-15"],
    ["2026-12-15", "month", "Next", "2027-01-15"],
    // A shorter month is never skipped.
    ["2027-01-31", "month", "Next", "2027-02-28"],
    ["2027-03-31", "month", "Previous", "2027-02-28"],
    ["2028-02-29", "year", "Next", "2029-02-28"],
  ])("steps %s by %s, %s, to %s", (date, view, button, expected) => {
    expect(click(date, view, button)).toBe(expected);
  });
});

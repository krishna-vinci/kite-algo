import { describe, expect, it } from "vitest";

import { dayAndTime, dayName, rupees, signedPercent, signedRupees } from "./format";

describe("money", () => {
  it("groups the Indian way and keeps the sign in front", () => {
    expect(rupees(248599.92, 0)).toBe("₹2,48,600");
    expect(signedRupees(-1.04)).toBe("−₹1.04");
    expect(signedRupees(1629)).toBe("+₹1,629");
  });

  it("never prints a signed zero or a made-up number", () => {
    expect(signedRupees(0)).toBe("₹0");
    expect(signedRupees(-0.001)).toBe("₹0.00");
    expect(signedPercent(-0.001)).toBe("0.00%");
    expect(rupees(null)).toBe("Not known");
  });
});

describe("IST days", () => {
  const now = new Date("2026-12-08T19:00:00Z"); // 00:30 on 9 December in India

  it("uses the Indian calendar day", () => {
    expect(dayName("2026-12-09T04:00:00Z", now)).toBe("today");
    expect(dayAndTime("2026-12-08T07:22:00Z", now)).toBe("yesterday, 12:52 pm");
    expect(dayName("2026-12-11T04:00:00Z", now)).toBe("Fri 11 Dec");
  });
});

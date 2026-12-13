import { describe, expect, it } from "vitest";

import {
  ageLabel,
  arrow,
  arrowPercent,
  clock,
  num,
  oiCompact,
  percent,
  pts,
  points,
  price,
  signed,
  signedOi,
  sigmaZ,
  timeLeft,
  whole,
} from "@/features/market/lib/format";

describe("market number formatting", () => {
  it("groups in the Indian style with fixed decimals", () => {
    expect(price(24812.35)).toBe("24,812.35");
    expect(whole(1234567)).toBe("12,34,567");
    expect(num(0.5, 2)).toBe("0.50");
  });

  it("always shows a sign on changes and uses a real minus", () => {
    expect(signed(142.6)).toBe("+142.60");
    expect(signed(-88.45)).toBe("−88.45");
    expect(signed(0)).toBe("0.00");
    expect(signed(-0.001)).toBe("0.00");
    expect(points(1.84)).toBe("+1.8");
    expect(pts(50)).toBe("+50.0 pts");
    expect(pts(-16.64)).toBe("−16.6 pts");
    expect(pts(null)).toBe("–");
    expect(points(-12.04)).toBe("−12.0");
    expect(percent(0.583)).toBe("+0.58%");
    expect(percent(-2.26)).toBe("−2.26%");
  });

  it("marks direction with an arrow as well as colour", () => {
    expect(arrow(0.4)).toBe("▲");
    expect(arrow(-0.4)).toBe("▼");
    expect(arrow(0)).toBe("");
    expect(arrowPercent(-0.17)).toBe("▼0.17%");
    expect(arrowPercent(0.58)).toBe("▲0.58%");
  });

  it("shows unknown values as a dash, never zero", () => {
    expect(price(null)).toBe("–");
    expect(percent(undefined)).toBe("–");
    expect(signed(Number.NaN)).toBe("–");
  });

  it("writes open interest in lakh and crore", () => {
    expect(oiCompact(1_820_000)).toBe("18.2L");
    expect(oiCompact(12_000_000)).toBe("1.20Cr");
    expect(oiCompact(4500)).toBe("4,500");
    expect(signedOi(940_000)).toBe("+9.4L");
    expect(signedOi(-210_000)).toBe("−2.1L");
    expect(signedOi(0)).toBe("0");
  });

  it("writes sigma and time left", () => {
    expect(sigmaZ(0.94)).toBe("+0.9σ");
    expect(sigmaZ(-1.46)).toBe("−1.5σ");
    expect(timeLeft(3 * 3_600_000 + 12 * 60_000 + 59_000)).toBe("03:12");
    expect(timeLeft(-5)).toBe("00:00");
  });

  it("says how old a value is", () => {
    const now = new Date("2026-12-14T10:00:00Z");
    expect(ageLabel("2026-12-14T09:59:18Z", now)).toBe("42 s old");
    expect(ageLabel("2026-12-14T09:55:00Z", now)).toBe("5 min old");
    expect(ageLabel("2026-12-14T09:59:58Z", now, 30)).toBe("");
    expect(ageLabel("2026-12-14T04:00:00Z", now)).toBe("as of 09:30");
    expect(ageLabel("2026-12-11T10:00:00Z", now)).toBe("as of 11 Dec 15:30");
    expect(ageLabel(undefined, now)).toBe("");
  });

  it("reads the clock in IST", () => {
    expect(clock("2026-12-14T10:00:00Z")).toBe("15:30");
  });
});

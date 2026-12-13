import { describe, expect, it } from "vitest";

import { barDate, isIntraday, nextInterval, parseInterval, previousDay, rangeRequest, referenceDay, tickLabel, toChartBars } from "@/features/market/lib/candles";
import type { Candle } from "@/features/market/types";

const bar = (t: string, o: number | null, h: number, l: number, c: number): Candle => ({ t, o, h, l, c, v: 0 });

describe("candles", () => {
  it("shifts time to IST wall clock for the chart and back", () => {
    const [first] = toChartBars([bar("2026-12-14T09:15:00+05:30", 1, 2, 0.5, 1.5)]);
    expect(first.time).toBe(Date.parse("2026-12-14T09:15:00Z") / 1000);
    expect(barDate(first).toISOString()).toBe("2026-12-14T03:45:00.000Z");
  });

  it("drops incomplete and duplicate bars", () => {
    const bars = toChartBars([
      bar("2026-12-14T09:15:00+05:30", 1, 2, 0.5, 1.5),
      bar("2026-12-14T09:15:00+05:30", 1, 2, 0.5, 1.6),
      bar("2026-12-14T09:20:00+05:30", null, 2, 0.5, 1.5),
      bar("2026-12-14T09:25:00+05:30", 1, 2, 0.5, 1.7),
    ]);
    expect(bars.map((b) => b.close)).toEqual([1.5, 1.7]);
  });

  it("finds the last session before today", () => {
    const daily = [bar("2026-12-10T00:00:00+05:30", 1, 10, 5, 7), bar("2026-12-11T00:00:00+05:30", 1, 12, 6, 9), bar("2026-12-14T00:00:00+05:30", 1, 13, 8, 12)];
    expect(previousDay(daily, new Date("2026-12-14T06:00:00Z"))).toEqual({ high: 12, low: 6, close: 9, date: "2026-12-11" });
    expect(previousDay([], new Date())).toBeNull();
  });

  it("cycles and parses intervals", () => {
    expect(nextInterval("1D")).toBe("1M");
    expect(nextInterval("1M")).toBe("1Y");
    expect(nextInterval("1Y")).toBe("1m");
    expect(parseInterval("1Y")).toBe("1Y");
    expect(nextInterval("5m")).toBe("15m");
    expect(parseInterval("1h")).toBe("1h");
    expect(parseInterval("2h")).toBe("5m");
  });

  it("labels axis ticks in IST without stray numbers", () => {
    const t = Date.parse("2026-12-11T09:15:00Z") / 1000;
    expect(tickLabel(t, "time")).toBe("09:15");
    expect(tickLabel(t, "day")).toBe("11 Dec");
  });

  it("uses the prior session while open and the latest session once closed", () => {
    const daily = [bar("2026-12-10T00:00:00+05:30", 1, 10, 5, 7), bar("2026-12-11T00:00:00+05:30", 1, 12, 6, 9)];
    const saturday = new Date("2026-12-12T06:00:00Z");
    expect(referenceDay(daily, saturday, false)).toMatchObject({ high: 12, label: "Fri", date: "2026-12-11" });
    const fridayOpen = new Date("2026-12-11T06:00:00Z");
    expect(referenceDay(daily, fridayOpen, true)).toMatchObject({ high: 10, label: "Prev" });
    expect(referenceDay([], saturday, false)).toBeNull();
  });

  it("turns 1M and 1Y into daily candles over a date window", () => {
    const now = new Date("2026-12-14T06:00:00Z");
    expect(rangeRequest("5m", now)).toEqual({ interval: "5m" });
    expect(rangeRequest("1D", now)).toEqual({ interval: "1D" });
    expect(rangeRequest("1M", now)).toEqual({ interval: "1D", from: "2026-11-13" });
    expect(rangeRequest("1Y", now)).toEqual({ interval: "1D", from: "2025-12-13" });
    expect(isIntraday("15m")).toBe(true);
    expect(isIntraday("1M")).toBe(false);
  });
});

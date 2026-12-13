import type { Candle, CandleInterval, ChartRange } from "@/features/market/types";

const IST_OFFSET_S = 19_800;

/** Epoch seconds shifted by +5:30, so the chart (which prints UTC) shows IST wall-clock time. */
export function chartTime(iso: string): number {
  return Math.floor(new Date(iso).getTime() / 1000) + IST_OFFSET_S;
}

/** The moment a chart bar starts, as a real Date. */
export function barDate(bar: { time: number }): Date {
  return new Date((bar.time - IST_OFFSET_S) * 1000);
}

export type ChartBar = { time: number; open: number; high: number; low: number; close: number };

/** Complete bars only, oldest first, one per time stamp. */
export function toChartBars(candles: Candle[]): ChartBar[] {
  const bars: ChartBar[] = [];
  let last = -Infinity;
  for (const c of candles) {
    if (c.o == null || c.h == null || c.l == null || c.c == null) continue;
    const time = chartTime(c.t);
    if (!Number.isFinite(time) || time <= last) continue;
    last = time;
    bars.push({ time, open: c.o, high: c.h, low: c.l, close: c.c });
  }
  return bars;
}

const IST_DAY = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });

export function istDay(value: string | Date): string {
  return IST_DAY.format(typeof value === "string" ? new Date(value) : value);
}

export type PreviousDay = { high: number; low: number; close: number; date: string };

/** The last daily bar before today (IST). */
export function previousDay(daily: Candle[], now: Date): PreviousDay | null {
  const today = istDay(now);
  for (let i = daily.length - 1; i >= 0; i--) {
    const bar = daily[i];
    const day = bar.t.slice(0, 10);
    if (day < today && bar.h != null && bar.l != null && bar.c != null) {
      return { high: bar.h, low: bar.l, close: bar.c, date: day };
    }
  }
  return null;
}

/** About how many bars make a comfortable first view for each range. */
export const VISIBLE_BARS: Record<ChartRange, number> = {
  "1m": 375,
  "5m": 150,
  "15m": 100,
  "1h": 80,
  "1D": 180,
  "1M": 30,
  "1Y": 260,
};

export const INTERVALS_DEFAULT: ChartRange = "5m";

export const INTERVALS: ChartRange[] = ["1m", "5m", "15m", "1h", "1D", "1M", "1Y"];

export function nextInterval(current: ChartRange): ChartRange {
  return INTERVALS[(INTERVALS.indexOf(current) + 1) % INTERVALS.length];
}

export function parseInterval(value: string | null | undefined): ChartRange {
  return INTERVALS.find((range) => range === value) ?? INTERVALS_DEFAULT;
}

/** 1m to 1h are intraday; 1D, 1M and 1Y are daily candles. */
export function isIntraday(range: ChartRange): boolean {
  return range !== "1D" && range !== "1M" && range !== "1Y";
}

/** The `/api/market/candles` call for a chart range: 1M and 1Y are daily candles over a date window. */
export function rangeRequest(range: ChartRange, now: Date): { interval: CandleInterval; from?: string } {
  if (range === "1M" || range === "1Y") {
    const days = range === "1M" ? 31 : 366;
    return { interval: "1D", from: istDay(new Date(now.getTime() - days * 86_400_000)) };
  }
  return { interval: range };
}

const LONG_NAMES: Record<ChartRange, string> = {
  "1m": "1 minute",
  "5m": "5 minute",
  "15m": "15 minute",
  "1h": "1 hour",
  "1D": "daily",
  "1M": "daily, last month",
  "1Y": "daily, last year",
};

export function intervalName(range: ChartRange): string {
  return LONG_NAMES[range];
}

/** Axis label in IST for a chart time (already shifted +5:30): HH:mm for a time tick, "11 Dec" for a day tick. */
export function tickLabel(time: number, kind: "time" | "day"): string {
  const date = new Date(time * 1000);
  if (kind === "time") {
    return `${String(date.getUTCHours()).padStart(2, "0")}:${String(date.getUTCMinutes()).padStart(2, "0")}`;
  }
  return new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "numeric", month: "short" }).format(date);
}

/** "Fri" for a YYYY-MM-DD date. */
export function weekdayShort(day: string): string {
  return new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short" }).format(new Date(`${day}T12:00:00Z`));
}

export type ReferenceDay = PreviousDay & { label: string };

/**
 * The session whose high, low and close the chart draws. While the market is open that is the
 * prior session ("Prev"). Once closed it is the latest session itself (the reference for the next
 * one), named by its weekday ("Fri").
 */
export function referenceDay(daily: Candle[], now: Date, open: boolean): ReferenceDay | null {
  if (open) {
    const prev = previousDay(daily, now);
    return prev ? { ...prev, label: "Prev" } : null;
  }
  const today = istDay(now);
  for (let i = daily.length - 1; i >= 0; i--) {
    const bar = daily[i];
    const day = bar.t.slice(0, 10);
    if (day <= today && bar.h != null && bar.l != null && bar.c != null) {
      return { high: bar.h, low: bar.l, close: bar.c, date: day, label: weekdayShort(day) };
    }
  }
  return null;
}

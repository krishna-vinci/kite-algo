/** Date ranges for performance and analytics: whole trading dates in IST, both ends included. */

export type RangeKey = "7d" | "30d" | "90d" | "all";

export const RANGES: { value: RangeKey; label: string }[] = [
  { value: "7d", label: "7 days" },
  { value: "30d", label: "30 days" },
  { value: "90d", label: "90 days" },
  { value: "all", label: "All time" },
];

const FIRST_DATE = "2020-01-01";

/** 2026-12-16 for the IST day the instant falls on. */
export function istDate(at: Date): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(at);
}

function minusDays(date: string, days: number): string {
  const [year, month, day] = date.split("-").map(Number);
  const moved = new Date(Date.UTC(year, month - 1, day - days));
  return moved.toISOString().slice(0, 10);
}

export function rangeFor(key: RangeKey, now: Date): { from: string; to: string } {
  const to = istDate(now);
  if (key === "all") return { from: FIRST_DATE, to };
  const days = key === "7d" ? 7 : key === "30d" ? 30 : 90;
  return { from: minusDays(to, days - 1), to };
}

/** The Journal's period control (day, week, month, year, all) as a date range. */
export function rangeForPeriod(period: string | null | undefined, now: Date): { from: string; to: string } {
  const to = istDate(now);
  switch (period) {
    case "day":
      return { from: to, to };
    case "week":
      return rangeFor("7d", now);
    case "year":
      return { from: minusDays(to, 364), to };
    case "since_inception":
      return rangeFor("all", now);
    default:
      return rangeFor("30d", now);
  }
}

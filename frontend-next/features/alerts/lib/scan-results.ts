/** Reading a run's members into rows: rule columns, reasons and a CSV. Pure. */

import type { AlertsScreenerRunMember } from "@/features/alerts/types";

export type ScanCheck = {
  rule: string; name: string; met: boolean | null; value: number | null;
  /** The value with its unit; null for a yes-or-no shape, absent on older runs. */
  shown?: string | null;
  against?: string; limit?: number | null; unwanted?: boolean; on?: string;
  /** Candle size of a rule within the day. */
  candles?: string;
};

export type ResultRow = {
  key: string; symbol: string; close: number | null; dayChange: number | null;
  numbers: Record<string, number>; shown: Record<string, string>; checks: ScanCheck[];
  change: "new" | "continuing" | null; daysListed: number | null; listedSince: string | null;
};

const DAY = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", timeZone: "Asia/Kolkata" });
const TIME = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });
/** A day, or a day and time in India when the moment matters. */
export const momentText = (iso: string) => (iso.includes("T") ? TIME.format(new Date(iso)) : DAY.format(new Date(`${iso}T12:00:00+05:30`)));

/** Which prices a run used: "the 24 Dec close", "prices at 24 Dec, 11:05 (day not finished)". */
export function pricesText(freshness: Record<string, unknown> | null | undefined): string | null {
  const text = (key: string) => (typeof freshness?.[key] === "string" ? (freshness[key] as string) : null);
  const at = text("candle_max_ts");
  if (text("option_expiry") && at) {
    const sessions = freshness?.iv_rank_sessions;
    const rank = typeof sessions === "number" && sessions < 60 ? `, IV rank still building history (${sessions} of 60 days)` : "";
    return `option prices recorded ${momentText(at)}${rank}`;
  }
  const dates = Array.isArray(freshness?.candle_dates) ? (freshness.candle_dates as string[]) : [];
  const today = text("today_so_far");
  const day = today ? `prices at ${momentText(today)} (day not finished)` : dates.length ? `the ${momentText([...dates].sort().at(-1)!)} close` : null;
  const inside = text("intraday_ts");
  return inside ? [day, `candles up to ${momentText(inside)}`].filter(Boolean).join(" and ") : day;
}

const number = (value: unknown) => (typeof value === "number" && Number.isFinite(value) ? value : null);

export function readingText(check: ScanCheck): string | null {
  if (check.shown !== undefined) return check.shown;
  return check.value == null ? null : check.value.toLocaleString("en-IN", { maximumFractionDigits: 2 });
}

/** Rows in rank order, and one column for each different value the rules used. */
export function resultRows(members: AlertsScreenerRunMember[], limit = 24): { rows: ResultRow[]; columns: string[] } {
  const columns: string[] = [];
  const rows = [...members].sort((a, b) => (a.rank ?? Infinity) - (b.rank ?? Infinity) || 0).map((member) => {
    const checks = (Array.isArray(member.values?.checks) ? member.values.checks : []) as ScanCheck[];
    const row: ResultRow = {
      key: member.instrument_key, symbol: member.instrument_key.split(":").pop() ?? member.instrument_key,
      close: number(member.values?.close), dayChange: number(member.values?.change_pct), numbers: {}, shown: {}, checks,
      change: member.change ?? null, daysListed: member.days_listed ?? null, listedSince: member.listed_since ?? null,
    };
    for (const check of checks) {
      const text = readingText(check);
      // The close and the day's change have columns of their own.
      if (text == null || check.value == null || check.name === "Close" || check.name === "Premium" || check.name === "Premium change today" || check.name === "Today's change") continue;
      if (!columns.includes(check.name) && columns.length < limit) columns.push(check.name);
      row.numbers[check.name] ??= check.value;
      row.shown[check.name] ??= text;
    }
    return row;
  });
  return { rows, columns };
}

/** A cell that a spreadsheet reads as text, never as a formula. */
function cell(value: unknown): string {
  if (typeof value === "number") return String(value);
  const text = String(value ?? "");
  const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text;
  return /[",\n]/.test(safe) ? `"${safe.replaceAll('"', '""')}"` : safe;
}

export function resultsCsv(rows: ResultRow[], columns: string[]): string {
  const head = ["Stock", "Close", "Day %", ...columns, "Status", "Listed since", "Why"];
  const body = rows.map((row) => [
    row.key, row.close, row.dayChange, ...columns.map((column) => row.numbers[column]), row.change, row.listedSince,
    row.checks.filter((check) => check.met === !check.unwanted).map((check) => (check.unwanted ? `not: ${check.rule}` : check.rule)).join("; "),
  ]);
  return [head, ...body].map((line) => line.map(cell).join(",")).join("\r\n");
}

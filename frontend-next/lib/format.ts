/** Rupees, percentages and IST times, written the same way on every page. */

const IST = "Asia/Kolkata";

export function rupees(value: number | null | undefined, decimals?: number): string {
  if (value == null || !Number.isFinite(value)) return "Not known";
  const digits = decimals ?? (Math.abs(value) < 1000 && !Number.isInteger(value) ? 2 : 0);
  const amount = Math.abs(value).toLocaleString("en-IN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
  const zero = Number(Math.abs(value).toFixed(digits)) === 0;
  return `${value < 0 && !zero ? "−" : ""}₹${amount}`;
}

/** A price always shows paise. */
export function price(value: number | null | undefined): string {
  return rupees(value, 2);
}

/** A gain or loss always carries its sign, so colour is never the only cue. */
export function signedRupees(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "Not known";
  const text = rupees(value);
  return text.startsWith("−") || /^₹0(\.0+)?$/.test(text) ? text : `+${text}`;
}

export function signedPercent(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "";
  const text = Math.abs(value).toFixed(2);
  if (Number(text) === 0) return "0.00%";
  return `${value < 0 ? "−" : "+"}${text}%`;
}

export function gainClass(value: number | null | undefined): string {
  if (value == null || Math.abs(value) < 0.005) return "text-foreground";
  return value > 0 ? "text-gain" : "text-loss";
}

function parse(value: string | null | undefined): Date | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function dayKey(date: Date): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: IST }).format(date);
}

export function isSameDay(value: string | null | undefined, now: Date): boolean {
  const date = parse(value);
  return date != null && dayKey(date) === dayKey(now);
}

/** "9:30 am" */
export function clockTime(value: string | null | undefined): string {
  const date = parse(value);
  if (!date) return "";
  return new Intl.DateTimeFormat("en-IN", { timeZone: IST, hour: "numeric", minute: "2-digit", hour12: true })
    .format(date)
    .toLowerCase();
}

/** "today", "tomorrow", "yesterday", "Fri 11 Dec" or "30 Sep 2025" */
export function dayName(value: string | null | undefined, now: Date): string {
  const date = parse(value);
  if (!date) return "";
  const days = Math.round((Date.parse(dayKey(date)) - Date.parse(dayKey(now))) / 86_400_000);
  if (days === 0) return "today";
  if (days === 1) return "tomorrow";
  if (days === -1) return "yesterday";
  const near = Math.abs(days) < 300;
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: IST,
    weekday: near ? "short" : undefined,
    day: "numeric",
    month: "short",
    year: near ? undefined : "numeric",
  })
    .format(date)
    .replace(",", "");
}

/** "today, 9:30 am" */
export function dayAndTime(value: string | null | undefined, now: Date): string {
  const day = dayName(value, now);
  return day ? `${day}, ${clockTime(value)}` : "";
}

/** How old something is, from seconds: "12 sec", "4 min", "3 hr", "2 days". */
export function age(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "unknown";
  if (seconds < 60) return `${Math.max(0, Math.round(seconds))} sec`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  if (seconds < 86_400) return `${Math.round(seconds / 3600)} hr`;
  const days = Math.round(seconds / 86_400);
  return `${days} ${days === 1 ? "day" : "days"}`;
}

export function sentenceCase(value: string): string {
  return value ? value.charAt(0).toUpperCase() + value.slice(1) : value;
}

/** A stored code ("partly_filled") as plain words ("Partly filled"). */
export function plainWord(value: string | null | undefined): string {
  const text = String(value ?? "").replace(/[_-]+/g, " ").trim().toLowerCase();
  return sentenceCase(text);
}

export function units(quantity: number): string {
  return Math.abs(quantity).toLocaleString("en-IN");
}

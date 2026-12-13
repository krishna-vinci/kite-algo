/** Market numbers, written the same way everywhere: Indian grouping, a sign on every change. */

const MINUS = "−";
const IST = "Asia/Kolkata";

function finite(value: number | null | undefined): value is number {
  return value != null && Number.isFinite(value);
}

/** 24,812.35 (Indian digit grouping, fixed decimals). */
export function num(value: number | null | undefined, decimals = 2): string {
  if (!finite(value)) return "–";
  const text = Math.abs(value).toLocaleString("en-IN", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  const zero = Number(Math.abs(value).toFixed(decimals)) === 0;
  return `${value < 0 && !zero ? MINUS : ""}${text}`;
}

/** A price: always two decimals. */
export function price(value: number | null | undefined): string {
  return num(value, 2);
}

/** A level or strike: whole rupees. */
export function whole(value: number | null | undefined): string {
  return num(value, 0);
}

/** +142.60 or −88.45. Zero carries no sign. */
export function signed(value: number | null | undefined, decimals = 2): string {
  if (!finite(value)) return "–";
  const text = num(value, decimals);
  if (Number(Math.abs(value).toFixed(decimals)) === 0) return text;
  return value > 0 ? `+${text}` : text;
}

/** Index points: +1.8 */
export function points(value: number | null | undefined, decimals = 1): string {
  return signed(value, decimals);
}

/** +50.0 pts: index points always carry their unit. */
export function pts(value: number | null | undefined, decimals = 1): string {
  return value == null || !Number.isFinite(value) ? "–" : `${signed(value, decimals)} pts`;
}

/** +0.58% */
export function percent(value: number | null | undefined, decimals = 2): string {
  if (!finite(value)) return "–";
  return `${signed(value, decimals)}%`;
}

/** A plain share, no sign: 12.6% */
export function share(value: number | null | undefined, decimals = 1): string {
  if (!finite(value)) return "–";
  return `${num(value, decimals)}%`;
}

export type Direction = "up" | "down" | "flat";

export function direction(value: number | null | undefined): Direction {
  if (!finite(value) || Math.abs(value) < 0.005) return "flat";
  return value > 0 ? "up" : "down";
}

/** Text colour class for a move. Pair it with a sign or arrow. */
export function moveClass(value: number | null | undefined): string {
  const dir = direction(value);
  return dir === "up" ? "text-gain" : dir === "down" ? "text-loss" : "text-muted-foreground";
}

export function arrow(value: number | null | undefined): string {
  const dir = direction(value);
  return dir === "up" ? "▲" : dir === "down" ? "▼" : "";
}

/** ▲0.58% / ▼0.17% (magnitude after the arrow, so the sign is carried by the arrow). */
export function arrowPercent(value: number | null | undefined, decimals = 2): string {
  if (!finite(value)) return "–";
  const mark = arrow(value);
  return `${mark}${num(Math.abs(value), decimals)}%`;
}

/** Open interest in lakh and crore: 18.2L, 1.2Cr. */
export function oiCompact(value: number | null | undefined): string {
  if (!finite(value)) return "–";
  const abs = Math.abs(value);
  const sign = value < 0 ? MINUS : "";
  if (abs >= 1e7) return `${sign}${(abs / 1e7).toFixed(2)}Cr`;
  if (abs >= 1e5) return `${sign}${(abs / 1e5).toFixed(1)}L`;
  return `${sign}${num(abs, 0)}`;
}

export function signedOi(value: number | null | undefined): string {
  if (!finite(value)) return "–";
  if (value === 0) return "0";
  return `${value > 0 ? "+" : ""}${oiCompact(value)}`;
}

/** +0.9σ */
export function sigmaZ(value: number | null | undefined): string {
  if (!finite(value)) return "–";
  return `${signed(value, 1)}σ`;
}

/** 15:30, 24-hour, IST. */
export function clock(value: string | Date | null | undefined): string {
  const date = value instanceof Date ? value : value ? new Date(value) : null;
  if (!date || Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("en-GB", { timeZone: IST, hour: "2-digit", minute: "2-digit", hour12: false }).format(date);
}

/** 16 Dec */
export function shortDate(value: string | Date | null | undefined): string {
  const date = value instanceof Date ? value : value ? new Date(value.length === 10 ? `${value}T00:00:00+05:30` : value) : null;
  if (!date || Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("en-GB", { timeZone: IST, day: "numeric", month: "short" }).format(date);
}

function istDay(date: Date): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: IST }).format(date);
}

/**
 * How old a value is, for a quiet label: "42 s old", "5 min old", "as of 15:30" (same day),
 * "as of 11 Dec 15:30" (older). Empty while it is fresher than `quietBelowS`.
 */
export function ageLabel(asOf: string | null | undefined, now: Date, quietBelowS = 0): string {
  if (!asOf) return "";
  const then = new Date(asOf);
  if (Number.isNaN(then.getTime())) return "";
  const seconds = Math.max(0, (now.getTime() - then.getTime()) / 1000);
  if (seconds < quietBelowS) return "";
  if (seconds < 60) return `${Math.round(seconds)} s old`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min old`;
  if (istDay(then) === istDay(now)) return `as of ${clock(then)}`;
  return `as of ${shortDate(then)} ${clock(then)}`;
}

/** Time to close as 03:12 (hours:minutes). */
export function timeLeft(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 60_000));
  const hours = Math.floor(total / 60);
  const minutes = total % 60;
  return `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}`;
}

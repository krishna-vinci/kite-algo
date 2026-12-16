/** How the journal writes its numbers. The API sends win rate as a fraction (0.6), never as 60. */

import { plainWord, rupees, signedRupees } from "@/lib/format";

const DASH = "–";

/** A fraction as a percentage: 0.6 becomes "60.0%". Null stays a dash. */
export function percentOf(fraction: number | string | null | undefined, digits = 1): string {
  if (fraction == null || fraction === "") return DASH;
  const value = Number(fraction);
  return Number.isFinite(value) ? `${(value * 100).toFixed(digits)}%` : DASH;
}

export function moneyOrDash(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? DASH : rupees(value);
}

export function signedOrDash(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? DASH : signedRupees(value);
}

/** Profit factor and other plain ratios, two decimals. */
export function ratio(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? DASH : value.toFixed(2);
}

/** "42 min", "1 h 5 min", "3 days". */
export function duration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return DASH;
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return minutes % 60 === 0 ? `${hours} h` : `${hours} h ${minutes % 60} min`;
  const days = Math.round(seconds / 86_400);
  return `${days} ${days === 1 ? "day" : "days"}`;
}

const EXIT_REASONS: Record<string, string> = {
  target: "Target",
  stop: "Stop",
  trailing: "Trailing stop",
  range: "Range break",
  time: "Time exit",
  owner: "Exit now by you",
  cap: "Max loss cap",
  signal: "Strategy rule",
  expiry: "Expiry",
};

export function exitReasonLabel(reason: string | null | undefined): string {
  if (!reason) return "Not known";
  return EXIT_REASONS[reason] ?? plainWord(reason);
}

/** "Closed by target" and friends, for one line. */
export function closedBy(reason: string | null | undefined): string {
  if (!reason) return "Closed";
  const label = EXIT_REASONS[reason];
  if (!label) return `Closed by ${plainWord(reason).toLowerCase()}`;
  return reason === "owner" ? "Closed by you (Exit now)" : `Closed by ${label.toLowerCase()}`;
}

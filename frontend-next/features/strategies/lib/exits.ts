/**
 * The edit-exits form: text fields in, the PUT body out, with the checks the server also makes
 * (the limits straddle the index, a time exit is later today) so the owner sees a problem before saving.
 * The server stays the authority: its message is shown when it refuses.
 */

import { ApiClientError } from "@/lib/api/client";
import type { ExitRuleView, OptionExits } from "@/lib/owner/strategies-v2";

export type ExitKey =
  | "index_lower"
  | "index_upper"
  | "premium_stop_pct"
  | "premium_target_pct"
  | "trail_activate"
  | "trail_giveback"
  | "time_exit"
  | "max_loss_inr";

export type ExitField = { key: ExitKey; label: string; unit: string; type: "number" | "time"; step?: number };

export const EXIT_FIELDS: ExitField[] = [
  { key: "index_lower", label: "Range lower", unit: "index level", type: "number", step: 1 },
  { key: "index_upper", label: "Range upper", unit: "index level", type: "number", step: 1 },
  { key: "premium_stop_pct", label: "Premium stop", unit: "% of premium", type: "number", step: 5 },
  { key: "premium_target_pct", label: "Profit target", unit: "% of credit kept", type: "number", step: 5 },
  { key: "trail_activate", label: "Trailing starts at", unit: "% of credit kept", type: "number", step: 5 },
  { key: "trail_giveback", label: "Trailing gives back", unit: "% of best profit", type: "number", step: 5 },
  { key: "time_exit", label: "Time exit", unit: "IST", type: "time" },
  { key: "max_loss_inr", label: "Most you accept to lose", unit: "₹", type: "number", step: 500 },
];

export type ExitForm = Record<ExitKey, string>;

const text = (value: number | null | undefined) => (value == null ? "" : String(value));

export function toForm(exits: OptionExits): ExitForm {
  return {
    index_lower: text(exits.index_lower),
    index_upper: text(exits.index_upper),
    premium_stop_pct: text(exits.premium_stop_pct),
    premium_target_pct: text(exits.premium_target_pct),
    trail_activate: text(exits.trailing_pct?.activate_pct),
    trail_giveback: text(exits.trailing_pct?.giveback_pct),
    time_exit: exits.time_exit ?? "",
    max_loss_inr: text(exits.max_loss_inr),
  };
}

function number(raw: string): number | null {
  const trimmed = raw.trim();
  if (trimmed === "") return null;
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : null;
}

/** An empty field switches its rule off (null). Trailing needs both of its numbers. */
export function toExits(form: ExitForm): OptionExits {
  const activate = number(form.trail_activate);
  const giveback = number(form.trail_giveback);
  return {
    index_lower: number(form.index_lower),
    index_upper: number(form.index_upper),
    premium_stop_pct: number(form.premium_stop_pct),
    premium_target_pct: number(form.premium_target_pct),
    trailing_pct: activate != null && giveback != null ? { activate_pct: activate, giveback_pct: giveback } : null,
    time_exit: form.time_exit.trim() === "" ? null : form.time_exit.trim(),
    max_loss_inr: number(form.max_loss_inr),
  };
}

export type ExitContext = {
  /** The index now, from the live rule values. Null when it cannot be read. */
  spot: number | null;
  /** Minutes after midnight in IST. */
  nowMinutes: number;
};

export type FieldCheck = { error?: string; hint?: string };

export function istMinutes(now: Date): number {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(now);
  const part = (type: string) => Number(parts.find((item) => item.type === type)?.value ?? 0);
  return (part("hour") % 24) * 60 + part("minute");
}

const toMinutes = (time: string): number | null => {
  const match = time.match(/^(\d{1,2}):(\d{2})$/);
  if (!match) return null;
  const hours = Number(match[1]);
  const minutes = Number(match[2]);
  return hours < 24 && minutes < 60 ? hours * 60 + minutes : null;
};

const clock = (minutes: number) =>
  `${String(Math.floor(minutes / 60) % 24).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;

const points = (value: number) => Math.round(value).toLocaleString("en-IN");

function percentField(raw: string, max: number, hint: string): FieldCheck {
  if (raw.trim() === "") return { hint: "Empty means this rule is off." };
  const value = number(raw);
  if (value == null || value <= 0 || value > max) return { error: max === 100 ? "Use 1 to 100." : `Use 1 to ${max}.` };
  return { hint };
}

export function checkForm(form: ExitForm, context: ExitContext): Record<ExitKey, FieldCheck> {
  const { spot, nowMinutes } = context;
  const lower = number(form.index_lower);
  const upper = number(form.index_upper);
  const result = {} as Record<ExitKey, FieldCheck>;

  if (form.index_lower.trim() === "") result.index_lower = { hint: "Empty means this rule is off." };
  else if (lower == null || lower <= 0) result.index_lower = { error: "Enter an index level." };
  else if (spot != null && lower >= spot) result.index_lower = { error: `Must be below the index now (${points(spot)}).` };
  else if (upper != null && lower >= upper) result.index_lower = { error: "Must be below the upper level." };
  else result.index_lower = { hint: spot != null ? `${points(spot - lower)} pts below the index now.` : undefined };

  if (form.index_upper.trim() === "") result.index_upper = { hint: "Empty means this rule is off." };
  else if (upper == null || upper <= 0) result.index_upper = { error: "Enter an index level." };
  else if (spot != null && upper <= spot) result.index_upper = { error: `Must be above the index now (${points(spot)}).` };
  else result.index_upper = { hint: spot != null ? `${points(upper - spot)} pts above the index now.` : undefined };

  result.premium_stop_pct = percentField(form.premium_stop_pct, 100, "Closes the trade when it loses this share of the premium.");
  result.premium_target_pct = percentField(form.premium_target_pct, 100, "Takes profit at this share of the credit.");

  const hasActivate = form.trail_activate.trim() !== "";
  const hasGiveback = form.trail_giveback.trim() !== "";
  result.trail_activate = percentField(form.trail_activate, 100, "The trailing stop starts once the profit reaches this.");
  result.trail_giveback = percentField(form.trail_giveback, 99, "Exits if the profit falls this far from its best.");
  if (hasActivate && !hasGiveback && !result.trail_giveback.error) result.trail_giveback = { error: "Fill both trailing fields, or clear both." };
  if (hasGiveback && !hasActivate && !result.trail_activate.error) result.trail_activate = { error: "Fill both trailing fields, or clear both." };

  if (form.time_exit.trim() === "") result.time_exit = { hint: "Empty means no time exit." };
  else {
    const minutes = toMinutes(form.time_exit.trim());
    if (minutes == null) result.time_exit = { error: "Pick a time." };
    else if (minutes <= nowMinutes) result.time_exit = { error: `Must be after now (${clock(nowMinutes)}).` };
    else result.time_exit = { hint: `${minutes - nowMinutes} min from now.` };
  }

  if (form.max_loss_inr.trim() === "") result.max_loss_inr = { hint: "Empty means no loss cap." };
  else {
    const value = number(form.max_loss_inr);
    result.max_loss_inr = value == null || value < 1 ? { error: "At least ₹1." } : { hint: `Closes the trade at a loss of ₹${value.toLocaleString("en-IN")}.` };
  }
  return result;
}

export const hasErrors = (checks: Record<ExitKey, FieldCheck>) => Object.values(checks).some((check) => check.error);

export function changedKeys(base: ExitForm, draft: ExitForm): ExitKey[] {
  return EXIT_FIELDS.filter((field) => base[field.key].trim() !== draft[field.key].trim()).map((field) => field.key);
}

export function displayValue(key: ExitKey, value: string): string {
  const trimmed = value.trim();
  if (trimmed === "") return "Off";
  const field = EXIT_FIELDS.find((item) => item.key === key);
  if (field?.type === "time") return `${trimmed} IST`;
  if (key === "max_loss_inr") return `₹${Number(trimmed).toLocaleString("en-IN")}`;
  if (key.endsWith("_pct") || key.startsWith("trail_")) return `${trimmed}%`;
  return Number(trimmed).toLocaleString("en-IN");
}

/** The index now, read from whichever rule is measured against the index. */
export function spotFromRules(rules: ExitRuleView[]): number | null {
  for (const rule of rules) {
    if (rule.unit === "index" && typeof rule.live_value === "number" && Number.isFinite(rule.live_value)) return rule.live_value;
  }
  return null;
}

/** One sentence for the timeline: "Range lower 25,733 to 25,700, Time exit 12:30 to 13:00". */
export function changeSentence(base: ExitForm, draft: ExitForm): string {
  return changedKeys(base, draft)
    .map((key) => {
      const label = EXIT_FIELDS.find((field) => field.key === key)?.label ?? key;
      return `${label} ${displayValue(key, base[key])} to ${displayValue(key, draft[key])}`;
    })
    .join(", ");
}

/** The code of a v2 error: {"detail":{"code":"OPTION_EXITS_STALE","message":"..."}}. */
export function errorCode(error: unknown): string | null {
  if (!(error instanceof ApiClientError)) return null;
  const detail = (error.body as { detail?: unknown } | null)?.detail;
  if (detail && typeof detail === "object") {
    const code = (detail as { code?: unknown }).code;
    if (typeof code === "string") return code;
  }
  return null;
}

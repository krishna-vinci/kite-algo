"use client";

/**
 * The owner's capital/risk limits, shared by the composer and the authorization
 * panel so both describe the same fields with the same words.
 *
 * Nothing here has a default: the platform never invents a user's capital or
 * loss tolerance, and a grant bound to unset limits would claim an enforcement
 * that does not exist.
 */

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export type LimitDraft = Record<
  | "allocation_inr"
  | "per_instrument_notional_inr"
  | "gross_notional_inr"
  | "max_open_instruments"
  | "admissions_per_window"
  | "admission_window_seconds"
  | "daily_loss_budget_inr",
  string
>;

export const EMPTY_LIMITS: LimitDraft = {
  allocation_inr: "",
  per_instrument_notional_inr: "",
  gross_notional_inr: "",
  max_open_instruments: "",
  admissions_per_window: "",
  admission_window_seconds: "",
  daily_loss_budget_inr: "",
};

export const LIMIT_FIELDS: Array<{ key: keyof LimitDraft; label: string; help: string }> = [
  {
    key: "allocation_inr",
    label: "Money it may use (₹)",
    help: "The most this strategy can have invested.",
  },
  {
    key: "per_instrument_notional_inr",
    label: "Most in one share (₹)",
    help: "The largest position in any one share or contract.",
  },
  {
    key: "gross_notional_inr",
    label: "Most in all positions (₹)",
    help: "All its open positions added together.",
  },
  {
    key: "max_open_instruments",
    label: "Shares held at once",
    help: "How many different shares or contracts it can hold.",
  },
  {
    key: "admissions_per_window",
    label: "New trades in a period",
    help: "How many new positions it can open in the period below.",
  },
  {
    key: "admission_window_seconds",
    label: "That period (seconds)",
    help: "For example, 3600 is one hour.",
  },
  {
    key: "daily_loss_budget_inr",
    label: "Loss limit for a day (₹)",
    help: "After losing this much in a day it can only sell.",
  },
];

/** The three that matter for almost every strategy; the rest are one click away. */
const MAIN_LIMITS: (keyof LimitDraft)[] = [
  "allocation_inr",
  "per_instrument_notional_inr",
  "daily_loss_budget_inr",
];

/** Only the fields the owner actually filled in are sent. */
export function limitsPayload(limits: LimitDraft): Record<string, number> {
  const payload: Record<string, number> = {};
  for (const field of LIMIT_FIELDS) {
    const raw = limits[field.key].trim();
    if (raw === "") continue;
    const parsed = Number(raw);
    if (Number.isFinite(parsed)) payload[field.key] = parsed;
  }
  return payload;
}

/** The recorded policy, back into the draft shape the form edits. */
export function limitsDraftFromPolicy(policy: Record<string, unknown> | null): LimitDraft {
  const draft: LimitDraft = { ...EMPTY_LIMITS };
  if (!policy) return draft;
  for (const field of LIMIT_FIELDS) {
    const value = policy[field.key];
    if (typeof value === "number" && Number.isFinite(value)) draft[field.key] = String(value);
  }
  return draft;
}

export function LimitsFields({
  limits,
  onChange,
  idPrefix = "limit",
}: Readonly<{
  limits: LimitDraft;
  onChange: (limits: LimitDraft) => void;
  idPrefix?: string;
}>) {
  const field = ({ key, label, help }: (typeof LIMIT_FIELDS)[number]) => (
    <div key={key} className="grid content-start gap-1.5">
      <Label htmlFor={`${idPrefix}-${key}`}>{label}</Label>
      <Input
        id={`${idPrefix}-${key}`}
        inputMode="decimal"
        value={limits[key]}
        onChange={(event) => onChange({ ...limits, [key]: event.target.value })}
        placeholder="No limit"
      />
      <p className="text-xs text-muted-foreground">{help}</p>
    </div>
  );
  const rest = LIMIT_FIELDS.filter((item) => !MAIN_LIMITS.includes(item.key));
  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-4 md:grid-cols-3">
        {LIMIT_FIELDS.filter((item) => MAIN_LIMITS.includes(item.key)).map(field)}
      </div>
      <details open={rest.some((item) => limits[item.key] !== "")}>
        <summary className="w-fit cursor-pointer text-muted-foreground hover:text-foreground">More limits</summary>
        <div className="mt-3 grid gap-4 md:grid-cols-2">{rest.map(field)}</div>
      </details>
    </div>
  );
}

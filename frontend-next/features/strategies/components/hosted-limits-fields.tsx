"use client";

/**
 * A strategy has one required limit (the money it may use) and one optional
 * limit (stop buying for the day after losing this much). Shared by the
 * composer and the permission panel so both use the same words.
 *
 * Nothing here has a default: the app never invents the owner's money or loss
 * tolerance.
 */

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export type LimitDraft = Record<"allocation_inr" | "daily_loss_budget_inr", string>;

export const EMPTY_LIMITS: LimitDraft = {
  allocation_inr: "",
  daily_loss_budget_inr: "",
};

export const LIMIT_FIELDS: Array<{ key: keyof LimitDraft; label: string; help: string; placeholder: string }> = [
  {
    key: "allocation_inr",
    label: "Money for this strategy (₹)",
    help: "The most this strategy can have invested at once. Required to trade by itself.",
    placeholder: "Required",
  },
  {
    key: "daily_loss_budget_inr",
    label: "Stop buying for the day after losing (₹)",
    help: "Optional. After losing this much in a day it stops buying and can only sell.",
    placeholder: "No limit",
  },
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

/** The saved limits, back into the draft shape the form edits. */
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
  return (
    <div className="flex flex-col gap-3">
      <div className="grid gap-4 md:grid-cols-2">
        {LIMIT_FIELDS.map(({ key, label, help, placeholder }) => (
          <div key={key} className="grid content-start gap-1.5">
            <Label htmlFor={`${idPrefix}-${key}`}>{label}</Label>
            <Input
              id={`${idPrefix}-${key}`}
              inputMode="decimal"
              value={limits[key]}
              onChange={(event) => onChange({ ...limits, [key]: event.target.value })}
              placeholder={placeholder}
            />
            <p className="text-xs text-muted-foreground">{help}</p>
          </div>
        ))}
      </div>
      <p className="text-xs text-muted-foreground">Limits only stop buying. They never stop a sell.</p>
    </div>
  );
}

"use client";

import { useId, useState } from "react";

import { num, whole } from "@/features/market/lib/format";
import type { PayoffLeg } from "@/features/options/lib/payoff";
import { rupees } from "@/lib/format";

export const CONFIRM_WORD = "REAL";

/** The last step before real money: the legs, the most that can be lost, and the word typed by hand. */
export function RealMoneyConfirm({
  legs,
  maxLoss,
  busy,
  onBack,
  onConfirm,
}: Readonly<{ legs: PayoffLeg[]; maxLoss: number | null; busy: boolean; onBack: () => void; onConfirm: () => void }>) {
  const [typed, setTyped] = useState("");
  const id = useId();
  const ready = typed.trim().toUpperCase() === CONFIRM_WORD;
  return (
    <div role="alertdialog" aria-label="Confirm real money" className="flex flex-col gap-3 rounded-lg border border-loss/50 p-3">
      <p className="text-[13px] font-medium text-loss">Real money. Each entry waits for your approval.</p>
      <ul className="divide-y text-[13px]">
        {legs.map((leg) => (
          <li key={leg.id} className="flex justify-between gap-4 py-1">
            <span>
              {leg.side === "BUY" ? "Buy" : "Sell"} {leg.lots} {leg.lots === 1 ? "lot" : "lots"} {whole(leg.strike)} {leg.optionType === "CE" ? "call" : "put"}
            </span>
            <span className="tabular-nums">{num(leg.premium, 2)}</span>
          </li>
        ))}
      </ul>
      <p className="text-[13px]">
        Most you can lose: <span className="font-semibold text-loss">{maxLoss === null ? "No limit" : rupees(Math.abs(maxLoss), 0)}</span>
      </p>
      <div className="flex flex-col gap-1">
        <label htmlFor={id} className="text-xs text-muted-foreground">
          Type {CONFIRM_WORD} to confirm
        </label>
        <input id={id} value={typed} onChange={(event) => setTyped(event.target.value)} autoComplete="off" className="h-8 rounded-md border bg-transparent px-2 text-[13px]" />
      </div>
      <div className="flex gap-2">
        <button type="button" onClick={onConfirm} disabled={!ready || busy} className="h-8 flex-1 rounded-md bg-primary px-3 text-[13px] font-medium text-primary-foreground disabled:opacity-40">
          {busy ? "Sending" : "Confirm, real money"}
        </button>
        <button type="button" onClick={onBack} disabled={busy} className="h-8 flex-1 rounded-md border px-3 text-[13px]">
          Back
        </button>
      </div>
    </div>
  );
}

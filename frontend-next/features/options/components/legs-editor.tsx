"use client";

import { hedgeLegs, moveStrike, shiftLegs, widenLegs } from "@/features/options/lib/builder-legs";
import type { PayoffLeg } from "@/features/options/lib/payoff";
import { detectStructure, metaOf, stepperSupport } from "@/features/options/lib/structures";
import { shortDate, whole } from "@/features/market/lib/format";
import { num } from "@/features/market/lib/format";
import { cn } from "@/lib/utils";

type StrikesFor = (expiry: string | undefined) => number[];

type LegsEditorProps = Readonly<{
  legs: PayoffLeg[];
  onChange: (legs: PayoffLeg[]) => void;
  expiries: string[];
  strikesFor: StrikesFor;
  /** Legs whose contract is not in their expiry's chain. */
  missing: ReadonlySet<string>;
}>;

function Stepper({
  label,
  minusOff,
  plusOff,
  onMinus,
  onPlus,
  hint,
}: Readonly<{ label: string; minusOff: boolean; plusOff: boolean; onMinus: () => void; onPlus: () => void; hint: string }>) {
  const button = "size-6 rounded-md border text-[13px] leading-none hover:bg-secondary disabled:opacity-40 disabled:hover:bg-transparent";
  return (
    <div className="flex items-center gap-1.5 text-[13px]" title={hint}>
      <span className="text-muted-foreground">{label}</span>
      <button type="button" disabled={minusOff} onClick={onMinus} aria-label={`${label} down`} className={button}>
        −
      </button>
      <button type="button" disabled={plusOff} onClick={onPlus} aria-label={`${label} up`} className={button}>
        +
      </button>
    </div>
  );
}

/** The legs, with Shift, Width and Hedge for the whole trade and strike, lots and expiry for each leg. */
export function LegsEditor({ legs, onChange, expiries, strikesFor, missing }: LegsEditorProps) {
  const { structure } = detectStructure(legs);
  const support = stepperSupport(structure);
  const apply = (next: PayoffLeg[] | null) => {
    if (next) onChange(next);
  };
  const can = (op: (legs: PayoffLeg[], dir: 1 | -1, f: StrikesFor) => PayoffLeg[] | null) => (dir: 1 | -1) => op(legs, dir, strikesFor) != null;
  const canShift = can(shiftLegs);
  const canWiden = can(widenLegs);
  const canHedge = can(hedgeLegs);
  const set = (id: string, patch: Partial<PayoffLeg>) => onChange(legs.map((leg) => (leg.id === id ? { ...leg, ...patch } : leg)));
  const iconBtn = "size-6 shrink-0 rounded-md border text-[13px] leading-none hover:bg-secondary disabled:opacity-40";

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5">
        <span className="text-[13px] font-medium">{metaOf(structure)?.name ?? (legs.length > 0 ? "Custom" : "No legs yet")}</span>
        {legs.length > 0 ? (
          <>
            <Stepper
              label="Shift"
              hint="Move every strike by one strike"
              minusOff={!support.shift || !canShift(-1)}
              plusOff={!support.shift || !canShift(1)}
              onMinus={() => apply(shiftLegs(legs, -1, strikesFor))}
              onPlus={() => apply(shiftLegs(legs, 1, strikesFor))}
            />
            <Stepper
              label="Width"
              hint="Short strikes further apart or closer"
              minusOff={!support.width || !canWiden(-1)}
              plusOff={!support.width || !canWiden(1)}
              onMinus={() => apply(widenLegs(legs, -1, strikesFor))}
              onPlus={() => apply(widenLegs(legs, 1, strikesFor))}
            />
            <Stepper
              label="Hedge"
              hint="Protective legs further out or closer"
              minusOff={!support.hedge || !canHedge(-1)}
              plusOff={!support.hedge || !canHedge(1)}
              onMinus={() => apply(hedgeLegs(legs, -1, strikesFor))}
              onPlus={() => apply(hedgeLegs(legs, 1, strikesFor))}
            />
          </>
        ) : null}
      </div>
      {legs.length === 0 ? (
        <p className="text-[13px] text-muted-foreground">Pick a strategy above, or tap or hover over a price in the chain. Choose B to buy or S to sell.</p>
      ) : (
        <ul className="divide-y border-y">
          {legs.map((leg) => {
            const name = `${whole(leg.strike)} ${leg.optionType === "CE" ? "call" : "put"}`;
            return (
              <li key={leg.id} className="flex flex-wrap items-center gap-x-2 gap-y-1 py-1.5 text-[13px]">
                <button
                  type="button"
                  onClick={() => set(leg.id, { side: leg.side === "BUY" ? "SELL" : "BUY" })}
                  aria-label={`${name}: change to ${leg.side === "BUY" ? "sold" : "bought"}`}
                  className={cn("h-6 w-11 shrink-0 rounded-md border text-xs font-medium", leg.side === "BUY" ? "text-gain" : "text-loss")}
                >
                  {leg.side === "BUY" ? "Buy" : "Sell"}
                </button>
                <select
                  aria-label={`${name}: expiry`}
                  value={leg.expiry ?? ""}
                  onChange={(event) => set(leg.id, { expiry: event.target.value })}
                  className="h-6 rounded-md border bg-background px-1 text-xs"
                >
                  {[...new Set([...(leg.expiry ? [leg.expiry] : []), ...expiries])].sort().map((day) => (
                    <option key={day} value={day}>
                      {shortDate(day)}
                    </option>
                  ))}
                </select>
                <span className="flex items-center gap-1">
                  <button type="button" aria-label={`${name}: strike down`} className={iconBtn} disabled={moveStrike(legs, leg.id, -1, strikesFor) == null} onClick={() => apply(moveStrike(legs, leg.id, -1, strikesFor))}>
                    −
                  </button>
                  <span className="min-w-[4.5rem] text-center font-medium tabular-nums">
                    {whole(leg.strike)} {leg.optionType}
                  </span>
                  <button type="button" aria-label={`${name}: strike up`} className={iconBtn} disabled={moveStrike(legs, leg.id, 1, strikesFor) == null} onClick={() => apply(moveStrike(legs, leg.id, 1, strikesFor))}>
                    +
                  </button>
                </span>
                <span className="flex items-center gap-1">
                  <button type="button" aria-label={`${name}: one lot less`} className={iconBtn} disabled={leg.lots <= 1} onClick={() => set(leg.id, { lots: leg.lots - 1 })}>
                    −
                  </button>
                  <span className="min-w-12 text-center tabular-nums">
                    {leg.lots} {leg.lots === 1 ? "lot" : "lots"}
                  </span>
                  <button type="button" aria-label={`${name}: one lot more`} className={iconBtn} onClick={() => set(leg.id, { lots: leg.lots + 1 })}>
                    +
                  </button>
                </span>
                <span className={cn("ml-auto tabular-nums", missing.has(leg.id) ? "text-warn" : "text-muted-foreground")} title={missing.has(leg.id) ? "This contract is not in the chain" : undefined}>
                  {missing.has(leg.id) ? "No price" : num(leg.premium, 2)}
                </span>
                <button type="button" onClick={() => onChange(legs.filter((l) => l.id !== leg.id))} aria-label={`Remove ${name}`} className="text-xs text-muted-foreground underline underline-offset-4 hover:text-foreground">
                  Remove
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

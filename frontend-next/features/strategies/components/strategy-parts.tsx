import type { ReactNode } from "react";

import { gainClass, signedRupees } from "@/lib/format";
import type { StrategyKind } from "@/lib/owner/strategies-v2";
import { cn } from "@/lib/utils";

import type { Tone } from "@/features/strategies/lib/v2-model";

/** Options trade or code. Blue marks an options trade; orange stays for real money. */
export function TypeChip({ kind, className }: Readonly<{ kind: StrategyKind; className?: string }>) {
  const options = kind === "options_trade";
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center rounded-sm border px-1.5 py-px text-xs font-medium whitespace-nowrap",
        options ? "border-blue-border bg-blue-soft text-blue" : "border-border text-muted-foreground",
        className,
      )}
    >
      {options ? "Options trade" : "Code"}
    </span>
  );
}

const DOT: Record<Tone, string> = {
  ok: "bg-gain",
  wait: "bg-warn",
  red: "bg-loss",
  off: "border border-dim",
};

export function StateLabel({ tone, children, className }: Readonly<{ tone: Tone; children: ReactNode; className?: string }>) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-2 text-[13px] font-medium",
        tone === "wait" && "text-warn",
        tone === "red" && "text-loss",
        className,
      )}
    >
      <span aria-hidden className={cn("size-2 shrink-0 rounded-full", DOT[tone])} />
      {children}
    </span>
  );
}

/** A signed rupee amount with its colour, or a dash when the number is not known. */
export function Pnl({ value, className }: Readonly<{ value: number | null | undefined; className?: string }>) {
  if (value == null || !Number.isFinite(value)) return <span className={cn("text-dim", className)}>–</span>;
  return <span className={cn("tabular-nums", gainClass(value), className)}>{signedRupees(value)}</span>;
}

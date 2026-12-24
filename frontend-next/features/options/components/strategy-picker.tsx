"use client";

import { useState } from "react";

import { STRUCTURE_TABS, type StructureMeta, type StructureTab } from "@/features/options/lib/structures";
import { cn } from "@/lib/utils";

/** The payoff of a structure as a small line, so the tiles read at a glance. */
function Shape({ points }: Readonly<{ points: [number, number][] }>) {
  return (
    <svg viewBox="0 0 24 24" width={26} height={26} aria-hidden className="shrink-0">
      <line x1={1} x2={23} y1={11} y2={11} strokeWidth={0.6} style={{ stroke: "var(--border)" }} />
      <polyline points={points.map((p) => p.join(",")).join(" ")} fill="none" strokeWidth={1.8} strokeLinejoin="round" style={{ stroke: "var(--text)" }} />
    </svg>
  );
}

type PickerProps = Readonly<{
  structures: StructureMeta[];
  /** The structure the legs make right now, if any. */
  active: string | null;
  /** The tile being filled in. */
  busy: string | null;
  onPick: (id: string) => void;
}>;

/** Bullish, Bearish, Neutral and Others. One click fills the legs. */
export function StrategyPicker({ structures, active, busy, onPick }: PickerProps) {
  const activeTab = structures.find((s) => s.id === active)?.tab;
  const [chosen, setChosen] = useState<StructureTab>("neutral");
  const tab = chosen;
  const shown = structures.filter((s) => s.tab === tab);
  return (
    <div className="flex flex-col gap-2">
      <div role="tablist" aria-label="Strategy views" className="flex flex-wrap items-center gap-0.5 rounded-md bg-muted p-0.5 self-start">
        {STRUCTURE_TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={tab === item.id}
            onClick={() => setChosen(item.id)}
            className={cn(
              "h-7 rounded-[5px] px-3 text-[13px] whitespace-nowrap",
              tab === item.id ? "bg-card font-medium text-foreground shadow-sm ring-1 ring-border" : "text-muted-foreground hover:text-foreground",
            )}
          >
            {item.label}
            {activeTab === item.id && tab !== item.id ? <span aria-hidden className="ml-1 text-gain">•</span> : null}
          </button>
        ))}
      </div>
      <ul role="tabpanel" aria-label={`${STRUCTURE_TABS.find((t) => t.id === tab)?.label} strategies`} className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
        {shown.length === 0 ? <li className="col-span-full text-[13px] text-muted-foreground">Nothing listed here.</li> : null}
        {shown.map((item) => (
          <li key={item.id}>
            <button
              type="button"
              onClick={() => onPick(item.id)}
              aria-pressed={item.id === active}
              disabled={busy != null}
              className={cn(
                "flex w-full items-center gap-2 rounded-md border px-2 py-1.5 text-left text-[13px] transition-colors hover:bg-secondary/60 disabled:opacity-60",
                item.id === active && "border-foreground/40 bg-secondary font-medium",
              )}
            >
              <Shape points={item.shape} />
              <span className="min-w-0 truncate">{busy === item.id ? "Filling" : item.name}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

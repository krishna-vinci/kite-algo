"use client";

import { useId } from "react";

import { num } from "@/features/market/lib/format";
import { levelFromSpot, premiumEquivalent, ruleFor, visibleExits, type ExitKind, type ExitsDraft } from "@/features/options/lib/exits";
import { FAMILY_NAMES, indexLevelLabels } from "@/features/options/lib/summary";
import { rupees } from "@/lib/format";
import type { PreviewRule, StrategyFamily } from "@/lib/options/types";
import { cn } from "@/lib/utils";

/** "₹1,940 away", "215 pts away", "passed": how far the market is from a rule, in the rule's own unit. */
export function distanceText(rule: PreviewRule | undefined): string {
  const d = rule?.distance_now;
  if (d == null || !Number.isFinite(d)) return "";
  if (d < 0) return "passed";
  if (rule?.unit === "inr") return `${rupees(d, 0)} away`;
  if (rule?.unit === "pct") return `${num(d, 1)}% away`;
  // Premium distances are small numbers of points: keep a decimal below 10.
  return `${num(d, Math.abs(d) < 10 ? 1 : 0)} pts away`;
}

type Props = Readonly<{
  family: StrategyFamily | undefined;
  bias: string | null | undefined;
  draft: ExitsDraft;
  onChange: (draft: ExitsDraft) => void;
  rules: PreviewRule[] | undefined;
  spot: number | null;
  /** The legs' combined premium in points, and the quantity of one lot of them. */
  combinedPremiumPts: number | null;
  quantity: number | null;
  problem: string | null;
  /** True while the form still shows the server's suggestion. */
  suggested: boolean;
  onReset: () => void;
}>;

function Hint({ children }: Readonly<{ children: React.ReactNode }>) {
  return children ? <span className="text-[11px] text-muted-foreground tabular-nums">{children}</span> : null;
}

function Field({
  label,
  value,
  onChange,
  unit,
  hint,
  distance,
}: Readonly<{
  label: string;
  value: string;
  onChange: (value: string) => void;
  unit?: React.ReactNode;
  hint?: React.ReactNode;
  distance?: string;
}>) {
  const id = useId();
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <label htmlFor={id} className="text-[11px] text-muted-foreground">
        {label}
      </label>
      <div className="flex items-center gap-1.5">
        <input
          id={id}
          inputMode="decimal"
          value={value}
          onChange={(event) => onChange(event.target.value)}
          className="h-7 w-full min-w-0 rounded-md border bg-transparent px-2 text-[13px] tabular-nums"
        />
        {unit}
      </div>
      <span className="flex flex-wrap gap-x-2">
        <Hint>{hint}</Hint>
        {distance ? <span className={cn("text-[11px] tabular-nums", distance === "passed" ? "text-loss" : "text-muted-foreground")}>{distance}</span> : null}
      </span>
    </div>
  );
}

function UnitToggle({ value, onChange, label }: Readonly<{ value: "pts" | "pct"; onChange: (value: "pts" | "pct") => void; label: string }>) {
  return (
    <button
      type="button"
      onClick={() => onChange(value === "pts" ? "pct" : "pts")}
      aria-label={`${label}: switch to ${value === "pts" ? "percent" : "points"}`}
      className="h-7 shrink-0 rounded-md border px-2 text-xs text-muted-foreground hover:text-foreground"
    >
      {value === "pts" ? "pts" : "%"}
    </button>
  );
}

/** Exit rules for the trade's family: prefilled from the server, each shown in the other unit and with its distance from now. */
export function ExitsPanel({ family, bias, draft, onChange, rules, spot, combinedPremiumPts, quantity, problem, suggested, onReset }: Props) {
  const show = visibleExits(family);
  const labels = indexLevelLabels(family, bias);
  const set = (patch: Partial<ExitsDraft>) => onChange({ ...draft, ...patch });
  const level = (value: string) => {
    const d = levelFromSpot(value, spot);
    return d ? `${d.pts >= 0 ? "+" : "−"}${num(Math.abs(d.pts), 0)} pts (${d.pct >= 0 ? "+" : "−"}${Math.abs(d.pct).toFixed(2)}%) from now` : "";
  };
  const premium = (value: string, unit: "pts" | "pct") => {
    const eq = premiumEquivalent(value, unit, combinedPremiumPts, quantity);
    if (eq.pts == null) return "";
    return unit === "pct" ? `= ${num(eq.pts, 1)} pts${eq.inr != null ? ` = ${rupees(eq.inr, 0)}` : ""}` : eq.inr != null ? `= ${rupees(eq.inr, 0)}` : "";
  };
  const dist = (kind: ExitKind) => distanceText(ruleFor(rules, kind));

  return (
    <div className="flex flex-col gap-2.5">
      <div className="flex flex-wrap items-baseline gap-x-3">
        <h3 className="text-[13px] font-semibold">Exit rules</h3>
        {family ? <span className="text-xs text-muted-foreground">{FAMILY_NAMES[family]}</span> : null}
        {!suggested ? (
          <button type="button" onClick={onReset} className="ml-auto text-xs text-muted-foreground underline underline-offset-4 hover:text-foreground">
            Use the suggested rules
          </button>
        ) : (
          <span className="ml-auto text-xs text-muted-foreground">Suggested by the app. Edit any of them.</span>
        )}
      </div>
      <div className="grid grid-cols-2 gap-x-3 gap-y-2 lg:grid-cols-3">
        {show.index ? (
          <>
            <Field label={labels.lower} value={draft.indexLower} onChange={(indexLower) => set({ indexLower })} hint={level(draft.indexLower)} distance={dist("index_lower")} />
            <Field label={labels.upper} value={draft.indexUpper} onChange={(indexUpper) => set({ indexUpper })} hint={level(draft.indexUpper)} distance={dist("index_upper")} />
          </>
        ) : null}
        {show.premium ? (
          <>
            <Field
              label="Premium stop"
              value={draft.premiumStop}
              onChange={(premiumStop) => set({ premiumStop })}
              unit={<UnitToggle label="Premium stop" value={draft.premiumStopUnit} onChange={(premiumStopUnit) => set({ premiumStopUnit })} />}
              hint={premium(draft.premiumStop, draft.premiumStopUnit)}
              distance={dist("premium_stop")}
            />
            <Field
              label="Premium target"
              value={draft.premiumTarget}
              onChange={(premiumTarget) => set({ premiumTarget })}
              unit={<UnitToggle label="Premium target" value={draft.premiumTargetUnit} onChange={(premiumTargetUnit) => set({ premiumTargetUnit })} />}
              hint={premium(draft.premiumTarget, draft.premiumTargetUnit)}
              distance={dist("premium_target")}
            />
          </>
        ) : null}
        <Field label="MTM stop (₹)" value={draft.mtmStop} onChange={(mtmStop) => set({ mtmStop })} hint={draft.mtmStop && quantity ? `= ${num(Number(draft.mtmStop) / quantity, 1)} pts` : ""} distance={dist("mtm_stop")} />
        <Field label="MTM target (₹)" value={draft.mtmTarget} onChange={(mtmTarget) => set({ mtmTarget })} hint={draft.mtmTarget && quantity ? `= ${num(Number(draft.mtmTarget) / quantity, 1)} pts` : ""} distance={dist("mtm_target")} />
      </div>
      <div className="flex flex-col gap-1.5">
        <label className="flex w-fit items-center gap-2 text-[13px]">
          <input type="checkbox" checked={draft.trailing} onChange={(event) => set({ trailing: event.target.checked })} className="size-3.5" />
          Trail the profit
        </label>
        {draft.trailing ? (
          <div className="grid grid-cols-2 gap-x-3">
            <Field label="Start trailing at ₹ profit" value={draft.trailStart} onChange={(trailStart) => set({ trailStart })} />
            <Field label="Trail by ₹" value={draft.trailBy} onChange={(trailBy) => set({ trailBy })} hint="Closes when profit falls this far from its best" />
          </div>
        ) : null}
      </div>
      {problem ? (
        <p role="alert" className="text-xs text-loss">
          {problem}
        </p>
      ) : null}
    </div>
  );
}

"use client";

import { useId } from "react";

import { num } from "@/features/market/lib/format";
import { levelFromSpot, pctInr, ruleFor, visibleExits, type ExitKind, type ExitsDraft } from "@/features/options/lib/exits";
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
  if (rule?.unit === "time") return `${num(d, 0)} min away`;
  // Premium distances are small numbers of points: keep a decimal below 10.
  return `${num(d, Math.abs(d) < 10 ? 1 : 0)} pts away`;
}

type Props = Readonly<{
  family: StrategyFamily | undefined;
  bias: string | null | undefined;
  /** "NIFTY": named in the range label. */
  underlying: string;
  draft: ExitsDraft;
  onChange: (draft: ExitsDraft) => void;
  rules: PreviewRule[] | undefined;
  spot: number | null;
  /** The entry net premium of all legs in rupees (credit or debit, unsigned): every percent is of this. */
  premiumInr: number | null;
  /** Max profit in rupees, for a directional spread's "% of max profit" target; null when unlimited or unknown. */
  maxProfitInr: number | null;
  /** One bought option, whose target is a gain on what was paid. */
  singleLong: boolean;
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

function Unit({ children }: Readonly<{ children: React.ReactNode }>) {
  return <span className="shrink-0 text-xs text-muted-foreground">{children}</span>;
}

/** Exit rules for the trade's family. Every percent is of the entry net premium, with its rupee value beside it. */
export function ExitsPanel({ family, bias, underlying, draft, onChange, rules, spot, premiumInr, maxProfitInr, singleLong, problem, suggested, onReset }: Props) {
  const show = visibleExits(family);
  const neutral = family === "neutral" || family === "neutral_short_premium";
  const directional = family === "directional";
  const labels = indexLevelLabels(family, bias);
  const set = (patch: Partial<ExitsDraft>) => onChange({ ...draft, ...patch });
  const level = (value: string) => {
    const d = levelFromSpot(value, spot);
    return d ? `${d.pts >= 0 ? "+" : "−"}${num(Math.abs(d.pts), 0)} pts (${d.pct >= 0 ? "+" : "−"}${Math.abs(d.pct).toFixed(2)}%) from now` : "";
  };
  // The rupees a percent comes to: worked out from what is typed, so it follows the typing; the server's figure only
  // stands in while the form still shows its suggestion and the legs gave no premium.
  const inr = (value: string, base: number | null, kind: ExitKind) => {
    const own = pctInr(value, base);
    const shown = own ?? (suggested ? ruleFor(rules, kind)?.inr_at_trigger ?? null : null);
    return shown == null ? "" : `= ${rupees(shown, 0)}`;
  };
  const dist = (kind: ExitKind) => distanceText(ruleFor(rules, kind));
  const targetBase = directional && !singleLong ? maxProfitInr : premiumInr;
  const kept = neutral ? "% of credit kept" : "% gain";
  const stopLabel = neutral ? "Premium stop (% rise in premium)" : "Premium stop (% of what you paid)";
  const targetLabel = neutral ? "Profit target (% of credit kept)" : directional && !singleLong ? "Premium target (% of max profit)" : directional ? "Premium target (% gain on what you paid)" : "Premium target (% gain)";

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
      <p className="text-xs text-muted-foreground">The strategy exits as a whole. Percents are of the entry net premium{premiumInr != null ? ` (${rupees(premiumInr, 0)})` : ""}.</p>
      {show.index ? (
        <div className="flex flex-col gap-1">
          {neutral ? <span className="text-xs font-medium">Exit if {underlying} leaves the range</span> : null}
          <div className="grid grid-cols-2 gap-x-3 gap-y-2 lg:grid-cols-3">
            <Field label={labels.lower} value={draft.indexLower} onChange={(indexLower) => set({ indexLower })} hint={level(draft.indexLower)} distance={dist("index_lower")} />
            <Field label={labels.upper} value={draft.indexUpper} onChange={(indexUpper) => set({ indexUpper })} hint={level(draft.indexUpper)} distance={dist("index_upper")} />
          </div>
        </div>
      ) : null}
      <div className="grid grid-cols-2 gap-x-3 gap-y-2 lg:grid-cols-3">
        <Field label={stopLabel} value={draft.premiumStop} onChange={(premiumStop) => set({ premiumStop })} unit={<Unit>%</Unit>} hint={inr(draft.premiumStop, premiumInr, "premium_stop")} distance={dist("premium_stop")} />
        <Field label={targetLabel} value={draft.premiumTarget} onChange={(premiumTarget) => set({ premiumTarget })} unit={<Unit>%</Unit>} hint={inr(draft.premiumTarget, targetBase, "premium_target")} distance={dist("premium_target")} />
        <Field
          label="Max loss (₹)"
          value={draft.maxLoss}
          onChange={(maxLoss) => set({ maxLoss })}
          hint={draft.maxLoss.trim() === "" ? "Empty means no cap" : ""}
          distance={dist("max_loss")}
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <label className="flex w-fit items-center gap-2 text-[13px]">
          <input type="checkbox" checked={draft.trailing} onChange={(event) => set({ trailing: event.target.checked })} className="size-3.5" />
          Trail the profit
        </label>
        {draft.trailing ? (
          <div className="grid grid-cols-2 gap-x-3">
            <Field label={`Start at (${kept})`} value={draft.trailStart} onChange={(trailStart) => set({ trailStart })} unit={<Unit>%</Unit>} hint={inr(draft.trailStart, premiumInr, "trailing")} distance={dist("trailing")} />
            <Field label="Give back (%)" value={draft.trailGiveback} onChange={(trailGiveback) => set({ trailGiveback })} unit={<Unit>%</Unit>} hint={[inr(draft.trailGiveback, premiumInr, "trailing"), "Closes when the gain falls this far from its best"].filter(Boolean).join(". ")} />
          </div>
        ) : null}
      </div>
      <div className="flex flex-col gap-1.5">
        <label className="flex w-fit items-center gap-2 text-[13px]">
          <input type="checkbox" checked={draft.timeExit} onChange={(event) => set({ timeExit: event.target.checked })} className="size-3.5" />
          Time exit
        </label>
        {draft.timeExit ? (
          <div className="flex items-center gap-2">
            <label htmlFor="exit-time" className="text-[11px] text-muted-foreground">
              Close at
            </label>
            <input
              id="exit-time"
              type="time"
              value={draft.timeAt}
              onChange={(event) => set({ timeAt: event.target.value })}
              className="h-7 rounded-md border bg-transparent px-2 text-[13px] tabular-nums"
            />
            <span className="text-[11px] text-muted-foreground">{distanceText(ruleFor(rules, "time_exit"))}</span>
          </div>
        ) : (
          <span className="text-xs text-muted-foreground">Holds overnight until an exit or expiry</span>
        )}
      </div>
      {problem ? (
        <p role="alert" className="text-xs text-loss">
          {problem}
        </p>
      ) : null}
    </div>
  );
}

/**
 * Alerts on a calculated number: several options together, a number of the option chain, or an open position.
 *
 * The server owns what these blocks mean. This file holds their shape, the words
 * for them, and what the form still has to ask for.
 */

import type { Condition } from "@/features/alerts/lib/authoring";

export type WatchLeg = { instrument: string; weight: number };
export type DistanceUnit = "points" | "percent" | "rupees";

/** Numbers of the recorded NIFTY option chain. `contract` ones belong to one option. */
export const OPTION_MEASURES = {
  iv: { label: "Implied volatility", unit: "percent", contract: true },
  iv_change: { label: "Implied volatility change today", unit: "points", contract: true },
  oi_change_pct: { label: "Open interest change today", unit: "percent", contract: true },
  premium_change_pct: { label: "Premium change today", unit: "percent", contract: true },
  pcr: { label: "Put-call ratio near the money", unit: "ratio", contract: false },
  atm_iv: { label: "At-the-money volatility", unit: "percent", contract: false },
  straddle_pct: { label: "At-the-money straddle, % of spot", unit: "percent", contract: false },
  iv_rank: { label: "IV rank", unit: "percent", contract: false },
} as const;
export type OptionMeasure = keyof typeof OPTION_MEASURES;

export type WatchSpec = { label?: string } & (
  | { kind: "legs"; legs: WatchLeg[] }
  | { kind: "atm"; underlying: string; shape: "straddle" | "strangle"; width: number; expiry: string }
  | {
      kind: "position"; book: "live" | "paper"; account: string; instrument: string; product: string;
      measure: "pnl" | "stop" | "target"; level?: number; unit?: DistanceUnit;
    }
  | { kind: "option"; measure: OptionMeasure; instrument?: string }
  | { kind: "run"; run_id: string; measure: "pnl" | "premium" | "rule"; rule?: string; unit?: DistanceUnit }
);

export type WatchableRule = {
  key: string; label: string; unit: DistanceUnit; level: number; distance: number | null;
};

/** An open position or a running option strategy the server offers. */
export type WatchablePosition = {
  watch: Record<string, unknown> & { kind: "position" | "run" };
  label: string;
  book: "live" | "paper";
  quantity?: number;
  average?: number | null;
  stop?: number | null;
  target?: number | null;
  legs?: string[];
  pnl?: number | null;
  premium?: number | null;
  rules: WatchableRule[];
};

export type OptionChain = {
  underlying: string;
  spot: string;
  expiries: Array<{ expiry: string; strikes: Array<{ strike: number; CE: string; PE: string }> }>;
};

export const optionMeasure = (watch: WatchSpec | null | undefined) => (watch?.kind === "option" ? watch.measure : null);

export const isPositionWatch = (watch: WatchSpec | null | undefined) =>
  watch?.kind === "position" || watch?.kind === "run";

/** The open position a saved alert is about, if it is still open. */
export function findPosition(
  watch: WatchSpec | null | undefined, positions: readonly WatchablePosition[],
): WatchablePosition | undefined {
  if (watch?.kind === "run") return positions.find((item) => item.watch.run_id === watch.run_id);
  if (watch?.kind !== "position") return undefined;
  return positions.find((item) =>
    (["book", "account", "instrument", "product"] as const).every((key) => item.watch[key] === watch[key]));
}

export function expiryLabel(day: string): string {
  return new Date(`${day}T00:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
}

// ---------------------------------------------------------------------------
// units
// ---------------------------------------------------------------------------

export function watchUnit(watch: WatchSpec): DistanceUnit | "ratio" {
  if (watch.kind === "option") return OPTION_MEASURES[watch.measure].unit;
  if ((watch.kind === "position" || watch.kind === "run") && watch.measure === "pnl") return "rupees";
  return ("unit" in watch && watch.unit) || "points";
}

export function formatAmount(value: number | null | undefined, unit: DistanceUnit | string): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const text = Math.abs(value).toLocaleString("en-IN", { maximumFractionDigits: 2 });
  const sign = value < 0 ? "-" : "";
  if (unit === "rupees") return `${sign}₹${text}`;
  if (unit === "ratio") return `${sign}${text}`;
  return unit === "percent" ? `${sign}${text}%` : `${sign}${text} points`;
}

// ---------------------------------------------------------------------------
// rules
// ---------------------------------------------------------------------------

export type WatchRuleKind = "level" | "near" | "day" | "fall" | "rise";

const field = (condition: Condition) => (condition.left.kind === "field" ? condition.left.name : "");

/** The one rule shape a calculated number has here, or null when it needs the text editor. */
export function watchRuleKind(watch: WatchSpec, condition: Condition | undefined): WatchRuleKind | null {
  if (!condition || condition.hysteresis || condition.right.kind !== "constant") return null;
  const crossing = ["", "crosses_above", "crosses_below"].includes(condition.op);
  const name = field(condition);
  if (watch.kind === "option") return name === "ltp" && crossing ? "level" : null;
  if (name === "ltp" && crossing) {
    const near = "measure" in watch && ["stop", "target", "rule"].includes(watch.measure);
    return !near ? "level" : condition.op === "crosses_below" ? "near" : null;
  }
  if (name === "change_pct" && crossing) return "day";
  if (condition.op !== "crosses_above") return null;
  if (name.startsWith("fall_from_high")) return "fall";
  return name.startsWith("rise_from_low") ? "rise" : null;
}

/** A fresh rule of one kind, with everything the owner must decide left empty. */
export function newWatchRule(kind: WatchRuleKind, percent = false): Condition {
  const suffix = percent ? "_pct" : "";
  const name = {
    level: "ltp", near: "ltp", day: "change_pct", fall: `fall_from_high${suffix}`, rise: `rise_from_low${suffix}`,
  }[kind];
  const op = kind === "near" ? "crosses_below" : kind === "fall" || kind === "rise" ? "crosses_above" : "";
  return { left: { kind: "field", name }, op, right: { kind: "constant", value: Number.NaN } };
}

function measured(watch: WatchSpec): string {
  if (watch.kind === "option") return OPTION_MEASURES[watch.measure].label.replace(/^(?!IV)./, (letter) => letter.toLowerCase());
  if (watch.kind === "legs" || watch.kind === "atm") return "premium";
  return watch.measure === "premium" ? "premium" : "P&L";
}

/** "NIFTY 24000 straddle premium goes above 200 points", as it will be saved. */
export function describeWatchRule(
  watch: WatchSpec, condition: Condition, position?: WatchablePosition,
): string {
  const name = watch.label ?? "This";
  const value = condition.right.kind === "constant" ? condition.right.value : Number.NaN;
  const unit = watchUnit(watch);
  switch (watchRuleKind(watch, condition)) {
    case "near": {
      const exit = watch.kind === "run"
        ? position?.rules.find((rule) => rule.key === watch.rule)?.label ?? "its exit"
        : watch.kind === "position" && watch.measure === "target" ? "its target" : "its stop";
      return `${name} is within ${formatAmount(value, unit)} of ${exit}`;
    }
    case "day":
      return `${name} premium is ${condition.op === "crosses_below" ? "down" : "up"} ${Math.abs(value)}% today`;
    case "fall":
    case "rise": {
      const shown = field(condition).endsWith("_pct") ? `${value}%` : formatAmount(value, unit);
      return condition.left.kind === "field" && condition.left.name.startsWith("fall")
        ? `${name} ${measured(watch)} falls ${shown} from its high`
        : `${name} ${measured(watch)} rises ${shown} from its low`;
    }
    default:
      return `${name} ${measured(watch)} goes ${condition.op === "crosses_below" ? "below" : "above"} ${formatAmount(value, unit)}`;
  }
}

/** What is still missing, in the words the form uses. */
export function watchRuleIssue(
  watch: WatchSpec, condition: Condition | undefined, position?: WatchablePosition,
): string | null {
  if (!condition) return "Choose the rule.";
  const kind = watchRuleKind(watch, condition);
  if (condition.op === "") return "Choose the direction: up or down.";
  if (watch.kind === "position" && watch.measure !== "pnl" && watch.level === undefined && position?.[watch.measure] == null) {
    return `Enter the ${watch.measure} price.`;
  }
  const value = condition.right.kind === "constant" ? condition.right.value : Number.NaN;
  if (!Number.isFinite(value)) return kind === "near" ? "Enter how close." : "Enter the number.";
  if (kind === "day" ? value === 0 : kind !== "level" && value <= 0) return "Enter a number above zero.";
  return null;
}

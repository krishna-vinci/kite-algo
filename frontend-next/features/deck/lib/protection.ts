import type { OptionRunDetail, ProtectionPolicyView, ProtectionRule } from "@/lib/hosted-strategies/types";

export type Limit = {
  /** The rupee amount of the rule (a stop is shown positive). */
  amount: number;
  /** Rupees left before the rule fires; null when the run's current P&L is not known. Negative once past it. */
  away: number | null;
};

export type StopTarget = { stop: Limit | null; target: Limit | null };

function rules(detail: OptionRunDetail): ProtectionRule[] {
  const policy = detail.frozen?.protection_policy as ProtectionPolicyView | null | undefined;
  return Array.isArray(policy?.rules) ? (policy?.rules as ProtectionRule[]) : [];
}

function isNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/**
 * Stop and target of one option run, with the rupees left to each. The stop is the `stop_loss`
 * rule (a negative threshold on the run's P&L), the target the `profit_target` rule.
 */
export function stopAndTarget(detail: OptionRunDetail): StopTarget {
  const list = rules(detail).filter((rule): rule is ProtectionRule & { threshold: number } => rule.metric === "strategy_mtm" && isNumber(rule.threshold));
  const stopRule = list.find((rule) => rule.key === "stop_loss" || rule.role === "hard_stop");
  const targetRule = list.find((rule) => rule.key === "profit_target" || rule.role === "profit_target");
  const mtm = isNumber(detail.pnl?.mtm) ? detail.pnl.mtm : null;
  return {
    stop: stopRule ? { amount: Math.abs(stopRule.threshold), away: mtm == null ? null : mtm - stopRule.threshold } : null,
    target: targetRule ? { amount: targetRule.threshold, away: mtm == null ? null : targetRule.threshold - mtm } : null,
  };
}

/** Runs that still hold something: only those have a live stop and target. */
export const LIVE_RUN_STATUSES = new Set(["entered", "partial_entry", "adjusting", "exiting", "partial_exit", "cleanup_required"]);

/** The tightest stop and the nearest target across a strategy's open runs. */
export function combine(limits: StopTarget[]): StopTarget {
  const nearest = (items: (Limit | null)[]): Limit | null => {
    const found = items.filter((item): item is Limit => item != null);
    if (found.length === 0) return null;
    return found.reduce((best, item) => ((item.away ?? Infinity) < (best.away ?? Infinity) ? item : best));
  };
  return { stop: nearest(limits.map((l) => l.stop)), target: nearest(limits.map((l) => l.target)) };
}

export type RuleRow = {
  key: string;
  /** "Stop", "Target", "Index lower", "Index upper", "Premium stop", "Premium target", "Trailing", or the server's own label. */
  label: string;
  /** What the rule fires at, already in its unit. */
  threshold: number | string;
  unit: "inr" | "pts" | "pct" | "index" | "time";
  /** How far the live value is from it in that unit (negative once past); null when it cannot be read. */
  away: number | null;
  /** Trailing stop only: where it starts, how far it trails, the best profit seen, and where the stop is now. */
  trailing?: { startAt: number | null; trailBy: number | null; best: number | null; stopNow: number | null; active: boolean | null };
};

function labelOf(rule: ProtectionRule): { label: string; unit: RuleRow["unit"] } {
  const stop = rule.role === "hard_stop";
  const target = rule.role === "profit_target";
  if (rule.unit === "time" || rule.role === "time_exit") return { label: "Time exit", unit: "time" };
  if (rule.unit === "pct" && rule.metric !== "index_ltp" && rule.metric !== "strategy_mtm") return { label: stop ? "Premium stop" : target ? "Premium target" : (rule as { label?: string }).label ?? rule.key, unit: "pct" };
  if (rule.role === "trailing_stop") return { label: "Trailing", unit: rule.unit === "pct" ? "pct" : "inr" };
  if (rule.key === "max_loss_inr") return { label: "Max loss", unit: "inr" };
  if (rule.metric === "strategy_mtm") return { label: stop ? "Stop" : target ? "Target" : (rule as { label?: string }).label ?? rule.key, unit: "inr" };
  if (rule.metric === "index_ltp") return { label: rule.operator === "lte" ? "Index lower" : "Index upper", unit: "index" };
  if (rule.metric === "combined_premium") return { label: stop ? "Premium stop" : target ? "Premium target" : rule.key, unit: "pts" };
  if (rule.metric === "combined_premium_change_pct") return { label: stop ? "Premium stop" : target ? "Premium target" : rule.key, unit: "pct" };
  return { label: (rule as { label?: string }).label ?? rule.key, unit: "pts" };
}

/**
 * Every rule of a run with its distance from now: index levels against the index price, MTM rules against the run's P&L,
 * and any rule the server gave a `distance_now` for. A trailing stop carries where it starts and where its stop is now.
 */
export function ruleRows(detail: OptionRunDetail, ctx: { indexLtp: number | null }): RuleRow[] {
  const mtm = isNumber(detail.pnl?.mtm) ? detail.pnl.mtm : null;
  // The run's own combined premium, on the rules' sign convention (shorts count positive).
  const premium = isNumber(detail.pnl?.premium) ? detail.pnl.premium : null;
  return rules(detail)
    .filter((rule) => isNumber(rule.threshold) || rule.role === "trailing_stop" || (rule.unit === "time" && typeof rule.threshold === "string"))
    .map((rule) => {
      const { label, unit } = labelOf(rule);
      const level = isNumber(rule.threshold) ? rule.threshold : null;
      let away: number | null = null;
      if (isNumber(rule.distance_now)) away = rule.distance_now;
      else if (level == null) away = null;
      else if (rule.metric === "strategy_mtm" && mtm != null) away = rule.operator === "lte" ? mtm - level : level - mtm;
      else if (rule.metric === "combined_premium" && premium != null) away = rule.operator === "gte" ? level - premium : premium - level;
      else if (rule.metric === "index_ltp" && ctx.indexLtp != null) away = rule.operator === "lte" ? ctx.indexLtp - level : level - ctx.indexLtp;
      const row: RuleRow = { key: rule.key, label, threshold: (unit === "inr" || unit === "pct") && rule.role === "hard_stop" && isNumber(rule.threshold) ? Math.abs(rule.threshold) : rule.threshold, unit, away };
      if (rule.role === "trailing_stop") {
        // The live state comes on the run when the server sends it there, otherwise on the rule.
        const state = detail.trailing ?? rule;
        row.trailing = {
          startAt: isNumber(rule.activate_at) ? rule.activate_at : null,
          trailBy: isNumber(rule.trail_by) ? rule.trail_by : null,
          best: isNumber(state.best) ? state.best : null,
          stopNow: isNumber(state.stop_now) ? state.stop_now : null,
          active: typeof state.activated === "boolean" ? state.activated : null,
        };
      }
      return row;
    });
}

/** One list for a strategy with several open runs: each rule once, the one nearest to firing. */
export function mergeRows(lists: RuleRow[][]): RuleRow[] {
  const byKey = new Map<string, RuleRow>();
  for (const row of lists.flat()) {
    const have = byKey.get(row.key);
    if (!have || (row.away ?? Infinity) < (have.away ?? Infinity)) byKey.set(row.key, row);
  }
  return [...byKey.values()];
}

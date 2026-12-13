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
  const list = rules(detail).filter((rule) => rule.metric === "strategy_mtm" && isNumber(rule.threshold));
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

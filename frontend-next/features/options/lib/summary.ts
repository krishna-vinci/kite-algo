import type { StrategyFamily } from "@/lib/options/types";

/** Profit chance as a percent, whether the server sends 0.62 or 62. */
export function popPercent(pop: number | null | undefined): number | null {
  if (pop == null || !Number.isFinite(pop)) return null;
  return pop <= 1 ? pop * 100 : pop;
}

/** How much is made for each rupee risked; null when either side has no limit or nothing is at risk. */
export function rewardRisk(maxProfit: number | null, maxLoss: number | null): number | null {
  if (maxProfit == null || maxLoss == null) return null;
  const risk = Math.abs(maxLoss);
  return risk > 0 ? maxProfit / risk : null;
}

export type MarginView = { required: number; available: number | null; short: boolean; shortBy: number };

export function marginView(margin: { required_inr: number; available_inr: number | null } | null | undefined): MarginView | null {
  if (!margin || !Number.isFinite(margin.required_inr)) return null;
  const available = margin.available_inr;
  const shortBy = available != null ? Math.max(0, margin.required_inr - available) : 0;
  return { required: margin.required_inr, available, short: shortBy > 0, shortBy };
}

export const FAMILY_NAMES: Record<StrategyFamily, string> = {
  directional: "Directional",
  neutral_short_premium: "Neutral, short premium",
  long_vol: "Long volatility",
};

/** Names for the two index levels: a directional trade has a level against it and one with it. */
export function indexLevelLabels(family: StrategyFamily | undefined, bias: string | null | undefined): { lower: string; upper: string } {
  if (family === "directional") {
    return bias === "bearish"
      ? { lower: "Index level with the view", upper: "Index level against the view" }
      : { lower: "Index level against the view", upper: "Index level with the view" };
  }
  return { lower: "Index lower level", upper: "Index upper level" };
}

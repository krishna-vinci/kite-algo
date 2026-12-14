import type { ExitRules, PreviewRule, StrategyFamily } from "@/lib/options/types";

/** What the owner has typed. Text, so a half-typed number is not lost. */
export type ExitsDraft = {
  indexLower: string;
  indexUpper: string;
  premiumStop: string;
  premiumStopUnit: "pts" | "pct";
  premiumTarget: string;
  premiumTargetUnit: "pts" | "pct";
  mtmStop: string;
  mtmTarget: string;
  trailing: boolean;
  trailStart: string;
  trailBy: string;
};

export const EMPTY_EXITS: ExitsDraft = {
  indexLower: "",
  indexUpper: "",
  premiumStop: "",
  premiumStopUnit: "pts",
  premiumTarget: "",
  premiumTargetUnit: "pts",
  mtmStop: "",
  mtmTarget: "",
  trailing: false,
  trailStart: "",
  trailBy: "",
};

const text = (value: number | null | undefined, digits = 2) =>
  value == null || !Number.isFinite(value) ? "" : String(Number(value.toFixed(digits)));

/** The form the server's defaults fill in. Percent is used when the server gave one and no points. */
export function draftFromDefaults(defaults: ExitRules | undefined): ExitsDraft {
  const d = defaults ?? {};
  const stopPts = d.premium_stop_pts != null;
  const targetPts = d.premium_target_pts != null;
  return {
    indexLower: text(d.index_lower, 0),
    indexUpper: text(d.index_upper, 0),
    premiumStop: stopPts ? text(d.premium_stop_pts) : text(d.premium_stop_pct, 1),
    premiumStopUnit: stopPts || d.premium_stop_pct == null ? "pts" : "pct",
    premiumTarget: targetPts ? text(d.premium_target_pts) : text(d.premium_target_pct, 1),
    premiumTargetUnit: targetPts || d.premium_target_pct == null ? "pts" : "pct",
    mtmStop: text(d.mtm_stop_inr, 0),
    mtmTarget: text(d.mtm_target_inr, 0),
    trailing: d.trailing != null,
    trailStart: text(d.trailing?.activate_at_inr, 0),
    trailBy: text(d.trailing?.trail_by_inr, 0),
  };
}

/** Which inputs a family shows. */
export function visibleExits(family: StrategyFamily | undefined): { index: boolean; premium: boolean } {
  return { index: family !== "long_vol", premium: family !== "directional" };
}

const num = (value: string): number | null => {
  const t = value.trim();
  if (t === "") return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : Number.NaN;
};

export type ExitsRead = { exits: ExitRules } | { problem: string };

/** The `exits` to send, or the first thing to correct. Only the family's own inputs are read. */
export function readExits(draft: ExitsDraft, family: StrategyFamily | undefined, spot: number | null): ExitsRead {
  const show = visibleExits(family);
  const exits: ExitRules = {};
  const positive = (label: string, value: string): number | null | "bad" => {
    const n = num(value);
    if (n === null) return null;
    return Number.isNaN(n) || n <= 0 ? "bad" : n;
  };
  const fields: [string, string, (n: number) => void][] = [
    ["MTM stop", draft.mtmStop, (n) => (exits.mtm_stop_inr = n)],
    ["MTM target", draft.mtmTarget, (n) => (exits.mtm_target_inr = n)],
  ];
  if (show.premium) {
    fields.push(
      ["Premium stop", draft.premiumStop, (n) => (draft.premiumStopUnit === "pts" ? (exits.premium_stop_pts = n) : (exits.premium_stop_pct = n))],
      ["Premium target", draft.premiumTarget, (n) => (draft.premiumTargetUnit === "pts" ? (exits.premium_target_pts = n) : (exits.premium_target_pct = n))],
    );
  }
  for (const [label, value, set] of fields) {
    const n = positive(label, value);
    if (n === "bad") return { problem: `${label} must be more than zero.` };
    if (n !== null) set(n);
  }
  if (show.index) {
    const lower = num(draft.indexLower);
    const upper = num(draft.indexUpper);
    if (Number.isNaN(lower) || Number.isNaN(upper)) return { problem: "Index levels must be numbers." };
    if (lower !== null) exits.index_lower = lower;
    if (upper !== null) exits.index_upper = upper;
    if (lower !== null && upper !== null && lower >= upper) return { problem: "The lower index level must be below the upper one." };
    if (spot != null && lower !== null && lower >= spot) return { problem: "The lower index level must be below today's price." };
    if (spot != null && upper !== null && upper <= spot) return { problem: "The upper index level must be above today's price." };
  }
  if (draft.trailing) {
    const start = num(draft.trailStart);
    const by = num(draft.trailBy);
    if (start === null || by === null || Number.isNaN(start) || Number.isNaN(by) || start <= 0 || by <= 0) {
      return { problem: "Trailing needs a profit to start at and an amount to trail by, both more than zero." };
    }
    exits.trailing = { metric: "strategy_mtm", activate_at_inr: start, trail_by_inr: by };
  } else {
    exits.trailing = null;
  }
  return { exits };
}

/** The rule on the server's list that belongs to an exit input. */
export type ExitKind = "index_lower" | "index_upper" | "premium_stop" | "premium_target" | "mtm_stop" | "mtm_target";

const SUFFIX: Record<ExitKind, string[]> = {
  index_lower: ["index-lower", "lower-emergency"],
  index_upper: ["index-upper", "upper-emergency"],
  premium_stop: ["combined-stop"],
  premium_target: ["combined-target"],
  mtm_stop: ["mtm-stop", "stop_loss"],
  mtm_target: ["mtm-target", "profit_target"],
};

export function ruleFor(rules: PreviewRule[] | undefined, kind: ExitKind): PreviewRule | undefined {
  return rules?.find((rule) => SUFFIX[kind].some((suffix) => rule.key === suffix || rule.key.endsWith(suffix)));
}

/**
 * What an input means in other units. Premium points are rupees on the quantity of one lot of the legs; a percent is a
 * share of the combined premium (in points).
 */
export function premiumEquivalent(
  value: string,
  unit: "pts" | "pct",
  combinedPremiumPts: number | null,
  quantity: number | null,
): { pts: number | null; inr: number | null } {
  const n = num(value);
  if (n === null || Number.isNaN(n)) return { pts: null, inr: null };
  const pts = unit === "pts" ? n : combinedPremiumPts != null ? (combinedPremiumPts * n) / 100 : null;
  return { pts, inr: pts != null && quantity != null ? pts * quantity : null };
}

/** An index level against the price: points and percent, signed. */
export function levelFromSpot(level: string, spot: number | null): { pts: number; pct: number } | null {
  const n = num(level);
  if (n === null || Number.isNaN(n) || spot == null || spot === 0) return null;
  return { pts: n - spot, pct: ((n - spot) / spot) * 100 };
}

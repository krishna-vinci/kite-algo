import type { ExitRules, PreviewRule, StrategyFamily } from "@/lib/options/types";

/** Where the time exit starts when the server does not say. */
export const DEFAULT_TIME_EXIT = "15:15";

/** What the owner has typed. Text, so a half-typed number is not lost. Every percent is of the entry net premium. */
export type ExitsDraft = {
  indexLower: string;
  indexUpper: string;
  /** Percent. */
  premiumStop: string;
  /** Percent. */
  premiumTarget: string;
  trailing: boolean;
  /** Percent gain to start trailing at. */
  trailStart: string;
  /** Percent given back from the best gain. */
  trailGiveback: string;
  timeExit: boolean;
  /** "HH:MM". */
  timeAt: string;
  /** Rupees; empty is off. */
  maxLoss: string;
};

export const EMPTY_EXITS: ExitsDraft = {
  indexLower: "",
  indexUpper: "",
  premiumStop: "",
  premiumTarget: "",
  trailing: false,
  trailStart: "",
  trailGiveback: "",
  timeExit: true,
  timeAt: DEFAULT_TIME_EXIT,
  maxLoss: "",
};

const text = (value: number | null | undefined, digits = 2) =>
  value == null || !Number.isFinite(value) ? "" : String(Number(value.toFixed(digits)));

/** The form the server's defaults fill in. A time exit is on at 15:15 unless the server says null. */
export function draftFromDefaults(defaults: ExitRules | undefined): ExitsDraft {
  const d = defaults ?? {};
  const timeOff = d.time_exit === null;
  return {
    indexLower: text(d.index_lower, 0),
    indexUpper: text(d.index_upper, 0),
    premiumStop: text(d.premium_stop_pct, 1),
    premiumTarget: text(d.premium_target_pct, 1),
    trailing: d.trailing_pct != null,
    trailStart: text(d.trailing_pct?.activate_pct, 1),
    trailGiveback: text(d.trailing_pct?.giveback_pct, 1),
    timeExit: !timeOff,
    timeAt: d.time_exit || DEFAULT_TIME_EXIT,
    maxLoss: text(d.max_loss_inr, 0),
  };
}

/** Which inputs a family shows. Index inputs are for every family but long vol. */
export function visibleExits(family: StrategyFamily | undefined): { index: boolean } {
  return { index: family !== "long_vol" };
}

const num = (value: string): number | null => {
  const t = value.trim();
  if (t === "") return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : Number.NaN;
};

export type ExitsRead = { exits: ExitRules } | { problem: string };

/** The `exits` to send (every key, `null` for off), or the first thing to correct. Only the family's own inputs are read. */
export function readExits(draft: ExitsDraft, family: StrategyFamily | undefined, spot: number | null): ExitsRead {
  const show = visibleExits(family);
  const exits: ExitRules = {
    index_lower: null,
    index_upper: null,
    premium_stop_pct: null,
    premium_target_pct: null,
    trailing_pct: null,
    time_exit: null,
    max_loss_inr: null,
  };
  const positive = (value: string): number | null | "bad" => {
    const n = num(value);
    if (n === null) return null;
    return Number.isNaN(n) || n <= 0 ? "bad" : n;
  };
  const stop = positive(draft.premiumStop);
  if (stop === "bad") return { problem: "Premium stop must be more than zero." };
  // Paying a premium can lose at most all of it; selling one can lose more than it brought.
  if (stop !== null && family !== "neutral" && family !== "neutral_short_premium" && stop > 100) return { problem: "Premium stop cannot be more than 100% of what you paid." };
  exits.premium_stop_pct = stop;
  const target = positive(draft.premiumTarget);
  if (target === "bad") return { problem: "Profit target must be more than zero." };
  if (target !== null && (family === "neutral" || family === "neutral_short_premium") && target > 100) return { problem: "You cannot keep more than 100% of the credit." };
  exits.premium_target_pct = target;
  if (show.index) {
    const lower = num(draft.indexLower);
    const upper = num(draft.indexUpper);
    if (Number.isNaN(lower) || Number.isNaN(upper)) return { problem: "Index levels must be numbers." };
    exits.index_lower = lower;
    exits.index_upper = upper;
    if (lower !== null && upper !== null && lower >= upper) return { problem: "The lower index level must be below the upper one." };
    if (spot != null && lower !== null && lower >= spot) return { problem: "The lower index level must be below today's price." };
    if (spot != null && upper !== null && upper <= spot) return { problem: "The upper index level must be above today's price." };
  }
  if (draft.trailing) {
    const start = num(draft.trailStart);
    const give = num(draft.trailGiveback);
    if (start === null || give === null || Number.isNaN(start) || Number.isNaN(give) || start <= 0 || give <= 0) {
      return { problem: "Trailing needs a gain to start at and an amount to give back, both more than zero." };
    }
    exits.trailing_pct = { activate_pct: start, giveback_pct: give };
  }
  if (draft.timeExit) {
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(draft.timeAt)) return { problem: "Give the time exit as a time, like 15:15." };
    exits.time_exit = draft.timeAt;
  }
  const cap = positive(draft.maxLoss);
  if (cap === "bad") return { problem: "Max loss must be more than zero, or empty for none." };
  exits.max_loss_inr = cap;
  return { exits };
}

/** The rule on the server's list that belongs to an exit input. */
export type ExitKind = "index_lower" | "index_upper" | "premium_stop" | "premium_target" | "trailing" | "time_exit" | "max_loss";

const SUFFIX: Record<ExitKind, string[]> = {
  index_lower: ["index-lower", "lower-emergency", "index_lower"],
  index_upper: ["index-upper", "upper-emergency", "index_upper"],
  premium_stop: ["premium-stop", "premium_stop", "combined-stop"],
  premium_target: ["premium-target", "premium_target", "combined-target"],
  trailing: ["trailing_stop", "trailing"],
  time_exit: ["time-exit", "time_exit"],
  max_loss: ["max_loss_inr", "max-loss", "max_loss"],
};

export function ruleFor(rules: PreviewRule[] | undefined, kind: ExitKind): PreviewRule | undefined {
  const byKey = rules?.find((rule) => SUFFIX[kind].some((suffix) => rule.key === suffix || rule.key.endsWith(suffix)));
  if (byKey) return byKey;
  // Fall back to what the rule is, when its key is not one we know.
  if (kind === "premium_stop") return rules?.find((rule) => rule.unit === "pct" && rule.role === "hard_stop");
  if (kind === "premium_target") return rules?.find((rule) => rule.unit === "pct" && rule.role === "profit_target");
  if (kind === "trailing") return rules?.find((rule) => rule.role === "trailing_stop");
  if (kind === "time_exit") return rules?.find((rule) => rule.unit === "time");
  return undefined;
}

/** A percent of the entry premium, in rupees. `base` is the entry net premium (or max profit) in rupees. */
export function pctInr(value: string, base: number | null): number | null {
  const n = num(value);
  if (n === null || Number.isNaN(n) || base == null) return null;
  return (base * n) / 100;
}

/** An index level against the price: points and percent, signed. */
export function levelFromSpot(level: string, spot: number | null): { pts: number; pct: number } | null {
  const n = num(level);
  if (n === null || Number.isNaN(n) || spot == null || spot === 0) return null;
  return { pts: n - spot, pct: ((n - spot) / spot) * 100 };
}

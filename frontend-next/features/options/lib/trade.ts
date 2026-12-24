import { toApiLegs } from "@/features/options/lib/builder-legs";
import type { PayoffLeg } from "@/features/options/lib/payoff";
import { DEFAULT_STRUCTURE, REAL_MONEY, isLiveStructure, realMoneyUnavailable, type Money } from "@/features/options/lib/ready-made";
import type { ExitRules, OptionUnderlying, ReadyMadeParams, TradeTag } from "@/lib/options/types";

/** The distance and wing a tile starts from (strikes away from the price, strikes to the protective leg). */
export const TILE_DEFAULTS: Record<string, { distance?: number; wing?: number }> = {
  buy_call: { distance: 0 },
  buy_put: { distance: 0 },
  bull_call_spread: { distance: 0, wing: 2 },
  bear_put_spread: { distance: 0, wing: 2 },
  iron_condor: { distance: 4, wing: 2 },
  short_strangle: { distance: 4 },
  long_strangle: { distance: 4 },
  short_straddle: {},
  long_straddle: {},
};

/** What a tile asks the server for. */
export function tileParams(structure: string, underlying: OptionUnderlying, expiry: string, lots: number): ReadyMadeParams {
  const d = TILE_DEFAULTS[structure] ?? { distance: 4, wing: 2 };
  return {
    structure,
    underlying,
    expiry,
    lots,
    ...(d.distance !== undefined ? { distance_strikes: d.distance } : {}),
    ...(d.wing !== undefined ? { wing_width: d.wing } : {}),
  };
}

/** The earliest expiry among the legs: the one the trade runs to first. */
export function nearestExpiry(legs: PayoffLeg[], fallback: string): string {
  const dates = legs.map((l) => l.expiry).filter((e): e is string => Boolean(e)).sort();
  return dates[0] ?? fallback;
}

type ParamsInput = {
  structure: string;
  underlying: OptionUnderlying;
  legs: PayoffLeg[];
  fallbackExpiry: string;
  exits?: ExitRules;
  tag?: TradeTag | null;
};

/** The body for a preview or a launch: the legs as they are on screen, the exits, and the tag. */
export function buildParams({ structure, underlying, legs, fallbackExpiry, exits, tag }: ParamsInput): ReadyMadeParams {
  return {
    structure,
    underlying,
    expiry: nearestExpiry(legs, fallbackExpiry),
    lots: legs[0]?.lots ?? 1,
    legs: toApiLegs(legs, fallbackExpiry),
    ...(exits ? { exits } : {}),
    ...(tag ? { tag } : {}),
  };
}

/** The IST clock time as HH:mm. */
function istClock(at: Date): string {
  return new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false }).format(at);
}

/**
 * A strategy name that is new for every launch: the structure, its strikes, the expiry and the IST time it was pressed,
 * such as "NIFTY bull call spread 25900/26000, 2026-12-22, 09:45". The server refuses a second strategy with the same name.
 */
export function launchName(underlying: string, structureName: string, legs: PayoffLeg[], expiry: string, at: Date): string {
  const strikes = [...new Set(legs.map((l) => l.strike))].sort((a, b) => a - b).join("/");
  return `${underlying} ${structureName.toLowerCase()}${strikes ? ` ${strikes}` : ""}, ${expiry}, ${istClock(at)}`;
}

/**
 * What the server's admission asks the account to hold for the trade: the premium of every leg, bought and sold alike,
 * times the lot size and the lots. Null with no legs.
 */
export function premiumNeeded(legs: PayoffLeg[]): number | null {
  if (legs.length === 0) return null;
  return legs.reduce((sum, leg) => sum + Math.abs(leg.premium) * leg.lotSize * leg.lots, 0);
}

/** The need plus 10%, rounded up to the next 1,000: a starting amount for real money. */
export function suggestedMoney(need: number): number {
  return Math.ceil((need * 1.1) / 1000) * 1000;
}

type GateInput = {
  money: Money;
  structure: string | null;
  tag: TradeTag | null;
  legs: PayoffLeg[];
  exitsProblem: string | null;
  previewReady: boolean;
  amount: number;
  /** The premium of every leg, from `premiumNeeded`. The amount must cover it. */
  need?: number | null;
  /** The server's offer, for the real-money checks. */
  options: Parameters<typeof realMoneyUnavailable>[0];
  practiceScope: string | undefined;
};

/** Why Trade cannot be pressed yet, or null. The first thing to fix, in the order the owner meets them. */
export function tradeProblem(input: GateInput): string | null {
  if (input.legs.length === 0) return "Pick a strategy or add legs from the chain.";
  if (!input.structure) return "Custom trades cannot be launched yet. Pick a ready-made strategy to launch.";
  if (input.exitsProblem) return input.exitsProblem;
  if (!input.tag) return "Choose Plan or Intuition first.";
  if (input.money === REAL_MONEY) {
    const unavailable = realMoneyUnavailable(input.options);
    if (unavailable) return unavailable;
    if (!isLiveStructure(input.structure)) return "Real money takes hedged trades only: an iron condor or a spread.";
    if (input.legs.some((leg) => leg.lots !== 1)) return "Real money starts with exactly 1 lot.";
  } else if (!input.practiceScope) {
    return "No practice account is available.";
  }
  if (!(input.amount > 0)) return "Enter the money to give it.";
  if (input.need != null && input.amount < Math.ceil(input.need)) return `Give it at least ₹${Math.ceil(input.need).toLocaleString("en-IN")}.`;
  if (!input.previewReady) return "Waiting for the preview.";
  return null;
}

export { DEFAULT_STRUCTURE };

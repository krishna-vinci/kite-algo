import type { PayoffLeg } from "@/features/options/lib/payoff";
import { detectStructure } from "@/features/options/lib/structures";
import type { OptionChain, OptionChainRow, ReadyMadeLeg, ReadyMadePreview } from "@/lib/options/types";

let counter = 0;
export const newLegId = () => `leg-${Date.now()}-${(counter += 1)}`;

/** The strikes of a chain, ascending. */
export function strikesOf(chain: Pick<OptionChain, "chain" | "strikes"> | undefined): number[] {
  const fromRows = (chain?.chain ?? []).map((r) => r.strike).filter((s): s is number => s != null);
  const list = fromRows.length > 0 ? fromRows : (chain?.strikes ?? []);
  return [...new Set(list)].sort((a, b) => a - b);
}

/** The gap between neighbouring strikes (the smallest one). */
export function strikeStep(strikes: number[]): number {
  let best = Infinity;
  for (let i = 1; i < strikes.length; i++) best = Math.min(best, strikes[i] - strikes[i - 1]);
  return Number.isFinite(best) ? best : 50;
}

/** `strike` moved `n` listed strikes up (or down); null when there is no such strike. With no list, by `fallbackStep`. */
export function stepStrike(strikes: number[], strike: number, n: number, fallbackStep = 50): number | null {
  if (strikes.length === 0) return strike + n * fallbackStep;
  const at = strikes.indexOf(strike);
  if (at < 0) return null;
  return strikes[at + n] ?? null;
}

type StrikeLists = (expiry: string | undefined) => number[];

function moveAll(legs: PayoffLeg[], ids: Record<string, number>, strikesFor: StrikeLists): PayoffLeg[] | null {
  const moved = legs.map((leg) => {
    const n = ids[leg.id];
    if (!n) return leg;
    const strike = stepStrike(strikesFor(leg.expiry), leg.strike, n);
    return strike == null ? null : { ...leg, strike };
  });
  return moved.every((leg): leg is PayoffLeg => leg != null) ? moved : null;
}

/** Every strike up or down by `dir` strikes. Null when one would run off the chain. */
export function shiftLegs(legs: PayoffLeg[], dir: 1 | -1, strikesFor: StrikeLists): PayoffLeg[] | null {
  return moveAll(legs, Object.fromEntries(legs.map((l) => [l.id, dir])), strikesFor);
}

/** The short strikes `dir` strikes further apart (or closer), wings staying the same distance from them. */
export function widenLegs(legs: PayoffLeg[], dir: 1 | -1, strikesFor: StrikeLists): PayoffLeg[] | null {
  const { structure, roles } = detectStructure(legs);
  if (!structure) return null;
  const moves: Record<string, number> = {};
  if (structure === "iron_condor") {
    moves[roles.shortCall!] = dir;
    moves[roles.longCall!] = dir;
    moves[roles.shortPut!] = -dir;
    moves[roles.longPut!] = -dir;
  } else if (structure.endsWith("strangle") || structure.endsWith("straddle")) {
    moves[roles.call!] = dir;
    moves[roles.put!] = -dir;
  } else if (structure === "bull_call_spread") {
    moves[roles.shortCall!] = dir;
  } else if (structure === "bear_put_spread") {
    moves[roles.shortPut!] = -dir;
  } else return null;
  const next = moveAll(legs, moves, strikesFor);
  if (!next) return null;
  // Strikes must not cross: a call stays at or above its put, a spread keeps its order.
  const check = detectStructure(next);
  return check.structure ? next : null;
}

/** The wings `dir` strikes further out (or closer): the distance between each short and its protective long. */
export function hedgeLegs(legs: PayoffLeg[], dir: 1 | -1, strikesFor: StrikeLists): PayoffLeg[] | null {
  const { structure, roles } = detectStructure(legs);
  if (structure !== "iron_condor") return null;
  const next = moveAll(legs, { [roles.longCall!]: dir, [roles.longPut!]: -dir }, strikesFor);
  return next && detectStructure(next).structure === "iron_condor" ? next : null;
}

/** One leg's strike up or down. */
export function moveStrike(legs: PayoffLeg[], id: string, dir: 1 | -1, strikesFor: StrikeLists): PayoffLeg[] | null {
  return moveAll(legs, { [id]: dir }, strikesFor);
}

/** Legs for the builder from a server preview: strikes, sides and lots exactly as the server picked them. */
export function legsFromPreview(preview: Pick<ReadyMadePreview, "legs" | "expiry">, lotSizeOf: (strike: number, type: "CE" | "PE") => number): PayoffLeg[] {
  return preview.legs.map((leg) => {
    const lotSize = lotSizeOf(leg.strike, leg.option_type);
    return {
      id: newLegId(),
      optionType: leg.option_type,
      side: leg.side,
      strike: leg.strike,
      premium: leg.price,
      lots: Math.max(1, Math.round(leg.quantity / Math.max(1, lotSize))),
      lotSize,
      expiry: preview.expiry,
    };
  });
}

function rowFor(chain: OptionChain | undefined, strike: number): OptionChainRow | undefined {
  return chain?.chain.find((row) => row.strike === strike);
}

/**
 * Legs priced from their own expiry's chain: price, volatility, Greeks and lot size follow the market.
 * A leg whose contract is not in the chain keeps what it had and is flagged `missing`.
 */
export function repriceLegs(legs: PayoffLeg[], chains: ReadonlyMap<string, OptionChain | undefined>): { legs: PayoffLeg[]; missing: Set<string> } {
  const missing = new Set<string>();
  const priced = legs.map((leg) => {
    const chain = leg.expiry ? chains.get(leg.expiry) : undefined;
    const contract = rowFor(chain, leg.strike)?.[leg.optionType === "CE" ? "ce" : "pe"];
    if (!contract || contract.ltp == null) {
      if (chain) missing.add(leg.id);
      return leg;
    }
    return {
      ...leg,
      premium: contract.ltp,
      lotSize: contract.lot_size ?? leg.lotSize,
      iv: contract.iv != null && contract.iv_source !== "expiry_fallback" ? contract.iv : leg.iv ?? null,
      delta: contract.delta,
      gamma: contract.gamma,
      theta: contract.theta,
      vega: contract.vega,
    };
  });
  return { legs: priced, missing };
}

export function toApiLegs(legs: PayoffLeg[], fallbackExpiry: string): ReadyMadeLeg[] {
  return legs.map((leg) => ({ option_type: leg.optionType, strike: leg.strike, side: leg.side, lots: leg.lots, expiry: leg.expiry ?? fallbackExpiry }));
}

/** A stable text of what the legs are, to tell "same trade" from "edited". */
export function legsSignature(legs: PayoffLeg[]): string {
  return legs
    .map((l) => `${l.expiry ?? ""}|${l.optionType}|${l.strike}|${l.side}|${l.lots}`)
    .sort()
    .join(";");
}

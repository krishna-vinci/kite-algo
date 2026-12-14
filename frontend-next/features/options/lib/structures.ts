import { STRUCTURES } from "@/features/options/lib/ready-made";
import type { PayoffLeg } from "@/features/options/lib/payoff";
import type { StrategyFamily } from "@/lib/options/types";

export type StructureTab = "bullish" | "bearish" | "neutral" | "others";
export const STRUCTURE_TABS: { id: StructureTab; label: string }[] = [
  { id: "bullish", label: "Bullish" },
  { id: "bearish", label: "Bearish" },
  { id: "neutral", label: "Neutral" },
  { id: "others", label: "Others" },
];

export type StructureMeta = {
  id: string;
  name: string;
  tab: StructureTab;
  family: StrategyFamily;
  bias: "bullish" | "bearish" | "neutral";
  /** Payoff shape as points in a 24 x 24 box, for the tile icon. */
  shape: [number, number][];
};

const META: Record<string, Omit<StructureMeta, "id" | "name">> = {
  buy_call: { tab: "bullish", family: "directional", bias: "bullish", shape: [[2, 18], [12, 18], [22, 4]] },
  bull_call_spread: { tab: "bullish", family: "directional", bias: "bullish", shape: [[2, 16], [8, 16], [16, 6], [22, 6]] },
  buy_put: { tab: "bearish", family: "directional", bias: "bearish", shape: [[2, 4], [12, 18], [22, 18]] },
  bear_put_spread: { tab: "bearish", family: "directional", bias: "bearish", shape: [[2, 6], [8, 6], [16, 16], [22, 16]] },
  iron_condor: { tab: "neutral", family: "neutral_short_premium", bias: "neutral", shape: [[2, 17], [6, 17], [9, 6], [15, 6], [18, 17], [22, 17]] },
  short_straddle: { tab: "neutral", family: "neutral_short_premium", bias: "neutral", shape: [[2, 17], [12, 4], [22, 17]] },
  short_strangle: { tab: "neutral", family: "neutral_short_premium", bias: "neutral", shape: [[2, 17], [7, 6], [17, 6], [22, 17]] },
  long_straddle: { tab: "others", family: "long_vol", bias: "neutral", shape: [[2, 4], [12, 17], [22, 4]] },
  long_strangle: { tab: "others", family: "long_vol", bias: "neutral", shape: [[2, 4], [8, 14], [16, 14], [22, 4]] },
};

const FALLBACK: Omit<StructureMeta, "id" | "name"> = { tab: "others", family: "directional", bias: "neutral", shape: [[2, 12], [22, 12]] };

/** Tiles for the structures the server lists, in tab order. Unknown names go under Others. */
export function structureList(serverIds: readonly string[] | undefined): StructureMeta[] {
  const ids = serverIds && serverIds.length > 0 ? serverIds : STRUCTURES.map((s) => s.id);
  return ids.map((id) => {
    const known = STRUCTURES.find((s) => s.id === id);
    return { id, name: known?.name ?? id.replaceAll("_", " "), ...(META[id] ?? FALLBACK) };
  });
}

export function metaOf(id: string | null | undefined): StructureMeta | null {
  if (!id) return null;
  return structureList([id])[0];
}

/** Which of the structure's legs plays which part. Leg ids. */
export type Roles = Partial<Record<"shortCall" | "longCall" | "shortPut" | "longPut" | "call" | "put", string>>;
export type Detected = { structure: string | null; roles: Roles };

const sameLots = (legs: PayoffLeg[]) => legs.every((leg) => leg.lots === legs[0].lots);
const sameExpiry = (legs: PayoffLeg[]) => legs.every((leg) => (leg.expiry ?? "") === (legs[0].expiry ?? ""));

/** Name the trade the legs make, or null for a custom one. Equal lots and one expiry are required. */
export function detectStructure(legs: PayoffLeg[]): Detected {
  const none: Detected = { structure: null, roles: {} };
  if (legs.length === 0 || !sameLots(legs) || !sameExpiry(legs)) return none;
  const calls = legs.filter((l) => l.optionType === "CE");
  const puts = legs.filter((l) => l.optionType === "PE");
  const buys = (list: PayoffLeg[]) => list.filter((l) => l.side === "BUY");
  const sells = (list: PayoffLeg[]) => list.filter((l) => l.side === "SELL");

  if (legs.length === 1) {
    const only = legs[0];
    if (only.side !== "BUY") return none;
    return only.optionType === "CE" ? { structure: "buy_call", roles: { call: only.id } } : { structure: "buy_put", roles: { put: only.id } };
  }
  if (legs.length === 2 && calls.length === 2 && buys(calls).length === 1) {
    const [long] = buys(calls);
    const [short] = sells(calls);
    if (long && short && short.strike > long.strike) return { structure: "bull_call_spread", roles: { longCall: long.id, shortCall: short.id } };
    return none;
  }
  if (legs.length === 2 && puts.length === 2 && buys(puts).length === 1) {
    const [long] = buys(puts);
    const [short] = sells(puts);
    if (long && short && short.strike < long.strike) return { structure: "bear_put_spread", roles: { longPut: long.id, shortPut: short.id } };
    return none;
  }
  if (legs.length === 2 && calls.length === 1 && puts.length === 1) {
    const [c] = calls;
    const [p] = puts;
    if (c.side !== p.side || c.strike < p.strike) return none;
    const straddle = c.strike === p.strike;
    const id = `${c.side === "BUY" ? "long" : "short"}_${straddle ? "straddle" : "strangle"}`;
    return { structure: id, roles: { call: c.id, put: p.id } };
  }
  if (legs.length === 4 && calls.length === 2 && puts.length === 2) {
    const [shortCall] = sells(calls);
    const [longCall] = buys(calls);
    const [shortPut] = sells(puts);
    const [longPut] = buys(puts);
    if (shortCall && longCall && shortPut && longPut && longCall.strike > shortCall.strike && longPut.strike < shortPut.strike && shortPut.strike < shortCall.strike) {
      return { structure: "iron_condor", roles: { shortCall: shortCall.id, longCall: longCall.id, shortPut: shortPut.id, longPut: longPut.id } };
    }
  }
  return none;
}

/** Which steppers make sense for the trade. */
export function stepperSupport(structure: string | null): { shift: boolean; width: boolean; hedge: boolean } {
  if (!structure) return { shift: true, width: false, hedge: false };
  return {
    shift: true,
    width: structure === "iron_condor" || structure.endsWith("_spread") || structure.endsWith("strangle") || structure.endsWith("straddle"),
    hedge: structure === "iron_condor",
  };
}

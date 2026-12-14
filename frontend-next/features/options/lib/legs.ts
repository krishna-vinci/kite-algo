import type { OptionType, PayoffLeg } from "@/features/options/lib/payoff";

/** One contract, in lots: positive is bought, negative is sold. */
function signedLots(leg: PayoffLeg): number {
  return leg.side === "BUY" ? leg.lots : -leg.lots;
}

/**
 * The legs after a B or S on one contract. Legs on the same strike and option type net out like a
 * position: B on a bought leg adds a lot, S on it takes one away (and a sell on a flat leg turns it
 * into a sold one); at zero the leg is gone. The price kept is the one the leg was first added at.
 */
export function applyPick(legs: PayoffLeg[], pick: PayoffLeg): PayoffLeg[] {
  const index = legs.findIndex((leg) => leg.strike === pick.strike && leg.optionType === pick.optionType && (leg.expiry ?? "") === (pick.expiry ?? ""));
  if (index === -1) return [...legs, { ...pick, lots: 1 }];
  const existing = legs[index];
  const next = signedLots(existing) + (pick.side === "BUY" ? 1 : -1);
  if (next === 0) return legs.filter((_, i) => i !== index);
  const merged: PayoffLeg = { ...existing, side: next > 0 ? "BUY" : "SELL", lots: Math.abs(next) };
  return legs.map((leg, i) => (i === index ? merged : leg));
}

/** `25900CE`-style key for a contract, used to track which half of a row is showing its buttons. */
export function contractKey(strike: number | null, type: OptionType | "ce" | "pe"): string {
  return `${strike ?? ""}:${String(type).toUpperCase()}`;
}

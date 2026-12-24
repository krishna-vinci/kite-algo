/** What the Run drawer shows for one journal trade: legs from the fills, the outcome in few words. */

import { exitReasonLabel } from "@/lib/journal/format";
import type { JournalTrade } from "@/lib/journal/v3";

export type LegRow = {
  symbol: string;
  side: "Bought" | "Sold";
  quantity: number;
  entry: number | null;
  exit: number | null;
  pnl: number | null;
};

const weighted = (fills: { quantity: number; price: number }[]) => {
  const qty = fills.reduce((sum, fill) => sum + fill.quantity, 0);
  return qty > 0 ? { qty, avg: fills.reduce((sum, fill) => sum + fill.quantity * fill.price, 0) / qty } : null;
};

/** One row per leg: the direction of its first fill, the average entry, and the average exit once it closed. */
export function legRows(trade: Pick<JournalTrade, "legs">): LegRow[] {
  return trade.legs.flatMap((leg) => {
    const fills = [...leg.fills].sort((a, b) => a.at.localeCompare(b.at));
    const first = fills[0];
    if (!first) return [];
    const opening = fills.filter((fill) => fill.side === first.side);
    const closing = fills.filter((fill) => fill.side !== first.side);
    const entry = weighted(opening);
    const exit = weighted(closing);
    const bought = first.side !== "SELL";
    const closed = entry && exit ? Math.min(entry.qty, exit.qty) : 0;
    const pnl = entry && exit && closed > 0 ? (bought ? exit.avg - entry.avg : entry.avg - exit.avg) * closed : null;
    return [{ symbol: leg.symbol, side: bought ? ("Bought" as const) : ("Sold" as const), quantity: entry?.qty ?? 0, entry: entry?.avg ?? null, exit: exit?.avg ?? null, pnl }];
  });
}

/** "Target +₹331" style outcome. Open runs have no outcome. */
export function outcomeParts(trade: Pick<JournalTrade, "status" | "exit" | "pnl">): { reason: string; net: number | null } | null {
  if (trade.status !== "closed") return null;
  return { reason: trade.exit?.reason ? exitReasonLabel(trade.exit.reason) : "Closed", net: trade.pnl.net ?? trade.pnl.gross };
}

/** The result to show for a run: net after charges once closed, the mark while open. */
export function runNet(trade: Pick<JournalTrade, "status" | "pnl">): number | null {
  return trade.status === "closed" ? (trade.pnl.net ?? trade.pnl.gross) : trade.pnl.gross;
}

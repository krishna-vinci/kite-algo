/**
 * The journal writes each trade as a short story. The API sends facts (reason codes, levels, fills);
 * these functions turn them into the plain sentences the owner reads. Nothing here needs typing from the owner.
 */

import { shortSymbol } from "@/features/strategies/lib/timeline";
import { price, plainWord, rupees, signedRupees } from "@/lib/format";
import { closedBy, duration, exitReasonLabel } from "@/lib/journal/format";
import type { DayIncident, JournalTrade, TradeIncident } from "@/lib/journal/v3";

const IST = "Asia/Kolkata";

/** "10:06" in IST. */
export function clock(at: string | null | undefined): string {
  if (!at) return "";
  const date = new Date(at);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("en-GB", { timeZone: IST, hour: "2-digit", minute: "2-digit", hour12: false }).format(date);
}

/** "Wed 9 Dec" in IST. */
export function dayLabel(at: string | null | undefined): string {
  if (!at) return "";
  const date = new Date(at);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("en-GB", { timeZone: IST, weekday: "short", day: "numeric", month: "short" }).format(date).replace(",", "");
}

const sameDay = (a: string, b: string) =>
  new Intl.DateTimeFormat("en-CA", { timeZone: IST }).format(new Date(a)) === new Intl.DateTimeFormat("en-CA", { timeZone: IST }).format(new Date(b));

/** "10:06 to 10:48", "09:55 to now", or "Wed 9 Dec 09:30 to Thu 10 Dec 10:12" when it crossed a day. */
export function whenText(trade: Pick<JournalTrade, "opened_at" | "closed_at">): string {
  if (!trade.opened_at) return "";
  const from = clock(trade.opened_at);
  if (!trade.closed_at) return `${from} to now`;
  if (sameDay(trade.opened_at, trade.closed_at)) return `${from} to ${clock(trade.closed_at)}`;
  return `${dayLabel(trade.opened_at)} ${from} to ${dayLabel(trade.closed_at)} ${clock(trade.closed_at)}`;
}

const ENTRY_REASONS: Record<string, string> = {
  owner_approved: "Approved by you",
  approved: "Approved by you",
  auto: "Started by the strategy on its own",
  automatic: "Started by the strategy on its own",
  scheduled: "Started by its schedule",
};

function parametersText(parameters: Record<string, unknown> | null | undefined): string {
  if (!parameters) return "";
  const parts: string[] = [];
  for (const [key, value] of Object.entries(parameters)) {
    if (value == null || typeof value === "object") continue;
    if (key === "lots") parts.push(`${value} ${Number(value) === 1 ? "lot" : "lots"}`);
    else parts.push(`${plainWord(key).toLowerCase()} ${value}`);
  }
  return parts.join(", ");
}

/** "Bought 26000 CE, 65 at ₹41.20, sold 26100 CE, 65 at ₹14.80." from each leg's first fill. */
export function entryLegsText(trade: Pick<JournalTrade, "legs">): string {
  const parts = trade.legs.flatMap((leg) => {
    const fill = leg.fills[0];
    if (!fill) return [];
    return [`${fill.side === "SELL" ? "sold" : "bought"} ${shortSymbol(leg.symbol)}, ${fill.quantity} at ${price(fill.price)}`];
  });
  if (parts.length === 0) return "";
  const text = parts.join(", ");
  return `${text.charAt(0).toUpperCase()}${text.slice(1)}.`;
}

export function entryText(trade: JournalTrade): string {
  const entry = trade.entry;
  const reason = entry?.reason ? (ENTRY_REASONS[entry.reason] ?? plainWord(entry.reason)) : entry?.approval?.actor === "owner" ? "Approved by you" : "";
  const params = parametersText(entry?.parameters);
  const head = [clock(trade.opened_at), reason].filter(Boolean).join(". ");
  return [head ? `${head}.` : "", params ? `${params.charAt(0).toUpperCase()}${params.slice(1)}.` : "", entryLegsText(trade)].filter(Boolean).join(" ");
}

function levelText(value: number | string | null | undefined, unit: string | null | undefined): string {
  if (value == null) return "not recorded";
  if (typeof value === "string") return value;
  if (unit === "percent" || unit === "pct") return `${value}%`;
  if (unit === "inr") return value < 0 ? `−₹${Math.abs(value)}` : `₹${value}`;
  return value.toLocaleString("en-IN", { maximumFractionDigits: 2 });
}

export function exitText(trade: JournalTrade): string {
  const exit = trade.exit;
  const at = clock(exit?.triggered_at ?? trade.closed_at);
  if (!trade.closed_at && !exit) return "Not closed yet.";
  if (!exit?.reason) return `${at ? `${at}. ` : ""}Closed. The app did not record which rule closed it.`;
  if (exit.reason === "owner") return `${at}. You used Exit now.`;
  const rule = `${exitReasonLabel(exit.reason)} rule fired`;
  const detail =
    exit.level != null || exit.value != null
      ? `: level ${levelText(exit.level, exit.unit)}, live value ${levelText(exit.value, exit.unit)}`
      : "";
  return `${at}. ${rule}${detail}.`;
}

export function outcomeText(trade: JournalTrade): string {
  return trade.status === "closed" ? closedBy(trade.exit?.reason) : plainWord(trade.status);
}

export function rangeText(trade: JournalTrade): string {
  const best = trade.max_gain;
  const fall = trade.max_drawdown;
  if (best == null && fall == null) return "Not recorded";
  const parts: string[] = [];
  if (best != null) parts.push(`Best ${signedRupees(best)}`);
  if (fall != null) parts.push(`Biggest fall ${rupees(fall)}`);
  return `${parts.join(". ")}.`;
}

export function indexText(trade: JournalTrade): string {
  const index = trade.index;
  if (!index || index.move == null) return "Not recorded";
  const move = `${index.move < 0 ? "−" : "+"}${Math.abs(index.move).toLocaleString("en-IN", { maximumFractionDigits: 1 })} pts`;
  const levels = index.entry != null && index.exit != null ? ` (${index.entry.toLocaleString("en-IN")} to ${index.exit.toLocaleString("en-IN")})` : "";
  return `${move}${levels}`;
}

export function slippageText(trade: JournalTrade): string {
  if (trade.slippage == null) return "Not recorded";
  return `${signedRupees(trade.slippage)}${trade.slippage < 0 ? " (fills were worse than planned)" : trade.slippage > 0 ? " (fills were better than planned)" : ""}`;
}

export function incidentText(incident: TradeIncident | DayIncident): string {
  const count = "count" in incident && incident.count && incident.count > 1 ? `${incident.count} times: ` : "";
  const reason = incident.reason ? `${plainWord(incident.kind)} (${plainWord(incident.reason).toLowerCase()})` : plainWord(incident.kind);
  return `${count}${reason}.`;
}

/** The app's review is one paragraph of short sentences. Each becomes a line. */
export function reviewLines(text: string): string[] {
  return text
    .split(/(?<=[.!?])\s+(?=[A-Z0-9₹])/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export function holdingText(trade: JournalTrade): string {
  return duration(trade.holding_seconds);
}

/** Open trades show their mark; closed trades show the result after charges. */
export function tradeResult(trade: JournalTrade): { value: number | null; note: string } {
  const pnl = trade.pnl;
  if (trade.status === "closed") {
    const gross = pnl.gross == null ? "" : `${signedRupees(pnl.gross)} before ${rupees(pnl.charges ?? 0)} charges`;
    return { value: pnl.net, note: [outcomeText(trade), gross].filter(Boolean).join(". ") };
  }
  const stale = pnl.freshness === "stale" || pnl.freshness === "unavailable";
  return { value: pnl.gross, note: stale ? "open, price not fresh, before charges" : "open, before charges" };
}

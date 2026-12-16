/**
 * The Strategies list and dock, as plain functions of the v2 overview rows: which tab a row is in,
 * what its state says, which buttons it gets and why one is off. No React in here.
 */

import { units } from "@/lib/format";
import type {
  ExitRuleView,
  StrategyHolding,
  StrategyKind,
  StrategyRowV2,
  StrategyState,
  StrategyTab,
} from "@/lib/owner/strategies-v2";

export const TABS: { value: StrategyTab; label: string; empty: string }[] = [
  { value: "active", label: "Active", empty: "Nothing is running. Active strategies show here." },
  { value: "scheduled", label: "Scheduled", empty: "Nothing is scheduled." },
  { value: "paused", label: "Paused", empty: "Nothing is paused." },
  { value: "done", label: "Done", empty: "No finished trades yet." },
  { value: "archived", label: "Archived", empty: "Nothing is archived." },
];

export type ModeFilter = "all" | "live" | "practice";
export type KindFilter = "all" | StrategyKind;

export const isLive = (row: Pick<StrategyRowV2, "mode">) => row.mode === "live";

export function filterRows(rows: StrategyRowV2[], mode: ModeFilter, kind: KindFilter): StrategyRowV2[] {
  return rows.filter((row) => {
    if (mode === "live" && !isLive(row)) return false;
    if (mode === "practice" && isLive(row)) return false;
    return kind === "all" || row.type === kind;
  });
}

export function tabCounts(rows: StrategyRowV2[]): Record<StrategyTab, number> {
  const counts: Record<StrategyTab, number> = { active: 0, scheduled: 0, paused: 0, done: 0, archived: 0 };
  for (const row of rows) counts[row.tab] += 1;
  return counts;
}

/** Rows with a stuck action come first (an approval is answered from the strip), then real money, then the biggest mover. */
export function sortRows(rows: StrategyRowV2[]): StrategyRowV2[] {
  const rank = (row: StrategyRowV2) => (row.needs_action && row.needs_action.code !== "APPROVAL_WAITING" ? 0 : 1);
  return [...rows].sort(
    (a, b) =>
      rank(a) - rank(b) ||
      Number(isLive(b)) - Number(isLive(a)) ||
      Math.abs(b.pnl.today ?? 0) - Math.abs(a.pnl.today ?? 0) ||
      a.name.localeCompare(b.name),
  );
}

export type Strip = {
  scope: "live" | "practice";
  pnlToday: number;
  pnlTotal: number;
  /** Rows in scope whose P&L is not known. The sum leaves them out. */
  unknown: number;
  holding: number;
  approvals: number;
  needsAction: number;
};

/** The strip counts real-money rows, or practice rows when only those are shown. Archived rows never count. */
export function stripFigures(rows: StrategyRowV2[], mode: ModeFilter): Strip {
  const scope = mode === "practice" ? "practice" : "live";
  const inScope = rows.filter((row) => row.tab !== "archived" && (scope === "live") === isLive(row));
  let pnlToday = 0;
  let pnlTotal = 0;
  let unknown = 0;
  for (const row of inScope) {
    if (row.pnl.today == null && row.pnl.total == null) {
      if (!row.pending_approval && row.tab !== "done") unknown += 1;
      continue;
    }
    pnlToday += row.pnl.today ?? 0;
    pnlTotal += row.pnl.total ?? 0;
  }
  return {
    scope,
    pnlToday,
    pnlTotal,
    unknown,
    holding: inScope.filter((row) => row.holdings.length > 0).length,
    approvals: rows.filter((row) => row.tab !== "archived" && row.pending_approval != null).length,
    needsAction: rows.filter(
      (row) => row.tab !== "archived" && row.needs_action != null && row.needs_action.code !== "APPROVAL_WAITING",
    ).length,
  };
}

export type Tone = "ok" | "wait" | "red" | "off";

const STATE_LABEL: Record<StrategyState, { label: string; tone: Tone }> = {
  holding: { label: "Holding", tone: "ok" },
  entering: { label: "Entering, sending orders", tone: "ok" },
  exiting: { label: "Exiting", tone: "wait" },
  waiting_approval: { label: "Waiting for your approval", tone: "wait" },
  running: { label: "Running", tone: "ok" },
  scheduled: { label: "Scheduled", tone: "off" },
  paused: { label: "Paused", tone: "off" },
  done: { label: "Done", tone: "off" },
  error: { label: "Error", tone: "red" },
};

export function stateView(row: Pick<StrategyRowV2, "state" | "schedule_enabled" | "holdings">): { label: string; tone: Tone } {
  const base = STATE_LABEL[row.state] ?? { label: "Unknown", tone: "off" as const };
  // A paused strategy that still holds something keeps its rules running.
  if (row.state === "holding" && row.schedule_enabled === false) return { label: "Holding, paused", tone: "ok" };
  return base;
}

function sentence(text: string | null | undefined): string {
  return (text ?? "").trim();
}

/** The line under the state: when it runs next, then what happened last. */
export function stateLine(row: StrategyRowV2): string {
  if (row.tab === "done") return sentence(row.last_event_text);
  const next = row.tab === "scheduled" || row.tab === "paused" ? sentence(row.next_run_text) : "";
  const last = sentence(row.last_event_text) || sentence(row.state_text);
  return [next, last].filter(Boolean).join(" ");
}

/** "Range lower 25,733" or "Target ₹330": the level in the unit the rule uses. */
export function ruleLevel(rule: Pick<ExitRuleView, "level" | "unit">): string {
  const level = rule.level;
  if (level == null) return "";
  if (typeof level === "string") return level;
  const grouped = level.toLocaleString("en-IN", { maximumFractionDigits: 2 });
  if (rule.unit === "inr") return `₹${grouped}`;
  if (rule.unit === "pct") return `${grouped}%`;
  return grouped;
}

/** "Range lower 25,733, 45 pts away". Empty when no rule has a live value. */
export function nearestExitText(rule: ExitRuleView | null | undefined): string {
  if (!rule) return "";
  const level = ruleLevel(rule);
  const head = level ? `${rule.label} ${level}` : rule.label;
  return rule.distance_text ? `${head}, ${rule.distance_text}` : head;
}

export type RowAction = { enabled: boolean; reason?: string };

export type RowActions = {
  approve: boolean;
  reject: boolean;
  exit: boolean;
  exiting: boolean;
  /** "pause" or "resume"; null when the strategy has no schedule. */
  pause: "pause" | "resume" | null;
  /** exits opens the sheet; settings goes to the strategy's own page. */
  edit: "exits" | "settings" | null;
  unarchive: boolean;
  journal: boolean;
  archive: RowAction;
};

export function archiveAction(row: Pick<StrategyRowV2, "holdings" | "holds_text" | "has_active_job" | "archived_at" | "state">): RowAction {
  if (row.holdings.length > 0 || row.state === "entering" || row.state === "exiting") {
    return { enabled: false, reason: `Holds ${row.holds_text || "something"}. Exit first. A strategy that holds something cannot be archived.` };
  }
  if (row.has_active_job) return { enabled: false, reason: "A run is going now. Stop it first." };
  return { enabled: true };
}

export function rowActions(row: StrategyRowV2): RowActions {
  const none: RowActions = {
    approve: false,
    reject: false,
    exit: false,
    exiting: false,
    pause: null,
    edit: null,
    unarchive: false,
    journal: false,
    archive: archiveAction(row),
  };
  if (row.tab === "archived") return { ...none, unarchive: true };
  if (row.tab === "done") return { ...none, journal: true };
  if (row.pending_approval) return { ...none, approve: true, reject: true };
  const holds = row.holdings.length > 0;
  return {
    ...none,
    exit: holds && row.state !== "exiting",
    exiting: row.state === "exiting",
    pause: row.schedule_enabled == null ? null : row.schedule_enabled ? "pause" : "resume",
    edit: row.type === "options_trade" && row.option_run_id && holds ? "exits" : row.type === "code" ? "settings" : null,
  };
}

/** Rows the dock lists: strategies holding, entering, exiting or running now. Real money first. */
export function dockRows(rows: StrategyRowV2[]): StrategyRowV2[] {
  return rows
    .filter(
      (row) =>
        row.tab === "active" &&
        row.state !== "waiting_approval" &&
        (row.holdings.length > 0 || row.state === "entering" || row.state === "exiting" || row.state === "running"),
    )
    .sort(
      (a, b) =>
        Number(isLive(b)) - Number(isLive(a)) ||
        Number(b.needs_action != null) - Number(a.needs_action != null) ||
        a.name.localeCompare(b.name),
    );
}

export type ExitOrder = { action: "Buy back" | "Sell"; symbol: string; quantity: number; price: number | null };

/** What "Exit now" sends: shorts are bought back first, then longs are sold. */
export function exitOrders(holdings: StrategyHolding[]): ExitOrder[] {
  const order = (holding: StrategyHolding): ExitOrder => ({
    action: holding.quantity < 0 ? "Buy back" : "Sell",
    symbol: holding.symbol,
    quantity: Math.abs(holding.quantity),
    price: holding.live_price,
  });
  const shorts = holdings.filter((holding) => holding.quantity < 0).map(order);
  const longs = holdings.filter((holding) => holding.quantity > 0).map(order);
  return [...shorts, ...longs];
}

/** One leg in words: "Bought 26100 CE", "Sold NIFTY26D2226000CE". */
export function legName(holding: Pick<StrategyHolding, "symbol" | "quantity">): string {
  const option = holding.symbol.match(/(\d{5})(CE|PE)$/);
  const name = option ? `${option[1]} ${option[2]}` : holding.symbol;
  return `${holding.quantity < 0 ? "Sold" : "Bought"} ${name}`;
}

export function signedQuantity(quantity: number): string {
  return `${quantity < 0 ? "−" : "+"}${units(quantity)}`;
}

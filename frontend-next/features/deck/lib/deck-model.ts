import { orderState } from "@/features/portfolio/order-text";
import { ACTIVE_RUN, strategyStatus, type OverviewStatus } from "@/features/strategies/lib/overview";
import type { CheckView } from "@/features/platform/lib/readiness";
import type { Portfolio, PortfolioOrder, PortfolioPosition, StrategyOverview } from "@/lib/owner/types";

export type DeckTab = "positions" | "orders" | "strategies" | "alerts";

export const DECK_TABS: { value: DeckTab; label: string; key: string }[] = [
  { value: "positions", label: "Positions", key: "1" },
  { value: "orders", label: "Orders", key: "2" },
  { value: "strategies", label: "Strategies", key: "3" },
  { value: "alerts", label: "Alerts", key: "4" },
];

export function tabForKey(key: string): DeckTab | null {
  return DECK_TABS.find((tab) => tab.key === key)?.value ?? null;
}

/** Open or waiting for a trigger: not yet traded away, cancelled or refused. */
export function isWorkingOrder(order: Pick<PortfolioOrder, "status">): boolean {
  const status = order.status?.toUpperCase() ?? "";
  return status !== "COMPLETE" && status !== "REJECTED" && !status.startsWith("CANCELLED");
}

/** Working orders first, then the rest; newest first inside each group. */
export function sortOrders(orders: PortfolioOrder[]): PortfolioOrder[] {
  const time = (order: PortfolioOrder) => (order.placed_at ? Date.parse(order.placed_at) || 0 : 0);
  return [...orders].sort((a, b) => Number(isWorkingOrder(b)) - Number(isWorkingOrder(a)) || time(b) - time(a));
}

export function isOpenPosition(position: Pick<PortfolioPosition, "quantity">): boolean {
  return position.quantity !== 0;
}

/** Biggest result first, up or down. */
export function sortPositions(positions: PortfolioPosition[]): PortfolioPosition[] {
  return [...positions].sort((a, b) => Math.abs(b.pnl) - Math.abs(a.pnl));
}

/** Sum of the day P&L Kite reports per position; null when no position carries one. */
export function totalDayPnl(positions: PortfolioPosition[]): number | null {
  const known = positions.filter((position) => typeof position.day_pnl === "number" && Number.isFinite(position.day_pnl));
  return known.length === 0 ? null : known.reduce((sum, position) => sum + (position.day_pnl as number), 0);
}

/**
 * The account's P&L today. The backend's own figure (the one the daily loss cap uses) wins; without it
 * the sum of the positions' day P&L, and last the sum of their P&L.
 */
export function todayPnl(accountDayPnl: number | null | undefined, positions: PortfolioPosition[]): number {
  if (typeof accountDayPnl === "number" && Number.isFinite(accountDayPnl)) return accountDayPnl;
  return totalDayPnl(positions) ?? totalPnl(positions);
}

export function totalPnl(positions: PortfolioPosition[]): number {
  return positions.reduce((sum, position) => sum + (Number.isFinite(position.pnl) ? position.pnl : 0), 0);
}

export type DeckProblem = { key: string; text: string; tab: DeckTab };

/** Which tab shows the thing a failed check is about; everything else (login, prices) sits with Positions. */
const PROBLEM_TAB: Record<string, DeckTab> = { unknown_outcomes: "orders", stuck_work: "orders", ingest: "orders", heartbeats: "strategies" };

/** The same problems the top bar counts: every failed server check, in the same words. */
export function readinessProblems(checks: Pick<CheckView, "key" | "text" | "state">[]): DeckProblem[] {
  return checks
    .filter((check) => check.state === "problem")
    .map((check) => ({ key: check.key, text: check.text, tab: PROBLEM_TAB[check.key] ?? "positions" }));
}

export type DeckSummary = {
  /** Null while the portfolio has not loaded. */
  totalPnl: number | null;
  openPositions: number | null;
  workingOrders: number | null;
  problems: DeckProblem[];
};

export function summarize({
  portfolio,
  problems,
  accountDayPnl,
}: {
  portfolio: Portfolio | undefined;
  problems: DeckProblem[];
  accountDayPnl?: number | null;
}): DeckSummary {
  return {
    totalPnl: portfolio ? todayPnl(accountDayPnl, portfolio.positions) : null,
    openPositions: portfolio ? portfolio.positions.filter(isOpenPosition).length : null,
    workingOrders: portfolio ? portfolio.orders.filter(isWorkingOrder).length : null,
    problems,
  };
}

export function isRecoveryRequired(strategy: StrategyOverview): boolean {
  return strategy.last_run?.status === "recovery_required";
}

export type TabInfo = { count: number | null; attention: boolean };

/** Each tab's count is the number of rows it shows; the dot says a row needs the owner. */
export function tabInfo(input: {
  portfolio: Portfolio | undefined;
  strategies: StrategyOverview[] | undefined;
  alerts: unknown[] | undefined;
  now: Date;
}): Record<DeckTab, TabInfo> {
  const rows = input.strategies ? deckStrategies(input.strategies, input.now) : undefined;
  return {
    positions: { count: input.portfolio?.positions.length ?? null, attention: false },
    orders: {
      count: input.portfolio?.orders.length ?? null,
      attention: (input.portfolio?.orders ?? []).some((order) => orderState(order).tone === "failed"),
    },
    strategies: {
      count: rows?.length ?? null,
      attention: (rows ?? []).some(({ strategy, status }) => status.kind === "attention" || isRecoveryRequired(strategy)),
    },
    alerts: { count: input.alerts?.length ?? null, attention: false },
  };
}

const URGENCY: Record<OverviewStatus["kind"], number> = { attention: 0, waiting: 1, running: 2, scheduled: 3, idle: 4, off: 5 };

export type DeckStrategy = { strategy: StrategyOverview; status: OverviewStatus };

/**
 * Strategies worth a row: running now, holding something, waiting for the owner, needing a check
 * after a stop, or a live strategy that is scheduled. Old failed runs and idle paper ones stay out.
 */
export function deckStrategies(strategies: StrategyOverview[], now: Date): DeckStrategy[] {
  return strategies
    .map((strategy) => ({ strategy, status: strategyStatus(strategy, now) }))
    .filter(
      ({ strategy, status }) =>
        strategy.holding.length > 0 ||
        isRecoveryRequired(strategy) ||
        status.kind === "running" ||
        status.kind === "waiting" ||
        Boolean(strategy.last_run && ACTIVE_RUN.has(strategy.last_run.status)) ||
        (status.kind === "scheduled" && strategy.mode === "live"),
    )
    .sort(
      (a, b) =>
        URGENCY[a.status.kind] - URGENCY[b.status.kind] ||
        Number(b.strategy.holding.length > 0) - Number(a.strategy.holding.length > 0) ||
        a.strategy.name.localeCompare(b.strategy.name),
    );
}

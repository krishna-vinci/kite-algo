import { orderSentence, orderState } from "@/features/portfolio/order-text";
import type { CheckView } from "@/features/platform/lib/readiness";
import { runCrashed, runMessage, scheduleIsOn, strategyStatus, ACTIVE_RUN } from "@/features/strategies/lib/overview";
import { dayAndTime, dayName, isSameDay } from "@/lib/format";
import type { Portfolio, StrategiesOverview, StrategyOverview } from "@/lib/owner/types";
import type { TradingReadiness } from "@/lib/platform/types";

export type Need = { key: string; name?: string; text: string; href: string; action: string };

/**
 * Only things the owner can act on and that matter: real money, or a strategy
 * that is meant to keep running. An old paper test that crashed stays on the
 * Strategies page and out of the way here.
 */
export function buildNeeds({
  strategies,
  checks,
  unresolvedOrders,
  now,
}: {
  strategies: StrategyOverview[];
  checks: CheckView[];
  unresolvedOrders: number;
  now: Date;
}): Need[] {
  const needs: Need[] = [];
  if (unresolvedOrders > 0) {
    needs.push({
      key: "claims",
      text:
        unresolvedOrders === 1
          ? "Kite's answer to one order is not settled yet."
          : `Kite's answers to ${unresolvedOrders} orders are not settled yet.`,
      href: "/safety",
      action: "Check orders",
    });
  }
  for (const strategy of strategies) {
    const status = strategyStatus(strategy, now);
    if (status.kind === "waiting") {
      needs.push({ key: strategy.strategy_id, name: strategy.name, text: status.sentence, href: status.href, action: "Review" });
    }
    const matters = strategy.mode === "live" || scheduleIsOn(strategy) || strategy.holding.length > 0;
    if (status.kind === "attention" && matters) {
      needs.push({ key: strategy.strategy_id, name: strategy.name, text: status.sentence, href: status.href, action: "Open" });
    }
  }
  for (const check of checks) {
    if (check.state !== "problem" || check.key === "unknown_outcomes" || check.key === "stuck_work") continue;
    needs.push({
      key: `check-${check.key}`,
      text: `${check.text}.${
        check.key === "broker"
          ? " Nothing can be bought or sold until the app logs in again."
          : check.blocksBuying
            ? " Strategies cannot buy until this is fixed."
            : ""
      }`,
      href: check.key === "broker" ? "/settings" : "/safety",
      action: check.key === "broker" ? "See login" : "Open Safety",
    });
  }
  return needs;
}

export function homeHeadline({
  readiness,
  readinessFailed,
  needs,
  overview,
  now,
}: {
  readiness: TradingReadiness | undefined;
  readinessFailed: boolean;
  needs: number;
  overview: StrategiesOverview | undefined;
  now: Date;
}): { title: string; detail: string } {
  const strategies = overview?.strategies ?? [];
  const next = strategies
    .filter(scheduleIsOn)
    .sort((a, b) => (a.schedule?.next_run_at ?? "").localeCompare(b.schedule?.next_run_at ?? ""))[0];
  const running = strategies.filter((row) => row.last_run && ACTIVE_RUN.has(row.last_run.status));
  const nextText = !overview
    ? ""
    : running.length > 0
      ? `${running.map((row) => row.name).join(", ")} ${running.length === 1 ? "is" : "are"} running now.`
      : next
        ? `Next: ${next.name}, ${dayAndTime(next.schedule?.next_run_at, now)}.`
        : "No strategy is scheduled.";

  if (readinessFailed) {
    return { title: "The app's status is not known", detail: "It did not answer the safety check. Check your positions in Kite if a trade was due." };
  }
  if (!readiness) return { title: "Checking", detail: "Reading the latest state." };
  if (!readiness.entry_open) {
    // Without Kite there is no selling either, so that is never promised here.
    const kite = readiness.checks?.broker;
    if (kite && kite.status !== "ok") {
      return { title: "Kite is not connected", detail: "Nothing can be bought or sold until the app logs in again." };
    }
    return { title: "Buying is blocked", detail: `A safety check is failing. ${nextText}`.trim() };
  }
  if (needs > 0) {
    return { title: needs === 1 ? "One thing needs you" : `${needs} things need you`, detail: nextText };
  }
  return { title: "All good", detail: nextText };
}

export type ActivityItem = {
  key: string;
  at: string;
  text: string;
  by: string;
  href?: string;
  mode?: string;
  problem?: boolean;
};

/** Today's runs and orders in one list. With nothing today, the last day that had runs. */
export function buildActivity({
  overview,
  portfolio,
  now,
}: {
  overview: StrategiesOverview | undefined;
  portfolio: Portfolio | undefined;
  now: Date;
}): { title: string; items: ActivityItem[] } {
  // A strategy that runs every few minutes and says the same thing is shown once, at its latest time.
  const said = new Set<string>();
  const runs: ActivityItem[] = [...(overview?.recent_runs ?? [])]
    .filter((run) => run.started_at)
    .sort((a, b) => Date.parse(b.started_at as string) - Date.parse(a.started_at as string))
    .filter((run) => {
      const key = JSON.stringify([run.strategy_id, isSameDay(run.started_at, now), runCrashed(run), runMessage(run.last_line)]);
      return said.has(key) ? false : Boolean(said.add(key));
    })
    .map((run) => {
      const message = runMessage(run.last_line);
      const problem = runCrashed(run);
      const fallback = ACTIVE_RUN.has(run.status) ? "Running" : "Ran without a message";
      return {
        key: run.job_id,
        at: run.started_at as string,
        text: problem ? `Stopped with an error${message ? `: ${message}` : ""}` : (message ?? fallback),
        by: run.strategy_name,
        href: `/strategies/${run.strategy_id}/jobs/${run.job_id}`,
        mode: run.execution_mode,
        problem,
      };
    });
  const orders: ActivityItem[] = (portfolio?.orders ?? [])
    .filter((order) => order.placed_at)
    .map((order) => ({
      key: order.order_id,
      at: order.placed_at as string,
      text: orderSentence(order),
      by: order.strategy?.name ?? "Placed by you",
      href: order.strategy ? `/strategies/${order.strategy.strategy_id}` : undefined,
      mode: order.strategy ? "live" : undefined,
      problem: orderState(order).tone === "failed",
    }));
  const newestFirst = (a: ActivityItem, b: ActivityItem) => Date.parse(b.at) - Date.parse(a.at);
  const today = [...runs, ...orders].filter((item) => isSameDay(item.at, now)).sort(newestFirst);
  if (today.length > 0) return { title: "Today", items: today.slice(0, 8) };
  const last = [...runs].sort(newestFirst)[0];
  if (!last) return { title: "Today", items: [] };
  return {
    title: `Nothing yet today. Last activity ${dayName(last.at, now)}`,
    items: runs.filter((item) => isSameDay(item.at, new Date(last.at))).sort(newestFirst).slice(0, 6),
  };
}

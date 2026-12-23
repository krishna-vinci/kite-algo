/**
 * One strategy, in words: what it is doing and whether the owner must act.
 *
 * The most urgent fact wins. A strategy that is off, or that nobody scheduled,
 * is never described as if it were trading.
 */

import { refusalSentence } from "@/features/strategies/lib/request-text";
import { needsYou } from "@/features/strategies/lib/v2-model";
import { dayAndTime, units } from "@/lib/format";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";
import type { StrategyOverview, StrategyRun } from "@/lib/owner/types";

export type OverviewKind = "attention" | "waiting" | "running" | "scheduled" | "idle" | "off";

export type OverviewStatus = {
  kind: OverviewKind;
  label: string;
  sentence: string;
  /** Where the owner goes to act on it. */
  href: string;
};

export const ACTIVE_RUN = new Set(["queued", "starting", "running", "fencing"]);

/** "[nifty-trend] no order: ..." becomes "No order: ...". The full log keeps the original. */
export function runMessage(line: string | null | undefined): string | null {
  if (!line) return null;
  const text = line
    .replace(/^\[[^\]]+\]\s*/, "")
    .replace(/^hosted child failed:\s*/i, "")
    .replace(/^[A-Za-z]*(?:Error|Exception):\s*/, "")
    .replace(/\s*\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b/gi, "")
    .trim();
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : null;
}

export function runCrashed(run: StrategyRun | null): boolean {
  if (!run) return false;
  return (
    run.status === "failed" ||
    run.status === "hung" ||
    (run.status === "recovery_required" && run.replacement_blocked)
  );
}

export function holdingText(strategy: Pick<StrategyOverview, "holding">): string {
  if (strategy.holding.length === 0) return "Nothing";
  const [first, ...rest] = strategy.holding;
  const text = `${first.quantity < 0 ? "Short " : ""}${units(first.quantity)} ${first.symbol}`;
  return rest.length > 0 ? `${text} and ${rest.length} more` : text;
}

const SKIP_REASONS: Record<string, string> = {
  occurrence_conflict: "another run was already recorded for that time",
  misfire_window_passed: "the app was not ready in time",
  misfire_beyond_grace: "the app was not running at that time",
  overlap_skipped: "the earlier run had not finished",
};

/** A market holiday is not a problem. Anything else that skipped a run is. */
export function missedRun(strategy: StrategyOverview): string | null {
  // The next run is minutes away, and the server alerts after three problems in a row.
  if (strategy.schedule?.kind === "interval") return null;
  const last = strategy.schedule?.last_occurrence;
  if (!last?.due_at || !["skipped", "expired"].includes(last.status)) return null;
  const reason = last.skip_reason ?? "";
  if (reason.startsWith("market_")) return null;
  if (strategy.last_run?.started_at && strategy.last_run.started_at > last.due_at) return null;
  return SKIP_REASONS[reason] ?? (reason ? refusalSentence(reason) : "no reason was recorded");
}

export function scheduleIsOn(strategy: StrategyOverview): boolean {
  const schedule = strategy.schedule;
  return Boolean(strategy.enabled && schedule?.enabled && !schedule.paused && schedule.next_run_at);
}

/** What the live row says needs the owner. It knows about exits and dead approvals, so it goes before `strategyStatus`. */
export function needsStatus(row: StrategyRowV2 | undefined): OverviewStatus | null {
  if (!row?.needs_action || !needsYou(row)) return null;
  return {
    kind: "attention",
    label: "Needs you",
    sentence: row.needs_action.text,
    href: `/strategies/${row.strategy_id}?tab=activity`,
  };
}

export function strategyStatus(strategy: StrategyOverview, now: Date): OverviewStatus {
  const page = `/strategies/${strategy.strategy_id}`;
  const run = strategy.last_run;
  const runPage = run ? `${page}/jobs/${run.job_id}` : page;
  const attention = (sentence: string, href = page): OverviewStatus => ({
    kind: "attention",
    label: "Needs you",
    sentence,
    href,
  });

  if (strategy.unresolved > 0) {
    return attention(
      strategy.unresolved === 1
        ? "The result of one order is not known. Check it before the next run."
        : `The results of ${strategy.unresolved} orders are not known. Check them before the next run.`,
      `${page}?tab=activity`,
    );
  }
  if (strategy.option_runs_needing_owner > 0) {
    return attention("An options trade is only partly done and needs you.", `${page}?tab=options`);
  }
  if (strategy.awaiting_approval > 0 && runCrashed(run)) {
    return attention(
      "A trade is waiting, but the last run did not finish cleanly, so it cannot be approved now. Check that run first.",
      runPage,
    );
  }
  if (strategy.awaiting_approval > 0) {
    return {
      kind: "waiting",
      label: "Waiting for you",
      sentence:
        strategy.awaiting_approval === 1
          ? "One trade is waiting for your approval."
          : `${strategy.awaiting_approval} trades are waiting for your approval.`,
      href: "/strategies/approvals",
    };
  }
  if (!strategy.enabled) {
    return strategy.holding.length > 0
      ? attention(`Switched off, but it still holds ${holdingText(strategy)}.`)
      : { kind: "off", label: "Off", sentence: "Switched off. Switch it on to run again.", href: page };
  }
  if (run && ACTIVE_RUN.has(run.status)) {
    return {
      kind: "running",
      label: "Running",
      sentence: runMessage(run.last_line) ?? "Running now.",
      href: runPage,
    };
  }
  if (runCrashed(run)) {
    const message = runMessage(run?.last_line);
    const what = run?.status === "hung" ? "The last run stopped responding" : "The last run stopped with an error";
    return attention(message ? `${what}: ${message}` : `${what}.`, runPage);
  }
  const missed = missedRun(strategy);
  if (missed) {
    return attention(
      `Missed its run ${dayAndTime(strategy.schedule?.last_occurrence?.due_at, now)}: ${missed}.`,
      `${page}?tab=schedule`,
    );
  }
  if (scheduleIsOn(strategy)) {
    const refused =
      strategy.last_request?.status === "refused" && strategy.last_request.job_id === run?.job_id;
    if (refused) {
      return attention(
        `The last order was refused: ${refusalSentence(strategy.last_request?.refusal_code)}`,
        `${page}?tab=activity`,
      );
    }
    return {
      kind: "scheduled",
      label: "Scheduled",
      sentence: `Next run ${dayAndTime(strategy.schedule?.next_run_at, now)}.`,
      href: page,
    };
  }
  if (strategy.schedule?.paused || (strategy.schedule && !strategy.schedule.enabled)) {
    return { kind: "idle", label: "Paused", sentence: "Its schedule is paused. Resume it to run again.", href: `${page}?tab=schedule` };
  }
  if (strategy.schedule) {
    return { kind: "idle", label: "Finished", sentence: "Its schedule has no more dates.", href: `${page}?tab=schedule` };
  }
  return {
    kind: "idle",
    label: "Not scheduled",
    sentence: run ? "Runs only when you start it." : "It has not run yet.",
    href: page,
  };
}

/** Realised result plus the open part, when every price is known. Before charges. */
export function strategyResult(
  strategy: StrategyOverview,
  prices: ReadonlyMap<string, number>,
): { value: number; complete: boolean } | null {
  if (!strategy.fills || strategy.realized_pnl == null) return null;
  let value = strategy.realized_pnl;
  let complete = true;
  for (const item of strategy.holding) {
    const last = prices.get(`${item.exchange}:${item.symbol}`) ?? prices.get(item.symbol);
    if (last && item.average_price != null) value += (last - item.average_price) * item.quantity;
    else complete = false;
  }
  return { value, complete };
}

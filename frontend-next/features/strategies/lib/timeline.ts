/**
 * One feed of what happened to a strategy, in plain words, newest first. It is put together from the
 * records the app already keeps (trade requests, fills, runs). Order ids are kept for the folded "ids" line.
 *
 * Temporary: when the backend serves one strategy timeline, read that instead and delete this file.
 */

import { jobStatusLabel } from "@/features/strategies/lib/format";
import { refusalSentence, requestTitle } from "@/features/strategies/lib/request-text";
import { price, units } from "@/lib/format";
import type { ExecutionRequestRow, HostedJobSummary } from "@/lib/hosted-strategies/types";
import type { StrategyTrade } from "@/lib/owner/types";

export type TimelineTone = "ok" | "warn" | "blue" | "dim";

export type TimelineEvent = {
  key: string;
  at: string;
  text: string;
  tone: TimelineTone;
  /** Technical ids, folded away in the UI. */
  ids?: string;
};

/** NIFTY26D2226000CE becomes "26000 CE"; a share keeps its symbol. */
export function shortSymbol(symbol: string | null | undefined): string {
  if (!symbol) return "an instrument";
  const option = symbol.match(/(\d{5})(CE|PE)$/);
  return option ? `${option[1]} ${option[2]}` : symbol;
}

function fillEvent(trade: StrategyTrade): TimelineEvent | null {
  if (!trade.at) return null;
  return {
    key: `fill:${trade.order_id}:${trade.at}:${trade.symbol}`,
    at: trade.at,
    text: `${trade.side === "SELL" ? "Sold" : "Bought"} ${shortSymbol(trade.symbol)}, ${units(trade.quantity)} at ${price(trade.price)}`,
    tone: "blue",
    ids: `order ${trade.order_id}`,
  };
}

function requestEvents(request: ExecutionRequestRow): TimelineEvent[] {
  const events: TimelineEvent[] = [];
  const ids = `request ${request.request_id}`;
  if (request.created_at) {
    events.push({ key: `ask:${request.request_id}`, at: request.created_at, text: `Asked to trade: ${requestTitle(request)}.`, tone: "dim", ids });
  }
  const decided = request.decision_at;
  if (decided && request.decision_kind) {
    // Automatic decisions can name the owner who issued the grant.
    const owner = request.decision_kind === "manual" ||
      (request.decision_kind !== "automatic" && (request.decision_actor === "owner" || request.decision_actor == null));
    const approve = request.status !== "rejected" && !/reject|deny/i.test(request.decision_kind);
    events.push({
      key: `decision:${request.request_id}`,
      at: decided,
      text: approve ? (owner ? "Approved by you." : "Approved automatically.") : "You said no. Nothing was sent.",
      tone: approve ? "ok" : "dim",
      ids,
    });
  }
  if (request.status === "refused" && request.updated_at) {
    events.push({
      key: `refused:${request.request_id}`,
      at: request.updated_at,
      text: `Not placed. ${refusalSentence(request.refusal_code)}`,
      tone: "warn",
      ids: `${ids}\n${request.refusal_code ?? ""}`.trim(),
    });
  }
  return events;
}

function jobEvent(job: HostedJobSummary): TimelineEvent | null {
  if (!job.created_at) return null;
  return {
    key: `run:${job.job_id}`,
    at: job.created_at,
    text: `Ran. ${jobStatusLabel(job.status)}.`,
    tone: job.status === "failed" || job.status === "hung" ? "warn" : "ok",
    ids: `run ${job.job_id}`,
  };
}

export function buildTimeline(input: {
  trades?: readonly StrategyTrade[];
  requests?: readonly ExecutionRequestRow[];
  jobs?: readonly HostedJobSummary[];
}): TimelineEvent[] {
  const events = [
    ...(input.trades ?? []).map(fillEvent),
    ...(input.requests ?? []).flatMap(requestEvents),
    ...(input.jobs ?? []).map(jobEvent),
  ].filter((event): event is TimelineEvent => event != null);
  return events.sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
}

/** "11:02:31" for today, "Wed 9 Dec 09:30" for another day (IST). */
export function eventTimeLabel(at: string, now: Date): string {
  const date = new Date(at);
  if (Number.isNaN(date.getTime())) return "";
  const day = (value: Date) => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(value);
  if (day(date) === day(now)) {
    return new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }).format(date);
  }
  const text = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
  return text.replace(",", "");
}

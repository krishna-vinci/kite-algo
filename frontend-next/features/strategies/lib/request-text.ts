/** What a strategy asked for and what came of it, in one sentence each. */

import { refusalSentence } from "@/features/strategies/lib/format";
import { price, units } from "@/lib/format";
import type { ExecutionRequestRow } from "@/lib/hosted-strategies/types";
import type { StrategyTrade } from "@/lib/owner/types";

type Json = Record<string, unknown>;

function object(value: unknown): Json {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Json) : {};
}

function list(value: unknown): Json[] {
  return Array.isArray(value) ? value.map(object) : [];
}

type Leg = { side: string; quantity: number; symbol: string };

function legText(leg: Leg): string {
  return `${leg.side === "SELL" ? "Sell" : "Buy"} ${units(leg.quantity)} ${leg.symbol}`;
}

export function requestLegs(request: ExecutionRequestRow): Leg[] {
  const steps = list(object(request.execution_detail?.result).steps);
  const sent = steps.flatMap((step) => {
    const detail = object(step.detail);
    const spec = object(detail.step_spec);
    const symbol = spec.tradingsymbol ?? detail.tradingsymbol;
    const side = spec.side ?? detail.side;
    const quantity = Number(spec.quantity ?? detail.quantity);
    return typeof symbol === "string" && typeof side === "string" && quantity > 0
      ? [{ side: side.toUpperCase(), quantity, symbol }]
      : [];
  });
  if (sent.length > 0) return sent;
  const admission = object(object(request.refusal_detail?.admission).detail);
  return list(admission.per_instrument).flatMap((row) => {
    const delta = Number(row.delta);
    return typeof row.tradingsymbol === "string" && delta
      ? [{ side: delta < 0 ? "SELL" : "BUY", quantity: Math.abs(delta), symbol: row.tradingsymbol }]
      : [];
  });
}

export function requestTitle(request: ExecutionRequestRow): string {
  const legs = requestLegs(request);
  if (legs.length === 0) return "Trade request";
  if (legs.length <= 3) return legs.map(legText).join(", ");
  return `${legs.slice(0, 2).map(legText).join(", ")} and ${legs.length - 2} more`;
}

export function requestOrderIds(request: ExecutionRequestRow): string[] {
  const result = object(request.execution_detail?.result);
  const ids = [result.broker_order_ids, result.paper_order_ids].flatMap((value) =>
    Array.isArray(value) ? value.map(String) : [],
  );
  return [...new Set(ids)];
}

export type RequestOutcome = { label: string; detail: string | null; tone: "good" | "bad" | "wait" | "quiet" };

/**
 * The request only says the order was sent. The strategy's own trades say
 * whether it filled, so they are read together; without a trade it is never
 * called done.
 */
export function requestOutcome(
  request: ExecutionRequestRow,
  trades: readonly StrategyTrade[],
): RequestOutcome {
  switch (request.status) {
    case "awaiting_approval":
      return { label: "Waiting for you", detail: null, tone: "wait" };
    case "requested":
    case "queued":
      return { label: "In the queue", detail: "Nothing has been sent yet.", tone: "wait" };
    case "dispatching":
      return { label: "Sending", detail: "Waiting for the answer.", tone: "wait" };
    case "rejected":
      return { label: "You said no", detail: "Nothing was sent.", tone: "quiet" };
    case "dispatch_unresolved":
      return {
        label: "Result not known",
        detail: "The app cannot tell whether Kite got this order. It will not be sent again by itself.",
        tone: "bad",
      };
    case "refused": {
      const inner = object(request.refusal_detail?.admission).rejection_reason;
      const code = typeof inner === "string" ? inner : request.refusal_code;
      return { label: "Not placed", detail: refusalSentence(code), tone: "bad" };
    }
  }
  if (request.status !== "executed") return { label: request.status, detail: null, tone: "quiet" };

  const ids = new Set(requestOrderIds(request));
  const fills = trades.filter((trade) => ids.has(trade.order_id));
  if (fills.length > 0) {
    const quantity = fills.reduce((sum, fill) => sum + fill.quantity, 0);
    const value = fills.reduce((sum, fill) => sum + fill.quantity * fill.price, 0);
    const wanted = requestLegs(request).reduce((sum, leg) => sum + leg.quantity, 0);
    const several = new Set(fills.map((fill) => fill.symbol)).size > 1;
    return {
      label: wanted > quantity ? `${units(quantity)} of ${units(wanted)} done` : "Done",
      detail: several ? null : `At ${price(value / quantity)}`,
      tone: "good",
    };
  }
  switch (request.outcome_state) {
    case "filled":
      return { label: "Done", detail: null, tone: "good" };
    case "partial":
      return { label: "Partly done", detail: null, tone: "wait" };
    case "rejected":
      return { label: "Rejected by Kite", detail: null, tone: "bad" };
    case "failed":
      return { label: "Failed", detail: null, tone: "bad" };
    case "no_op":
      return { label: "Nothing to do", detail: "It already held what it wanted.", tone: "quiet" };
    case "accepted":
      return { label: "At Kite", detail: "Accepted. No trade seen yet.", tone: "wait" };
    case "uncertain":
      return { label: "Result not known", detail: "The connection to Kite failed while sending.", tone: "bad" };
    default:
      return { label: "Sent", detail: "No trade seen for it.", tone: "quiet" };
  }
}

import { price, units } from "@/lib/format";
import type { PortfolioOrder } from "@/lib/owner/types";

export const PRODUCT: Record<string, string> = {
  CNC: "Delivery",
  MIS: "Intraday",
  NRML: "Overnight F&O",
  MTF: "Margin delivery",
};

export function productName(product: string): string {
  return PRODUCT[product] ?? product;
}

export type OrderState = { label: string; tone: "done" | "open" | "failed" | "cancelled" };

/** Kite's status, in words. A part-filled cancel says how much was traded. */
export function orderState(order: PortfolioOrder): OrderState {
  const status = order.status?.toUpperCase() ?? "";
  if (status === "COMPLETE") return { label: "Done", tone: "done" };
  if (status === "REJECTED") return { label: "Rejected", tone: "failed" };
  if (status.startsWith("CANCELLED")) {
    return order.filled_quantity > 0
      ? { label: `${units(order.filled_quantity)} of ${units(order.quantity)} done, rest cancelled`, tone: "cancelled" }
      : { label: "Cancelled", tone: "cancelled" };
  }
  if (status === "TRIGGER PENDING") return { label: "Waiting for trigger", tone: "open" };
  if (order.filled_quantity > 0) {
    return { label: `${units(order.filled_quantity)} of ${units(order.quantity)} done`, tone: "open" };
  }
  return { label: "Open", tone: "open" };
}

/** "Bought 1 NIFTYBEES at ₹297.33", never "Bought" before Kite says it filled. */
export function orderSentence(order: PortfolioOrder): string {
  const sell = order.side === "SELL";
  const state = orderState(order);
  if (order.filled_quantity > 0) {
    const verb = sell ? "Sold" : "Bought";
    const text = `${verb} ${units(order.filled_quantity)} ${order.symbol} at ${price(order.average_price)}`;
    return state.tone === "done" ? text : `${text} (${state.label.toLowerCase()})`;
  }
  const what = `${sell ? "Sell" : "Buy"} order for ${units(order.quantity)} ${order.symbol}`;
  if (state.tone === "failed") return `${what} was rejected${order.message ? `: ${order.message}` : ""}`;
  if (state.tone === "cancelled") return `${what} was cancelled`;
  return `${what} is ${state.label.toLowerCase()}`;
}

"use client";

import Link from "next/link";
import { useMemo } from "react";

import { DeckState, TD, TH } from "@/features/deck/components/deck-parts";
import { isWorkingOrder, sortOrders } from "@/features/deck/lib/deck-model";
import { orderState, productName } from "@/features/portfolio/order-text";
import { clockTime, price, units } from "@/lib/format";
import type { Portfolio, PortfolioOrder } from "@/lib/owner/types";
import { cn } from "@/lib/utils";

type Query = { data: Portfolio | undefined; isLoading: boolean; error: unknown; refetch: () => unknown };

const TONE: Record<string, string> = {
  done: "border-gain/40 text-gain",
  open: "border-border text-foreground",
  failed: "border-loss/50 text-loss",
  cancelled: "border-border text-muted-foreground",
};

function OrderCard({ order }: Readonly<{ order: PortfolioOrder }>) {
  const state = orderState(order);
  const working = isWorkingOrder(order);
  const limit = order.trigger_price > 0 ? `trig ${price(order.trigger_price)}` : order.price > 0 ? price(order.price) : "Market";
  return (
    <li className={cn("border-b px-3 py-2", !working && "text-muted-foreground")}>
      <div className="flex items-baseline justify-between gap-3">
        <span className={cn("min-w-0 truncate text-[13px] font-medium", working && "text-foreground")}>
          <span className={cn("mr-1.5 text-xs", order.side === "SELL" ? "text-loss" : "text-gain")}>{order.side === "SELL" ? "SELL" : "BUY"}</span>
          {order.symbol}
        </span>
        <span className={cn("inline-flex shrink-0 rounded-sm border px-1.5 py-px text-xs", TONE[state.tone])}>{state.label}</span>
      </div>
      <div className="mt-0.5 flex flex-wrap items-baseline gap-x-3 text-xs tabular-nums">
        <span>{clockTime(order.placed_at)}</span>
        <span>{units(order.filled_quantity)}/{units(order.quantity)}</span>
        <span>{order.filled_quantity > 0 ? price(order.average_price) : limit}</span>
        {order.strategy ? (
          <Link href={`/strategies/${encodeURIComponent(order.strategy.strategy_id)}`} className="text-foreground underline underline-offset-4">
            {order.strategy.name}
          </Link>
        ) : null}
      </div>
      {state.tone === "failed" && order.message ? <p className="mt-0.5 text-xs text-loss">Rejected: {order.message}</p> : null}
    </li>
  );
}

function OrderRow({ order }: Readonly<{ order: PortfolioOrder }>) {
  const state = orderState(order);
  const working = isWorkingOrder(order);
  const limit = order.trigger_price > 0 ? `trig ${price(order.trigger_price)}` : order.price > 0 ? price(order.price) : "Market";
  return (
    <>
      <tr className={cn("border-t", !working && "text-muted-foreground")}>
        <td className={TD}>{clockTime(order.placed_at)}</td>
        <td className={cn(TD, "font-medium", working && "text-foreground")}>
          <span className={cn("mr-1.5 text-xs", order.side === "SELL" ? "text-loss" : "text-gain")}>{order.side === "SELL" ? "SELL" : "BUY"}</span>
          {order.symbol}
        </td>
        <td className={TD}>{productName(order.product)}</td>
        <td className={cn(TD, "text-right")}>
          {units(order.filled_quantity)}/{units(order.quantity)}
        </td>
        <td className={cn(TD, "text-right")}>{order.filled_quantity > 0 ? price(order.average_price) : limit}</td>
        <td className={TD}>
          <span
            className={cn("inline-flex rounded-sm border px-1.5 py-px text-xs", TONE[state.tone])}
            title={order.message ?? undefined}
          >
            {state.label}
          </span>
        </td>
        <td className={cn(TD, "text-[13px]")}>
          {order.strategy ? (
            <Link href={`/strategies/${encodeURIComponent(order.strategy.strategy_id)}`} className="underline underline-offset-4 hover:text-foreground">
              {order.strategy.name}
            </Link>
          ) : null}
        </td>
      </tr>
      {state.tone === "failed" && order.message ? (
        <tr>
          <td />
          <td colSpan={6} className="px-3 pb-1 text-xs whitespace-normal text-loss">
            Rejected: {order.message}
          </td>
        </tr>
      ) : null}
    </>
  );
}

/** Today's orders: waiting ones first, the rest by time. Orders have no action here. */
export function OrdersTab({ query, compact = false }: Readonly<{ query: Query; compact?: boolean }>) {
  const rows = useMemo(() => sortOrders(query.data?.orders ?? []), [query.data]);
  return (
    <DeckState query={query} empty={(data) => data.orders.length === 0} emptyText="No orders today">
      {() =>
        compact ? (
          <ul>
            {rows.map((order) => (
              <OrderCard key={order.order_id} order={order} />
            ))}
          </ul>
        ) : (
        <table className="w-full border-separate border-spacing-0">
          <thead>
            <tr>
              <th className={TH}>Time</th>
              <th className={TH}>Order</th>
              <th className={TH}>Product</th>
              <th className={cn(TH, "text-right")}>Filled</th>
              <th className={cn(TH, "text-right")}>Price</th>
              <th className={TH}>Status</th>
              <th className={TH}>Strategy</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((order) => (
              <OrderRow key={order.order_id} order={order} />
            ))}
          </tbody>
        </table>
        )
      }
    </DeckState>
  );
}

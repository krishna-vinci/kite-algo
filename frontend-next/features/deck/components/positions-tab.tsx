"use client";

import Link from "next/link";
import { useMemo } from "react";

import { DeckState, TD, TH } from "@/features/deck/components/deck-parts";
import { sortPositions, totalDayPnl, totalPnl } from "@/features/deck/lib/deck-model";
import { productName } from "@/features/portfolio/order-text";
import { gainClass, price, signedRupees, units } from "@/lib/format";
import type { Portfolio } from "@/lib/owner/types";
import { cn } from "@/lib/utils";

type Query = { data: Portfolio | undefined; isLoading: boolean; error: unknown; refetch: () => unknown };

/**
 * Kite net positions, biggest result first. A position has no exit of its own here: a raw Kite
 * exit is not allowed, so a row that belongs to a strategy links to it, and its Exit lives there.
 */
export function PositionsTab({ query, compact = false }: Readonly<{ query: Query; compact?: boolean }>) {
  const rows = useMemo(() => sortPositions(query.data?.positions ?? []), [query.data]);
  return (
    <DeckState query={query} empty={(data) => data.positions.length === 0} emptyText="No open positions">
      {() =>
        compact ? (
          <ul>
            {rows.map((row) => (
              <li key={`${row.exchange}:${row.symbol}:${row.product}`} className={cn("border-b px-3 py-2", row.quantity === 0 && "text-muted-foreground")}>
                <div className="flex items-baseline justify-between gap-3">
                  <span className="min-w-0 truncate text-[13px] font-medium">
                    {row.symbol} <span className="text-xs font-normal text-muted-foreground">{productName(row.product)}</span>
                  </span>
                  <span className={cn("shrink-0 text-[13px] font-medium tabular-nums", gainClass(row.pnl))}>{signedRupees(row.pnl)}</span>
                </div>
                <div className="mt-0.5 flex flex-wrap items-baseline gap-x-3 text-xs text-muted-foreground tabular-nums">
                  <span>{row.quantity === 0 ? "Closed" : `Qty ${row.quantity < 0 ? "−" : ""}${units(row.quantity)}`}</span>
                  <span>Avg {price(row.average_price)}</span>
                  <span>LTP {price(row.last_price)}</span>
                  {row.day_pnl != null ? (
                    <span>
                      Day <span className={gainClass(row.day_pnl)}>{signedRupees(row.day_pnl)}</span>
                    </span>
                  ) : null}
                  {row.strategies.map((strategy) => (
                    <Link key={strategy.strategy_id} href={`/strategies/${encodeURIComponent(strategy.strategy_id)}`} className="text-foreground underline underline-offset-4">
                      {strategy.name}
                    </Link>
                  ))}
                </div>
              </li>
            ))}
            <li className="flex justify-between px-3 py-2 text-[13px] font-semibold">
              <span>Total</span>
              <span className={cn("tabular-nums", gainClass(totalPnl(rows)))}>{signedRupees(totalPnl(rows))}</span>
            </li>
          </ul>
        ) : (
        <table className="w-full border-separate border-spacing-0">
          <thead>
            <tr>
              <th className={TH}>Symbol</th>
              <th className={TH}>Product</th>
              <th className={cn(TH, "text-right")}>Qty</th>
              <th className={cn(TH, "text-right")}>Avg</th>
              <th className={cn(TH, "text-right")}>LTP</th>
              <th className={cn(TH, "text-right")}>P&amp;L</th>
              <th className={cn(TH, "text-right")}>Day P&amp;L</th>
              <th className={TH}>Strategy</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={`${row.exchange}:${row.symbol}:${row.product}`} className={cn("border-t", row.quantity === 0 && "text-muted-foreground")}>
                <td className={cn(TD, "font-medium")}>{row.symbol}</td>
                <td className={cn(TD, "text-muted-foreground")}>{productName(row.product)}</td>
                <td className={cn(TD, "text-right")}>{row.quantity === 0 ? "Closed" : `${row.quantity < 0 ? "−" : ""}${units(row.quantity)}`}</td>
                <td className={cn(TD, "text-right")}>{price(row.average_price)}</td>
                <td className={cn(TD, "text-right")}>{price(row.last_price)}</td>
                <td className={cn(TD, "text-right font-medium", gainClass(row.pnl))}>{signedRupees(row.pnl)}</td>
                <td className={cn(TD, "text-right", row.day_pnl == null ? "text-muted-foreground" : gainClass(row.day_pnl))}>
                  {row.day_pnl == null ? "–" : signedRupees(row.day_pnl)}
                </td>
                <td className={cn(TD, "text-[13px]")}>
                  {row.strategies.length === 0 ? (
                    <span className="text-muted-foreground">Not from a strategy</span>
                  ) : (
                    row.strategies.map((strategy) => (
                      <Link
                        key={strategy.strategy_id}
                        href={`/strategies/${encodeURIComponent(strategy.strategy_id)}`}
                        className="mr-2 underline underline-offset-4 hover:text-foreground"
                      >
                        {strategy.name}
                      </Link>
                    ))
                  )}
                </td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr className="border-t">
              <td className={cn(TD, "font-medium")} colSpan={5}>
                Total
              </td>
              <td className={cn(TD, "text-right font-semibold", gainClass(totalPnl(rows)))}>{signedRupees(totalPnl(rows))}</td>
              <td className={cn(TD, "text-right font-semibold", gainClass(totalDayPnl(rows)))}>
                {totalDayPnl(rows) == null ? "–" : signedRupees(totalDayPnl(rows))}
              </td>
              <td className={TD} />
            </tr>
          </tfoot>
        </table>
        )
      }
    </DeckState>
  );
}

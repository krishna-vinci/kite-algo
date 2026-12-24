import type { Portfolio } from "@/lib/owner/types";

/** Last known price per symbol, from what the account holds or traded today. */
export function portfolioPrices(portfolio: Portfolio | undefined): ReadonlyMap<string, number> {
  const prices = new Map<string, number>();
  for (const row of portfolio?.holdings ?? []) if (row.last_price > 0) prices.set(row.symbol, row.last_price);
  for (const row of portfolio?.positions ?? []) if (row.last_price > 0) prices.set(row.symbol, row.last_price);
  return prices;
}

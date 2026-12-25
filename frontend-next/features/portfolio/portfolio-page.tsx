"use client";

import Link from "next/link";
import { ArrowDownIcon, ArrowUpIcon } from "lucide-react";
import { useState } from "react";

import { Empty, Figure, Figures, LoadError, LoadingRows, PageHeader, Surface } from "@/components/shared/page";
import { UrlTabs } from "@/components/shared/url-tabs";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { alertSeedHref } from "@/features/alerts/lib/authoring";
import { MutualFundsTab } from "@/features/portfolio/mutual-funds";
import { orderState, productName, type OrderState } from "@/features/portfolio/order-text";
import { StackedRow } from "@/features/portfolio/stacked-row";
import { clockTime, dayAndTime, gainClass, price, rupees, sentenceCase, signedPercent, signedRupees, units } from "@/lib/format";
import { usePortfolio } from "@/lib/owner/queries";
import type { Portfolio, PortfolioHolding, PortfolioOrder, PortfolioPosition, StrategyShare } from "@/lib/owner/types";
import { cn } from "@/lib/utils";

/** Opens the alert form with this share chosen. Alerts cannot watch BSE prices yet. */
function AlertLink({ row }: Readonly<{ row: PortfolioHolding }>) {
  if (row.exchange !== "NSE" && row.exchange !== "BSE") return null;
  return (
    <Link
      href={alertSeedHref({ instrument: `${row.exchange}:${row.symbol}` })}
      aria-label={`New alert for ${row.symbol}`}
      className="text-sm font-normal text-muted-foreground underline underline-offset-2 hover:text-foreground"
    >
      Alert
    </Link>
  );
}

/** Who the units belong to. "Yours" is everything no strategy claims. */
function Owner({ total, strategies }: Readonly<{ total: number; strategies: StrategyShare[] }>) {
  const owned = strategies.reduce((sum, item) => sum + item.quantity, 0);
  const yours = total - owned;
  return (
    <span className="flex flex-col">
      {strategies.map((item) => (
        <span key={item.strategy_id}>
          {total !== item.quantity ? `${units(item.quantity)} ` : ""}
          <Link href={`/strategies/${item.strategy_id}`} className="underline-offset-4 hover:underline">
            {item.name}
          </Link>
        </span>
      ))}
      {yours !== 0 ? (
        <span className="text-muted-foreground">{strategies.length > 0 ? `${units(yours)} yours` : "Yours"}</span>
      ) : null}
    </span>
  );
}

type SortKey = "symbol" | "value" | "pnl" | "day_change_percent";

function SortHead({
  label,
  column,
  sort,
  onSort,
  className,
}: Readonly<{
  label: string;
  column: SortKey;
  sort: { key: SortKey; down: boolean };
  onSort: (key: SortKey) => void;
  className?: string;
}>) {
  const active = sort.key === column;
  const Icon = sort.down ? ArrowDownIcon : ArrowUpIcon;
  return (
    <TableHead className={className} aria-sort={active ? (sort.down ? "descending" : "ascending") : "none"}>
      <button type="button" onClick={() => onSort(column)} className="inline-flex items-center gap-1 hover:text-foreground">
        {label}
        {active ? <Icon className="size-3.5" aria-hidden /> : null}
      </button>
    </TableHead>
  );
}

function Holdings({ rows }: Readonly<{ rows: PortfolioHolding[] }>) {
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<{ key: SortKey; down: boolean }>({ key: "value", down: true });
  const onSort = (key: SortKey) =>
    setSort((current) => ({ key, down: current.key === key ? !current.down : key !== "symbol" }));
  const shown = rows
    .filter((row) => row.symbol.toLowerCase().includes(search.trim().toLowerCase()))
    .sort((a, b) => {
      const order =
        sort.key === "symbol" ? a.symbol.localeCompare(b.symbol) : (a[sort.key] as number) - (b[sort.key] as number);
      return sort.down ? -order : order;
    });
  if (rows.length === 0) return <Surface><Empty title="No shares held" /></Surface>;
  return (
    <div className="flex flex-col gap-3">
      <Input
        type="search"
        aria-label="Find a share"
        placeholder="Find a share"
        value={search}
        onChange={(event) => setSearch(event.target.value)}
        className="max-w-60"
      />
      {shown.length === 0 ? <p className="text-muted-foreground">No holding matches “{search.trim()}”.</p> : null}
      {shown.length > 0 ? (
        <Surface>
          <Table className="hidden md:table">
            <TableHeader>
              <TableRow>
                <SortHead label="Share" column="symbol" sort={sort} onSort={onSort} />
                <TableHead>Belongs to</TableHead>
                <TableHead className="text-right">Quantity</TableHead>
                <TableHead className="text-right">Average</TableHead>
                <TableHead className="text-right">Price</TableHead>
                <SortHead label="Today" column="day_change_percent" sort={sort} onSort={onSort} className="text-right" />
                <SortHead label="Value" column="value" sort={sort} onSort={onSort} className="text-right" />
                <SortHead label="Gain or loss" column="pnl" sort={sort} onSort={onSort} className="text-right" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {shown.map((row) => (
                <TableRow key={`${row.exchange}:${row.symbol}`}>
                  <TableCell className="font-medium">
                    <span className="mr-2">{row.symbol}</span>
                    <AlertLink row={row} />
                  </TableCell>
                  <TableCell>
                    <Owner total={row.quantity} strategies={row.strategies} />
                  </TableCell>
                  <TableCell className="text-right">
                    {units(row.quantity)}
                    {row.unsettled_quantity > 0 ? (
                      <span className="block text-sm text-muted-foreground">{units(row.unsettled_quantity)} arriving</span>
                    ) : null}
                  </TableCell>
                  <TableCell className="text-right">{price(row.average_price)}</TableCell>
                  <TableCell className="text-right">{price(row.last_price)}</TableCell>
                  <TableCell className={cn("text-right", gainClass(row.day_change_percent))}>
                    {signedPercent(row.day_change_percent)}
                  </TableCell>
                  <TableCell className="text-right">{rupees(row.value, 0)}</TableCell>
                  <TableCell className={cn("text-right font-medium", gainClass(row.pnl))}>
                    {signedRupees(Math.round(row.pnl))}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <ul className="divide-y md:hidden">
            {shown.map((row) => (
              <li key={`${row.exchange}:${row.symbol}`} className="flex justify-between gap-4 px-4 py-3">
                <div className="min-w-0">
                  <p className="truncate font-medium">{row.symbol}</p>
                  <p className="text-sm text-muted-foreground">
                    {units(row.quantity)} at {price(row.average_price)}
                  </p>
                  {row.strategies.length > 0 ? (
                    <div className="text-sm">
                      <Owner total={row.quantity} strategies={row.strategies} />
                    </div>
                  ) : null}
                  <AlertLink row={row} />
                </div>
                <div className="shrink-0 text-right">
                  <p>{rupees(row.value, 0)}</p>
                  <p className={cn("text-sm font-medium", gainClass(row.pnl))}>{signedRupees(Math.round(row.pnl))}</p>
                  <p className={cn("text-sm", gainClass(row.day_change_percent))}>
                    {signedPercent(row.day_change_percent)} today
                  </p>
                </div>
              </li>
            ))}
          </ul>
        </Surface>
      ) : null}
    </div>
  );
}

function Positions({ rows }: Readonly<{ rows: PortfolioPosition[] }>) {
  if (rows.length === 0) {
    return (
      <Surface>
        <Empty title="No positions today">Shares bought or sold today, and open F&O trades, show here.</Empty>
      </Surface>
    );
  }
  const sorted = [...rows].sort((a, b) => Number(b.quantity !== 0) - Number(a.quantity !== 0));
  return (
    <Surface>
      <ul className="divide-y">
        {sorted.map((row) => (
          <StackedRow
            key={`${row.exchange}:${row.symbol}:${row.product}`}
            title={
              row.quantity === 0
                ? `${row.symbol}, closed`
                : `${units(row.quantity)} ${row.symbol}${row.quantity < 0 ? ", sold short" : ""}`
            }
            note={
              <>
                <p>
                  {productName(row.product)}
                  {row.quantity === 0
                    ? `. Bought ${units(row.bought_today)} and sold ${units(row.sold_today)} today`
                    : ` at ${price(row.average_price)}, now ${price(row.last_price)}`}
                </p>
                {row.quantity !== 0 ? <Owner total={row.quantity} strategies={row.strategies} /> : null}
              </>
            }
            right={<span className={gainClass(row.pnl)}>{signedRupees(row.pnl)}</span>}
            rightNote="Position P&L"
          />
        ))}
      </ul>
    </Surface>
  );
}

const ORDER_TONE: Record<OrderState["tone"], string> = {
  done: "text-foreground",
  open: "text-warn",
  failed: "text-loss",
  cancelled: "text-muted-foreground",
};

function Orders({ rows }: Readonly<{ rows: PortfolioOrder[] }>) {
  if (rows.length === 0) {
    return (
      <Surface>
        <Empty title="No orders today">Every order in your Kite account shows here, yours and your strategies&apos;.</Empty>
      </Surface>
    );
  }
  return (
    <Surface>
      <ul className="divide-y">
        {rows.map((row) => {
          const state = orderState(row);
          const filled = row.filled_quantity > 0;
          return (
            <StackedRow
              key={row.order_id}
              title={`${row.side === "SELL" ? "Sell" : "Buy"} ${units(row.quantity)} ${row.symbol}`}
              note={
                <>
                  {clockTime(row.placed_at)}. {productName(row.product)}.{" "}
                  {row.strategy ? (
                    <Link
                      href={`/strategies/${row.strategy.strategy_id}`}
                      className="underline-offset-4 hover:text-foreground hover:underline"
                    >
                      {row.strategy.name}
                    </Link>
                  ) : (
                    "Placed outside your strategies"
                  )}
                </>
              }
              right={<span className={ORDER_TONE[state.tone]}>{state.label}</span>}
              rightNote={
                filled
                  ? `at ${price(row.average_price)}`
                  : row.price > 0
                    ? `limit ${price(row.price)}`
                    : row.trigger_price > 0
                      ? `trigger ${price(row.trigger_price)}`
                      : undefined
              }
              below={state.tone === "failed" ? row.message : undefined}
            />
          );
        })}
      </ul>
    </Surface>
  );
}

function Totals({ portfolio }: Readonly<{ portfolio: Portfolio }>) {
  const { holdings, mutual_funds: funds } = portfolio;
  const shares = holdings.reduce((sum, row) => sum + row.value, 0);
  const inFunds = funds.holdings.reduce((sum, row) => sum + row.value, 0);
  const invested = shares + inFunds;
  const share = (part: number) => (invested > 0 ? `${Math.round((part / invested) * 100)}% of investments` : undefined);
  const pnl = [...holdings, ...funds.holdings].reduce((sum, row) => sum + row.pnl, 0);
  const today = holdings.reduce((sum, row) => sum + row.day_change, 0);
  const cost = invested - pnl;
  return (
    <Figures>
      <Figure
        label="Cash to trade"
        value={rupees(portfolio.funds.available, 0)}
        note={portfolio.funds.collateral > 0 ? `Plus ${rupees(portfolio.funds.collateral, 0)} pledged` : undefined}
      />
      <Figure
        label="Shares and ETFs"
        value={rupees(shares, 0)}
        note={`${signedRupees(Math.round(today))} today`}
      />
      <Figure
        label="Mutual funds"
        value={funds.available ? rupees(inFunds, 0) : "Not known"}
        note={funds.available ? share(inFunds) : undefined}
      />
      <Figure
        label={funds.available ? "Total gain or loss" : "Gain or loss on shares"}
        value={signedRupees(Math.round(pnl))}
        tone={gainClass(pnl)}
        note={cost > 0 ? signedPercent((pnl / cost) * 100) : undefined}
      />
    </Figures>
  );
}

/** "today, 10:45 am IST", or "time unknown" when the stamp cannot be read. */
function savedAt(value: string): string {
  const when = dayAndTime(value, new Date());
  return when ? `${when} IST` : "time unknown";
}

export function PortfolioPage() {
  const query = usePortfolio();
  const portfolio = query.data;
  const openPositions = portfolio?.positions.filter((row) => row.quantity !== 0).length ?? 0;

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Portfolio"
        description={
          portfolio ? (
            portfolio.stale || query.isError ? (
              <span className="text-warn">Showing saved portfolio · {sentenceCase(savedAt(portfolio.as_of))}</span>
            ) : (
              `From Kite · ${savedAt(portfolio.as_of)}`
            )
          ) : (
            "Everything in your Kite account, and which part belongs to a strategy."
          )
        }
        actions={
          <Button variant="outline" onClick={() => void query.refetch()} disabled={query.isFetching}>
            {query.isFetching ? "Updating" : "Update"}
          </Button>
        }
      />
      {query.isLoading ? (
        <Surface>
          <LoadingRows rows={5} />
        </Surface>
      ) : !portfolio ? (
        <Surface>
          <LoadError what="your portfolio from Kite" onRetry={() => void query.refetch()} />
        </Surface>
      ) : (
        <>
          <Totals portfolio={portfolio} />
          <UrlTabs
            label="Portfolio"
            tabs={[
              {
                value: "holdings",
                label: `Holdings (${portfolio.holdings.length})`,
                content: <Holdings rows={portfolio.holdings} />,
              },
              {
                value: "funds",
                label: portfolio.mutual_funds.available
                  ? `Mutual funds (${portfolio.mutual_funds.holdings.length})`
                  : "Mutual funds",
                content: <MutualFundsTab funds={portfolio.mutual_funds} />,
              },
              {
                value: "positions",
                label: `Positions (${openPositions})`,
                content: <Positions rows={portfolio.positions} />,
              },
              {
                value: "orders",
                label: `Today's orders (${portfolio.orders.length})`,
                content: <Orders rows={portfolio.orders} />,
              },
            ]}
          />
        </>
      )}
    </div>
  );
}

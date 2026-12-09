"use client";

import Link from "next/link";

import { Figure, Figures, LoadError, LoadingRows, Section, Surface } from "@/components/shared/page";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { productName } from "@/features/portfolio/order-text";
import { KeepOvernight, UnknownKeeps } from "@/features/strategies/components/keep-overnight";
import { useAdmissionPolicy } from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { runMessage, strategyResult } from "@/features/strategies/lib/overview";
import {
  dayAndTime,
  gainClass,
  price,
  rupees,
  sentenceCase,
  signedRupees,
  units,
} from "@/lib/format";
import { portfolioPrices } from "@/lib/owner/prices";
import { useNow, usePortfolio, useStrategyTrades } from "@/lib/owner/queries";
import type { StrategyOverview } from "@/lib/owner/types";
import { cn } from "@/lib/utils";

export function StrategyOverviewTab({ strategy }: Readonly<{ strategy: StrategyOverview }>) {
  const now = useNow();
  const portfolio = usePortfolio();
  const trades = useStrategyTrades(strategy.strategy_id);
  const limits = useAdmissionPolicy(strategy.strategy_id);
  const prices = portfolioPrices(portfolio.data);
  const result = strategyResult(strategy, prices);
  const run = strategy.last_run;
  const value = strategy.holding.reduce<number | null>((sum, row) => {
    const last = prices.get(row.symbol);
    return sum == null || !last ? null : sum + Math.abs(row.quantity) * last;
  }, 0);

  return (
    <div className="flex flex-col gap-8">
      <Figures>
        <Figure
          label="Result so far"
          value={result ? signedRupees(result.value) : strategy.fills === 0 || !run ? "No trades yet" : "Not known"}
          tone={result ? gainClass(result.value) : undefined}
          note={result ? (result.complete ? "Before charges" : "Closed trades only, before charges") : undefined}
        />
        <Figure
          label="Holds now"
          value={strategy.holding.length === 0 ? "Nothing" : value == null ? "Value not known" : rupees(value)}
          note={
            strategy.holding.length > 0
              ? strategy.holding.map((row) => `${units(row.quantity)} ${row.symbol}`).join(", ")
              : undefined
          }
        />
        <Figure
          label="May use up to"
          loading={limits.isLoading}
          value={limits.data?.allocation_inr != null ? rupees(limits.data.allocation_inr) : "No limit set"}
          note={
            limits.data?.daily_loss_budget_inr != null
              ? `Stops buying after a ${rupees(limits.data.daily_loss_budget_inr)} loss in a day`
              : undefined
          }
        />
        <Figure
          label="Last run"
          value={run ? sentenceCase(dayAndTime(run.started_at, now)) : "Never"}
          note={
            run ? (
              <Link
                href={`/strategies/${strategy.strategy_id}/jobs/${run.job_id}`}
                className="underline-offset-4 hover:text-foreground hover:underline"
              >
                {runMessage(run.last_line) ?? "See the log"}
              </Link>
            ) : undefined
          }
        />
      </Figures>

      {strategy.mode === "live" ? <UnknownKeeps strategyId={strategy.strategy_id} /> : null}

      {strategy.holding.length > 0 ? (
        <Section title="What it holds">
          <Surface>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Share</TableHead>
                  <TableHead className="text-right">Quantity</TableHead>
                  <TableHead className="text-right">Bought at</TableHead>
                  <TableHead className="hidden text-right sm:table-cell">Price now</TableHead>
                  <TableHead className="text-right">Gain or loss</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {strategy.holding.map((row) => {
                  const last = prices.get(row.symbol);
                  const gain = last && row.average_price != null ? (last - row.average_price) * row.quantity : null;
                  return (
                    <TableRow key={`${row.exchange}:${row.symbol}:${row.product}`}>
                      <TableCell>
                        <span className="font-medium">{row.symbol}</span>
                        <span className="block text-muted-foreground">{productName(row.product)}</span>
                        {row.problem ? (
                          <span className="block text-warn">Not matched to a known share ({row.problem})</span>
                        ) : row.product === "MIS" && row.quantity > 0 && ["NSE", "BSE"].includes(row.exchange) ? (
                          <span className="mt-1 block">
                            <KeepOvernight
                              key={row.quantity}
                              strategyId={strategy.strategy_id}
                              exchange={row.exchange}
                              symbol={row.symbol}
                              held={row.quantity}
                            />
                          </span>
                        ) : null}
                      </TableCell>
                      <TableCell className="text-right">{row.quantity.toLocaleString("en-IN")}</TableCell>
                      <TableCell className="text-right">{price(row.average_price)}</TableCell>
                      <TableCell className="hidden text-right sm:table-cell">{last ? price(last) : "Not known"}</TableCell>
                      <TableCell className={cn("text-right font-medium", gainClass(gain))}>
                        {gain == null ? "Not known" : signedRupees(gain)}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </Surface>
        </Section>
      ) : null}

      <Section title="Trades" note={strategy.mode === "live" ? undefined : "on practice"}>
        {trades.isLoading ? (
          <Surface>
            <LoadingRows rows={2} />
          </Surface>
        ) : !trades.data ? (
          <Surface>
            <LoadError what="the trades" onRetry={() => void trades.refetch()} />
          </Surface>
        ) : trades.data.trades.length === 0 ? (
          <p className="text-muted-foreground">It has not traded yet.</p>
        ) : (
          <Surface>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>When</TableHead>
                  <TableHead>Trade</TableHead>
                  <TableHead className="text-right">Price</TableHead>
                  <TableHead className="hidden text-right sm:table-cell">Amount</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {trades.data.trades.slice(0, 50).map((trade, index) => (
                  <TableRow key={`${trade.order_id}:${index}`}>
                    <TableCell className="text-muted-foreground">{sentenceCase(dayAndTime(trade.at, now))}</TableCell>
                    <TableCell>
                      {trade.side === "BUY" ? "Bought" : "Sold"} {units(trade.quantity)}{" "}
                      {trade.symbol ?? "unknown instrument"}
                    </TableCell>
                    <TableCell className="text-right">{price(trade.price)}</TableCell>
                    <TableCell className="hidden text-right sm:table-cell">{rupees(trade.price * trade.quantity)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Surface>
        )}
      </Section>
    </div>
  );
}

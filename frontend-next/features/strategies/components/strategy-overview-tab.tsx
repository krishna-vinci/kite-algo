"use client";

import Link from "next/link";

import { Figure, Figures, LoadError, LoadingRows, Section, Surface } from "@/components/shared/page";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useInstrumentLimit, useLiveQuotes } from "@/features/live/hooks";
import { pageBudget } from "@/features/live/keys";
import { productName } from "@/features/portfolio/order-text";
import { KeepOvernight, UnknownKeeps } from "@/features/strategies/components/keep-overnight";
import { useAdmissionPolicy } from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { runMessage, strategyResult } from "@/features/strategies/lib/overview";
import {
  dayAndTime,
  dayName,
  gainClass,
  price,
  rupees,
  sentenceCase,
  signedRupees,
  units,
} from "@/lib/format";
import type { PracticeHoldings } from "@/lib/owner/api";
import { portfolioPrices } from "@/lib/owner/prices";
import { useNow, usePortfolio, usePracticeHoldings, useStrategyTrades } from "@/lib/owner/queries";
import type { StrategyOverview } from "@/lib/owner/types";
import { cn } from "@/lib/utils";

function PortfolioReason({ reason }: { reason: NonNullable<PracticeHoldings["reason"]> }) {
  const { breadth, momentum_fraction: fraction, trend_sessions: sessions, pullbacks } = reason;
  return (
    <Section title="Why this portfolio?" note={reason.day}>
      <Surface className="space-y-2 p-4 text-sm">
        <p>
          <strong>{(breadth * 100).toFixed(2)}%</strong> of eligible NIFTY 500 stocks closed above their
          200-day average. {fraction === 0
            ? "Breadth fell below 40%, so the momentum target was zero."
            : `Breadth met the 40% cutoff. The index closed ${fraction === 1 ? "above" : "at or below"} its ${sessions}-day average, setting a ${fraction * 100}% momentum target.`}
        </p>
        <p className="text-muted-foreground">
          {fraction > 0 ? "Momentum selects up to 15 affordable stocks by 252-session return. " : null}
          {fraction === 1
            ? "Full momentum allocation left no budget for pullbacks."
            : `${pullbacks.length} of 5 pullback slots used from the remaining budget.`}
        </p>
      </Surface>
    </Section>
  );
}

export function StrategyOverviewTab({ strategy }: Readonly<{ strategy: StrategyOverview }>) {
  const now = useNow();
  const paper = strategy.mode === "paper";
  const updating = paper && strategy.holdings_updating;
  const portfolio = usePortfolio(!paper);
  const practice = usePracticeHoldings(strategy.strategy_id, paper && !updating && (!!strategy.last_run || strategy.holding.length > 0));
  const details = paper && !updating ? practice.data : undefined;
  const limit = useInstrumentLimit();
  const keys = Object.keys(details?.marks ?? {}).slice(0, pageBudget(limit));
  const quotes = useLiveQuotes(keys, keys.length > 0);
  const trades = useStrategyTrades(strategy.strategy_id);
  const limits = useAdmissionPolicy(strategy.strategy_id);
  const prices = new Map(paper ? [] : portfolioPrices(portfolio.data));
  const closes = new Map<string, string>();
  for (const [key, mark] of Object.entries(details?.marks ?? {})) {
    const tick = quotes.get(key);
    const close = Number(mark.close);
    if (tick?.freshness === "LIVE" && tick.broker_token === mark.token && tick.last_price != null && tick.last_price > 0) {
      prices.set(key, tick.last_price);
    } else if (mark.day && Number.isFinite(close) && close > 0) {
      prices.set(key, close);
      closes.set(key, mark.day);
    }
  }
  function lastPrice(row: StrategyOverview["holding"][number]) {
    if (paper && row.problem) return undefined;
    return prices.get(paper ? `${row.exchange}:${row.symbol}` : row.symbol);
  }
  const result = updating ? null : strategyResult(strategy, prices);
  const resultNote = result?.complete
    ? (closes.size ? "Includes closing prices, before charges" : "Before charges")
    : (paper ? "Partial result, before charges" : "Closed trades only, before charges");
  const run = strategy.last_run;
  const value = strategy.holding.reduce<number | null>((sum, row) => {
    const last = lastPrice(row);
    return sum == null || !last ? null : sum + Math.abs(row.quantity) * last;
  }, 0);

  return (
    <div className="flex flex-col gap-8">
      {updating ? <p role="status">Updating Practice holdings from fills. This page refreshes automatically.</p> : null}
      <Figures>
        <Figure
          label="Result so far"
          value={updating ? "Updating" : result ? signedRupees(result.value) : strategy.fills === 0 || !run ? "No trades yet" : "Not known"}
          tone={result ? gainClass(result.value) : undefined}
          note={result ? resultNote : undefined}
        />
        <Figure
          label="Holds now"
          value={updating ? "Updating" : strategy.holding.length === 0 ? "Nothing" : value == null ? "Value not known" : rupees(value)}
          note={
            !updating && strategy.holding.length > 0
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
      {details?.reason ? <PortfolioReason reason={details.reason} /> : null}

      {!updating && strategy.holding.length > 0 ? (
        <Section title="What it holds">
          {paper && practice.isError ? <LoadError what="Practice prices" onRetry={() => void practice.refetch()} /> : null}
          <Surface>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Share</TableHead>
                  <TableHead className="text-right">Quantity</TableHead>
                  <TableHead className="text-right">Bought at</TableHead>
                  <TableHead className="hidden text-right sm:table-cell">{paper ? "Latest price" : "Price now"}</TableHead>
                  <TableHead className="text-right">Gain or loss</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {strategy.holding.map((row) => {
                  const key = `${row.exchange}:${row.symbol}`;
                  const last = lastPrice(row);
                  const closeDay = closes.get(key);
                  const rank = details?.reason?.ranks[key];
                  const pullback = details?.reason?.pullbacks.includes(key);
                  const gain = last && row.average_price != null ? (last - row.average_price) * row.quantity : null;
                  return (
                    <TableRow key={`${row.exchange}:${row.symbol}:${row.product}`}>
                      <TableCell>
                        <span className="font-medium">{row.symbol}</span>
                        <span className="block text-muted-foreground">
                          {productName(row.product)}
                          {rank ? ` · Momentum #${rank}` : null}
                          {pullback ? " · Pullback" : null}
                        </span>
                        {paper && last ? (
                          <span className="block text-xs text-muted-foreground">
                            <span className="sm:hidden">{price(last)} · </span>
                            {closeDay ? `Close · ${dayName(closeDay, now)}` : "Live"}
                          </span>
                        ) : null}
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
        {updating || trades.isLoading ? (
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

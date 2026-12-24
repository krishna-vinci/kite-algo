"use client";

import { useState } from "react";

import { LoadError, LoadingRows, Section, Surface } from "@/components/shared/page";
import { Stat, StatGrid } from "@/components/shared/stat-grid";
import { fromTotals } from "@/features/journal/lib/net-result";
import { Pnl } from "@/features/strategies/components/strategy-parts";
import { EquityCurve } from "@/features/strategies/components/equity-curve";
import { exitReasonLabel, duration, moneyOrDash, percentOf, ratio, signedOrDash } from "@/lib/journal/format";
import type { JournalEnvironment, PerformanceMetrics } from "@/lib/journal/v3";
import { cn } from "@/lib/utils";

function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
}: Readonly<{ label: string; value: T; options: { value: T; label: string }[]; onChange: (value: T) => void }>) {
  return (
    <div role="group" aria-label={label} className="inline-flex items-center gap-0.5 rounded-md bg-secondary p-0.5">
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={value === option.value}
          onClick={() => onChange(option.value)}
          className={cn(
            "h-7 rounded-[5px] px-2.5 text-[13px] whitespace-nowrap max-sm:h-8",
            value === option.value ? "bg-card font-medium text-foreground ring-1 ring-border" : "text-muted-foreground hover:text-foreground",
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

export { Segmented };

/** Every number the owner asked for about one strategy's closed trades. Before-charge and after-charge are both shown. */
export function PerformanceMetricsView({ metrics, environment }: Readonly<{ metrics: PerformanceMetrics; environment: JournalEnvironment }>) {
  const [curve, setCurve] = useState<"per_trade" | "per_day">("per_trade");
  const points = metrics.equity_curve[curve];
  const reasons = Object.entries(metrics.by_exit_reason).sort(([, a], [, b]) => b.trades - a.trades);
  const money = environment === "live" ? "real money" : "practice";
  const costs = fromTotals({ environment, gross: metrics.gross, charges: metrics.charges, net: metrics.net, trades: metrics.trades });

  if (metrics.trades === 0) {
    return (
      <Surface>
        <div className="px-4 py-8 text-center">
          <p className="font-medium">{metrics.excluded_trades ? "Waiting for final results" : "No closed trades yet"}</p>
          <p className="mx-auto mt-1 max-w-md text-muted-foreground">
            {metrics.excluded_trades
              ? `Closed trades awaiting confirmation in ${money} — ${metrics.excluded_trades}`
              : `Results appear here after this strategy closes a trade with ${money}. Open trades are not counted.`}
          </p>
        </div>
      </Surface>
    );
  }

  return (
    <div className="flex flex-col gap-6">
      <StatGrid label="Results" columns="four">
        <Stat
          label="Net result"
          note={
            costs.basis === "unknown"
              ? `${signedOrDash(metrics.gross)} gross, charges not recorded`
              : `${signedOrDash(metrics.gross)} before ${moneyOrDash(metrics.charges)} charges`
          }
        >
          <Pnl value={metrics.net} />
        </Stat>
        <Stat label="Trades" note={`${metrics.wins} won`}>
          {metrics.trades}
        </Stat>
        <Stat label="Win rate" note="of closed trades">
          {percentOf(metrics.win_rate)}
        </Stat>
        <Stat label="Expectancy" note="average net result per trade">
          <Pnl value={metrics.expectancy} />
        </Stat>
        <Stat label="Average win">
          <Pnl value={metrics.avg_win} />
        </Stat>
        <Stat label="Average loss">
          <Pnl value={metrics.avg_loss} />
        </Stat>
        <Stat label="Profit factor" note="wins divided by losses">
          {ratio(metrics.profit_factor)}
        </Stat>
        <Stat label="Biggest fall" note="from a previous high">
          {moneyOrDash(metrics.max_drawdown)}
        </Stat>
        <Stat label="Recovery factor" note={metrics.recovery_factor == null ? "needs a fall to compare against" : "net result divided by biggest fall"}>
          {ratio(metrics.recovery_factor)}
        </Stat>
        <Stat label="Average holding time">{duration(metrics.avg_holding_seconds)}</Stat>
        <Stat label="Slippage vs plan" note="negative means worse than planned">
          <Pnl value={metrics.slippage} />
        </Stat>
        <Stat label="Best trade">
          <Pnl value={metrics.best_trade?.net} />
        </Stat>
        <Stat label="Worst trade">
          <Pnl value={metrics.worst_trade?.net} />
        </Stat>
      </StatGrid>

      <p className="-mt-3 text-[13px] text-muted-foreground">
        {costs.basis === "unknown"
          ? "No charges were recorded, so these results have nothing taken off and are not a true net."
          : `Charges: ${costs.source}`}
      </p>

      {metrics.excluded_trades ? (
        <p role="note" className="-mt-3 text-[13px] text-muted-foreground">
          {metrics.excluded_trades} closed {metrics.excluded_trades === 1 ? "trade awaits" : "trades await"} confirmation and {metrics.excluded_trades === 1 ? "is" : "are"} excluded from these results.
        </p>
      ) : null}

      <Section
        title="Equity curve"
        note="net result, after charges"
        action={
          <Segmented
            label="Curve"
            value={curve}
            options={[
              { value: "per_trade", label: "Per trade" },
              { value: "per_day", label: "Per day" },
            ]}
            onChange={setCurve}
          />
        }
      >
        <Surface>
          <div className="p-4">
            <EquityCurve points={points} label={curve === "per_trade" ? "Equity curve, one point per trade" : "Equity curve, one point per day"} />
          </div>
        </Surface>
      </Section>

      <Section title="Results by exit reason">
        <Surface>
          {reasons.length === 0 ? (
            <p className="px-4 py-4 text-muted-foreground">No exit reasons were recorded.</p>
          ) : (
            <table className="w-full text-[13px]">
              <thead>
                <tr className="border-b text-xs text-dim">
                  <th className="px-4 py-2 text-left font-normal">Exit reason</th>
                  <th className="px-4 py-2 text-right font-normal">Trades</th>
                  <th className="px-4 py-2 text-right font-normal">Won</th>
                  <th className="px-4 py-2 text-right font-normal">Net result</th>
                </tr>
              </thead>
              <tbody>
                {reasons.map(([reason, totals]) => (
                  <tr key={reason} className="border-b last:border-0">
                    <td className="px-4 py-2">{exitReasonLabel(reason)}</td>
                    <td className="px-4 py-2 text-right tabular-nums">{totals.trades}</td>
                    <td className="px-4 py-2 text-right tabular-nums">{totals.wins}</td>
                    <td className="px-4 py-2 text-right">
                      <Pnl value={totals.net} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Surface>
      </Section>
    </div>
  );
}

/** Loading, error and empty states around a performance query. */
export function PerformanceState({
  query,
  environment,
}: Readonly<{
  query: { data: { metrics: PerformanceMetrics } | undefined; isLoading: boolean; refetch: () => unknown };
  environment: JournalEnvironment;
}>) {
  if (query.isLoading) {
    return (
      <Surface>
        <LoadingRows rows={4} />
      </Surface>
    );
  }
  if (!query.data) {
    return (
      <Surface>
        <LoadError what="the results" onRetry={() => void query.refetch()} />
      </Surface>
    );
  }
  return <PerformanceMetricsView metrics={query.data.metrics} environment={environment} />;
}

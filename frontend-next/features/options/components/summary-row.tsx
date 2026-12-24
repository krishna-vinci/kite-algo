"use client";

import { num, whole } from "@/features/market/lib/format";
import type { MarginView } from "@/features/options/lib/summary";
import { rupees } from "@/lib/format";
import { cn } from "@/lib/utils";

function Figure({ label, children, className, title }: Readonly<{ label: string; children: React.ReactNode; className?: string; title?: string }>) {
  return (
    <div className="min-w-0" title={title}>
      <dt className="text-[11px] text-muted-foreground">{label}</dt>
      <dd className={cn("text-[15px] leading-tight font-semibold tabular-nums", className)}>{children}</dd>
    </div>
  );
}

type Props = Readonly<{
  maxProfit: number | null;
  maxLoss: number | null;
  breakevens: number[];
  pop: number | null;
  rewardRisk: number | null;
  /** Positive is money received. */
  netPremium: number;
  margin: MarginView | null;
  greeks: { delta: number; gamma: number; theta: number; vega: number };
}>;

/** Everything the trade comes to, in one block: risk first, then reward, chance, cost and Greeks. */
export function SummaryRow({ maxProfit, maxLoss, breakevens, pop, rewardRisk, netPremium, margin, greeks }: Props) {
  return (
    <div className="flex flex-col gap-2">
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-4">
        <Figure label="Max loss" className="text-loss">
          {maxLoss === null ? "No limit" : rupees(Math.abs(maxLoss), 0)}
        </Figure>
        <Figure label="Max profit" className="text-gain">
          {maxProfit === null ? "No limit" : rupees(maxProfit, 0)}
        </Figure>
        <Figure label="Breakeven" title="Prices at expiry where the trade makes nothing">
          {breakevens.length ? breakevens.map((b) => whole(b)).join(", ") : "Never"}
        </Figure>
        <Figure label="Chance of profit" title="From the options' own volatility, at expiry">
          {pop == null ? "–" : `${Math.round(pop)}%`}
        </Figure>
        <Figure label="Reward / risk">{rewardRisk == null ? "–" : `${num(rewardRisk, 2)} : 1`}</Figure>
        <Figure label={netPremium >= 0 ? "Net credit" : "Net debit"}>{rupees(Math.abs(netPremium), 0)}</Figure>
        <Figure label="Margin needed" className={margin?.short ? "text-loss" : undefined} title={margin?.short ? "More than the available funds" : undefined}>
          {margin ? (
            <>
              {rupees(margin.required, 0)}
              {margin.available != null ? <span className="ml-1 text-xs font-normal text-muted-foreground">of {rupees(margin.available, 0)}</span> : null}
            </>
          ) : (
            "–"
          )}
        </Figure>
        {margin?.short ? (
          <p role="alert" className="col-span-full text-xs text-loss sm:col-span-1">
            Short by {rupees(margin.shortBy, 0)}
          </p>
        ) : null}
      </dl>
      <dl className="flex flex-wrap gap-x-5 gap-y-0.5 text-xs text-muted-foreground tabular-nums">
        {(
          [
            ["Delta", greeks.delta, 1],
            ["Gamma", greeks.gamma, 3],
            ["Theta", greeks.theta, 1],
            ["Vega", greeks.vega, 1],
          ] as const
        ).map(([label, value, digits]) => (
          <div key={label} className="flex gap-1.5">
            <dt>{label}</dt>
            <dd className="text-foreground">{num(value, digits)}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

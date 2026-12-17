"use client";

import Link from "next/link";
import { useMemo } from "react";

import { Button } from "@/components/ui/button";
import { ExitRulesCard } from "@/features/strategies/components/exit-rules-card";
import { PayoffChart } from "@/features/strategies/components/payoff-chart";
import { Pnl } from "@/features/strategies/components/strategy-parts";
import { TimelineFeed } from "@/features/strategies/components/timeline-feed";
import { useOptionExits } from "@/features/strategies/hooks/use-strategies-v2";
import { useStrategyTimeline } from "@/features/strategies/hooks/use-strategy-timeline";
import { spotFromRules } from "@/features/strategies/lib/exits";
import { buildPayoff } from "@/features/strategies/lib/payoff";
import { legName, signedQuantity } from "@/features/strategies/lib/v2-model";
import { price } from "@/features/market/lib/format";
import type { ExitRuleView, StrategyRowV2 } from "@/lib/owner/strategies-v2";

function levelOf(rules: ExitRuleView[] | undefined, side: "lower" | "upper"): number | null {
  const rule = rules?.find((item) => item.rule.includes("index") && item.rule.includes(side));
  return typeof rule?.level === "number" ? rule.level : null;
}

export function PositionTable({ row }: Readonly<{ row: StrategyRowV2 }>) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[13px]">
        <thead>
          <tr className="border-b text-xs text-dim">
            <th className="py-1 pr-2 text-left font-normal">Leg</th>
            <th className="px-2 py-1 text-right font-normal">Qty</th>
            <th className="px-2 py-1 text-right font-normal">Entry</th>
            <th className="px-2 py-1 text-right font-normal">Live</th>
            <th className="py-1 pl-2 text-right font-normal">P&amp;L</th>
          </tr>
        </thead>
        <tbody>
          {row.holdings.map((holding) => (
            <tr key={`${holding.symbol}-${holding.product}`} className="border-b last:border-0">
              <td className="py-1.5 pr-2">{legName(holding)}</td>
              <td className="px-2 py-1.5 text-right tabular-nums">{signedQuantity(holding.quantity)}</td>
              <td className="px-2 py-1.5 text-right tabular-nums">{holding.average_price == null ? "–" : price(holding.average_price)}</td>
              <td className="px-2 py-1.5 text-right tabular-nums">{holding.live_price == null ? "–" : price(holding.live_price)}</td>
              <td className="py-1.5 pl-2 text-right whitespace-nowrap">
                <Pnl value={holding.pnl} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** "1 lot, 65 per leg" when every leg holds the same quantity. */
function lotsText(row: StrategyRowV2): string | null {
  const sizes = new Set(row.holdings.map((holding) => Math.abs(holding.quantity)));
  if (sizes.size !== 1) return null;
  const [size] = [...sizes];
  const lot = row.holdings[0]?.lot_size;
  if (!lot || size % lot !== 0) return null;
  const lots = size / lot;
  return `${lots} ${lots === 1 ? "lot" : "lots"}, ${size} per leg`;
}

/** An open options trade: legs with live prices, the payoff, every exit rule with its distance, and the latest events. */
export function OptionsOverview({ row, onEdit }: Readonly<{ row: StrategyRowV2; onEdit: () => void }>) {
  const runId = row.option_run_id;
  const exits = useOptionExits(row.strategy_id, runId, { enabled: row.holdings.length > 0 });
  const timeline = useStrategyTimeline(row.strategy_id);
  const rules = exits.data?.rules;
  const spot = rules ? spotFromRules(rules) : null;
  const payoff = useMemo(() => buildPayoff(row.holdings, spot), [row.holdings, spot]);
  const lower = levelOf(rules, "lower");
  const upper = levelOf(rules, "upper");

  return (
    <>
      <div className="mt-1 grid border-y lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)] lg:divide-x max-lg:divide-y">
        <section aria-label="Open run" className="min-w-0 px-4 py-3.5">
          <header className="mb-2 flex min-h-8 items-center gap-3">
            <h2 className="text-[15px] font-semibold">Open run</h2>
            {lotsText(row) ? <span className="text-xs text-dim">{lotsText(row)}</span> : null}
            <span className="flex-1" />
            <Pnl value={row.pnl.unrealized ?? row.pnl.total} className="font-medium" />
          </header>
          {row.holdings.length === 0 ? (
            <p className="py-2 text-muted-foreground">It holds nothing right now.</p>
          ) : (
            <>
              <PositionTable row={row} />
              {payoff ? <PayoffChart payoff={payoff} spot={spot} lower={lower} upper={upper} /> : null}
            </>
          )}
        </section>
        {runId ? (
          <ExitRulesCard
            rules={rules}
            loading={exits.isLoading}
            error={exits.isError}
            onRetry={() => void exits.refetch()}
            onEdit={row.holdings.length > 0 ? onEdit : undefined}
          />
        ) : (
          <section aria-label="Exit rules" className="px-4 py-3.5">
            <h2 className="text-[15px] font-semibold">Exit rules</h2>
            <p className="py-3 text-muted-foreground">This strategy has no open options trade, so there are no exit rules to show.</p>
          </section>
        )}
      </div>

      <section aria-label="Latest" className="px-4 py-3.5">
        <header className="mb-1 flex min-h-8 items-center">
          <h2 className="text-[15px] font-semibold">Latest</h2>
          <span className="flex-1" />
          <Button size="sm" variant="ghost" asChild>
            <Link href="?tab=activity" replace scroll={false}>
              All events
            </Link>
          </Button>
        </header>
        <TimelineFeed events={timeline.events} loading={timeline.isLoading} error={timeline.isError} onRetry={timeline.refetch} limit={3} />
      </section>
    </>
  );
}

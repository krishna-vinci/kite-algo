"use client";

import Link from "next/link";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { ExitRulesCard } from "@/features/strategies/components/exit-rules-card";
import { OptionRunInsight } from "@/features/strategies/components/option-run-insight";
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

const STALE_MS = 30_000;

/** e.g. "21 Dec 2026, 10:12 IST". An unreadable stamp is shown as unknown. */
function ist(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "time unknown";
  return `${date.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })} IST`;
}

function useClock(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 5_000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

const INTERVENTION: Record<string, string> = {
  waiting: "Waiting for you",
  claimed: "Claimed, being handled",
  takeover: "Manual takeover in progress",
  resolved: "Resolved",
};

/**
 * Four facts about one open run: the exit nearest to firing, the last check on record, the legs left and any manual
 * intervention. It reports records only. It never says the position is covered, and an absent record is not a good sign.
 */
function ProtectionGlance({ row }: Readonly<{ row: StrategyRowV2 }>) {
  const now = useClock();
  const check = row.protection_check;
  const checkedAt = check?.checked_at ?? null;
  const stale = checkedAt != null && now - Date.parse(checkedAt) > STALE_MS;
  const state = check?.intervention ?? null;
  const open = state != null && state !== "resolved";
  const late = open && check?.deadline != null && Date.parse(check.deadline) < now;
  const exit = row.nearest_exit;
  const legs = row.holdings.length;

  const item = (name: string, body: ReactNode) => (
    <div className="min-w-0">
      <dt className="text-xs text-dim">{name}</dt>
      <dd className="mt-0.5 break-words">{body}</dd>
    </div>
  );
  return (
    <section aria-label="Protection at a glance" className="mt-1 px-4 py-3">
      <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
        {item("Active exit", exit ? <>{exit.label}{exit.distance_text ? <span className="block text-xs text-muted-foreground">{exit.distance_text}</span> : null}</> : "None found")}
        {item(
          "Last recorded check",
          check === undefined ? "Not available" : checkedAt == null ? "No check recorded" : (
            <>
              <time dateTime={checkedAt}>{ist(checkedAt)}</time>
              {stale ? <span className="block text-xs font-medium text-warn">Stale · over 30 seconds old</span> : null}
              {check?.incomplete ? <span className="block text-xs font-medium text-warn">Incomplete</span> : null}
            </>
          ),
        )}
        {item("Legs left", `${legs} ${legs === 1 ? "leg" : "legs"}`)}
        {item(
          "Manual intervention",
          check === undefined ? "Not available" : state == null ? "None recorded" : (
            <>
              {state === "waiting" ? <span className="block font-medium text-warn">Action needed</span> : null}
              <span className={open ? "font-medium" : undefined}>{INTERVENTION[state] ?? `${state.charAt(0).toUpperCase()}${state.slice(1).replace(/_/g, " ")}`}</span>
              {open && check?.deadline ? (
                <span className={`block text-xs ${late ? "font-medium text-warn" : "text-muted-foreground"}`}>
                  {late ? "Deadline passed" : "Act by"} <time dateTime={check.deadline}>{ist(check.deadline)}</time>
                </span>
              ) : null}
            </>
          ),
        )}
      </dl>
      <p className="mt-2 text-xs text-muted-foreground">Records only. The last check does not show the position is covered right now.</p>
    </section>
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
      {runId && row.holdings.length > 0 && row.holdings.every((leg) => leg.run_id === runId) ? <ProtectionGlance row={row} /> : null}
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
      <OptionRunInsight row={row} />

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

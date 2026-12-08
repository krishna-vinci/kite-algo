"use client";

import Link from "next/link";
import { ChevronDownIcon, PlusIcon } from "lucide-react";
import { useState } from "react";

import { Empty, LoadError, LoadingRows, PageHeader, Section, Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { StrategyRow, StrategyRowsHeader } from "@/features/strategies/components/strategy-row";
import { strategyStatus, type OverviewKind } from "@/features/strategies/lib/overview";
import { portfolioPrices } from "@/lib/owner/prices";
import { useNow, usePortfolio, useStrategiesOverview } from "@/lib/owner/queries";
import type { StrategyOverview } from "@/lib/owner/types";
import { cn } from "@/lib/utils";

const GROUPS: { title: string; kinds: OverviewKind[]; folded?: boolean }[] = [
  { title: "Needs you", kinds: ["attention", "waiting"] },
  { title: "Running or scheduled", kinds: ["running", "scheduled"] },
  { title: "Not scheduled", kinds: ["idle"] },
  { title: "Switched off", kinds: ["off"], folded: true },
];

const FILTERS = [
  { value: "all", label: "All" },
  { value: "live", label: "Real money" },
  { value: "paper", label: "Practice" },
] as const;

function Group({
  title,
  folded,
  rows,
  prices,
  now,
}: Readonly<{
  title: string;
  folded?: boolean;
  rows: StrategyOverview[];
  prices: ReadonlyMap<string, number>;
  now: Date;
}>) {
  const [open, setOpen] = useState(!folded);
  if (rows.length === 0) return null;
  return (
    <Section
      title={title}
      note={rows.length}
      action={
        folded ? (
          <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? "Hide" : "Show"}
            <ChevronDownIcon className={cn("size-4 transition-transform", open && "rotate-180")} aria-hidden />
          </Button>
        ) : undefined
      }
    >
      {open ? (
        <Surface>
          <StrategyRowsHeader />
          <ul className="divide-y">
            {rows.map((row) => (
              <StrategyRow key={row.strategy_id} strategy={row} prices={prices} now={now} />
            ))}
          </ul>
        </Surface>
      ) : null}
    </Section>
  );
}

export function HostedStrategiesListPage() {
  const now = useNow();
  const overview = useStrategiesOverview();
  const portfolio = usePortfolio();
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["value"]>("all");

  const strategies = overview.data?.strategies ?? [];
  const shown = strategies.filter((row) => filter === "all" || (row.mode === "live") === (filter === "live"));
  const prices = portfolioPrices(portfolio.data);

  return (
    <div className="flex flex-col gap-7">
      <PageHeader
        title="Strategies"
        description="What each one is doing, what it holds and how it has done."
        actions={
          <Button asChild>
            <Link href="/strategies/new">
              <PlusIcon className="size-4" aria-hidden />
              New strategy
            </Link>
          </Button>
        }
      />

      {overview.isLoading ? (
        <Surface>
          <LoadingRows rows={4} />
        </Surface>
      ) : !overview.data ? (
        <Surface>
          <LoadError what="your strategies" onRetry={() => void overview.refetch()} />
        </Surface>
      ) : strategies.length === 0 ? (
        <Surface>
          <Empty
            title="No strategies yet"
            action={
              <Button asChild>
                <Link href="/strategies/new">New strategy</Link>
              </Button>
            }
          >
            Start with a ready-made example in practice mode. It uses real prices and no money.
          </Empty>
        </Surface>
      ) : (
        <>
          <div role="group" aria-label="Show" className="flex gap-1">
            {FILTERS.map((item) => (
              <Button
                key={item.value}
                size="sm"
                variant={filter === item.value ? "secondary" : "ghost"}
                aria-pressed={filter === item.value}
                onClick={() => setFilter(item.value)}
              >
                {item.label}
              </Button>
            ))}
          </div>
          {shown.length === 0 ? <p className="text-muted-foreground">No strategies of this kind.</p> : null}
          {GROUPS.map((group) => (
            <Group
              key={group.title}
              title={group.title}
              folded={group.folded}
              rows={shown.filter((row) => group.kinds.includes(strategyStatus(row, now).kind))}
              prices={prices}
              now={now}
            />
          ))}
          <p className="text-sm text-muted-foreground">Results are before brokerage, taxes and other charges.</p>
        </>
      )}
    </div>
  );
}

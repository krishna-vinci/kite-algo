"use client";

import { useMemo } from "react";

import { LeadersLaggards } from "@/features/market/components/leaders-laggards";
import { Body, Panel, SettingsLink, SkeletonRows, Warnings } from "@/features/market/components/panel";
import { Segmented } from "@/features/market/components/segmented";
import { Treemap } from "@/features/market/components/treemap";
import { useLiveMovers } from "@/features/market/hooks/use-live-movers";
import { useMovers } from "@/features/market/hooks/use-market-queries";
import { useThemeName } from "@/features/market/hooks/use-theme-name";
import { points, shortDate } from "@/features/market/lib/format";
import { MOVERS_PERIODS, heatCapFor, topSector } from "@/features/market/lib/movers";
import { Skeleton } from "@/components/ui/skeleton";
import type { MoversData, MoversPeriod } from "@/features/market/types";
import { cn } from "@/lib/utils";

export type MoversView = "treemap" | "list";

type MoversPanelProps = Readonly<{
  /** Kite index name ("NIFTY 50"). */
  indexName: string;
  view: MoversView;
  onView: (view: MoversView) => void;
  period: MoversPeriod;
  onPeriod: (period: MoversPeriod) => void;
  selected: string | null;
  onSelect: (symbol: string) => void;
  /** Phone: the list only, no tabs and no sector totals. */
  compact: boolean;
}>;

function Footer({ movers }: Readonly<{ movers: MoversData }>) {
  const top = topSector(movers.sectors);
  return (
    <dl className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted-foreground">
      <div className="flex gap-1.5">
        <dt>Advancers</dt>
        <dd className="font-semibold tabular-nums text-gain">▲ {movers.breadth.advancers}</dd>
      </div>
      <div className="flex gap-1.5">
        <dt>Decliners</dt>
        <dd className="font-semibold tabular-nums text-loss">▼ {movers.breadth.decliners}</dd>
      </div>
      {top ? (
        <div className="flex gap-1.5">
          <dt>Top sector</dt>
          <dd className="font-semibold text-foreground">
            {top.sector} <span className="tabular-nums">{points(top.points, 0)} pts</span>
          </dd>
        </div>
      ) : null}
      <div className="flex gap-1.5" title="Index move minus the sum of the stocks' points. A large number means a stale weight.">
        <dt>Residual</dt>
        <dd className="font-semibold tabular-nums text-foreground">{points(movers.residual_points)} pts</dd>
      </div>
    </dl>
  );
}

export function MoversPanel({ indexName, view, onView, period, onPeriod, selected, onSelect, compact }: MoversPanelProps) {
  const baseline = useMovers(indexName, period);
  const liveData = useLiveMovers(baseline.data, period, indexName);
  const movers = liveData === baseline.data ? baseline : { ...baseline, data: liveData };
  const theme = useThemeName();
  const weighted = useMemo(() => movers.data?.stocks.some((s) => s.weight_pct != null) ?? true, [movers.data]);
  // keepPreviousData shows the old period while the new one loads; dim it so it is not mistaken for the new one.
  const switching = movers.data?.period != null && movers.data.period !== period;
  const effective: MoversView = compact ? "list" : view;

  return (
    <Panel
      title="Movers"
      result={movers}
      quietBelowS={15}
      actions={
        <>
          {compact ? null : (
            <Segmented
              label="Movers view"
              value={view}
              onChange={onView}
              options={[
                { value: "treemap", label: "Treemap", hint: "T" },
                { value: "list", label: "Leaders / Laggards" },
              ]}
            />
          )}
          <Segmented
            label="Movers period"
            value={period}
            onChange={onPeriod}
            options={MOVERS_PERIODS.map((value) => ({ value, label: value }))}
          />
          {movers.data?.period_start && period !== "1D" ? (
            <span className="text-xs text-muted-foreground">since {shortDate(movers.data.period_start)}</span>
          ) : null}
        </>
      }
      className={cn(compact ? "" : "min-h-[320px]")}
    >
      <Body
        result={movers}
        skeleton={
          effective === "treemap" ? <Skeleton className="h-[260px] w-full" /> : <SkeletonRows rows={8} />
        }
        className={cn("flex min-h-0 flex-1 flex-col gap-2.5", switching && "opacity-50")}
      >
        {(data) =>
          data.stocks.length === 0 || !weighted ? (
            <p className="text-[13px] text-muted-foreground">
              No index weights for {indexName}. Check quote coverage and the baseline in <SettingsLink>Settings</SettingsLink>.
            </p>
          ) : (
            <>
              {effective === "treemap" ? (
                <Treemap stocks={data.stocks} theme={theme} heatCap={heatCapFor(period)} selected={selected} onSelect={onSelect} />
              ) : (
                <LeadersLaggards movers={data} onSelect={onSelect} showSectors={!compact} />
              )}
              <Footer movers={data} />
              {data.weight_basis ? <p className="text-xs text-dim">{data.weight_basis}</p> : null}
            </>
          )
        }
      </Body>
      <Warnings warnings={movers.warnings} />
    </Panel>
  );
}

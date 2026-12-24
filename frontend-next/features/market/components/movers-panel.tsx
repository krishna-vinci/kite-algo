"use client";

import { useId, useMemo, useState } from "react";

import { LeadersLaggards } from "@/features/market/components/leaders-laggards";
import { Body, Panel, SettingsLink, SkeletonRows, Warnings } from "@/features/market/components/panel";
import { Segmented } from "@/features/market/components/segmented";
import { Treemap } from "@/features/market/components/treemap";
import { matchesSelection, useLiveMovers } from "@/features/market/hooks/use-live-movers";
import { useMovers } from "@/features/market/hooks/use-market-queries";
import { useThemeName } from "@/features/market/hooks/use-theme-name";
import { points, pts, share, shortDate } from "@/features/market/lib/format";
import { MOVERS_PERIODS, heatCapFor, rankMovers, topSector } from "@/features/market/lib/movers";
import { Skeleton } from "@/components/ui/skeleton";
import type { MoverStock, MoversData, MoversPeriod } from "@/features/market/types";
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

/** Priced stocks must hold this much of the index weight, or a missing heavyweight could change the answer. */
const MIN_COVERAGE_PCT = 95;
const MAX_COVERAGE_PCT = 105;
/** Below this many points in total a share is only rounding noise. */
const MIN_POINTS = 0.1;

type Side = {
  count: number;
  total: number;
  /** The three biggest as a percentage of this side's own total. Null when the side is too small to split. */
  sharePct: number | null;
  top: MoverStock[];
};
export type TopShare = { up: Side; down: Side; coveredPct: number; missing: number };

/**
 * How much of all points added, and of all points taken, comes from the three biggest stocks. Each side is
 * measured against its own total, never the net move. A string says why there is no answer.
 */
export function topShare(stocks: MoverStock[]): TopShare | string {
  const known = stocks.filter((s) => s.points != null && Number.isFinite(s.points) && s.weight_pct != null && s.weight_pct > 0);
  const coveredPct = known.reduce((sum, s) => sum + (s.weight_pct as number), 0);
  if (!(coveredPct >= MIN_COVERAGE_PCT)) {
    return `Stocks with a price and a weight cover ${share(coveredPct)} of the index. At least ${MIN_COVERAGE_PCT}% is needed.`;
  }
  if (coveredPct > MAX_COVERAGE_PCT) return `The index weights add up to ${share(coveredPct)}, so a share would be wrong.`;
  const { leaders, laggards } = rankMovers(known, known.length);
  const side = (rows: MoverStock[]): Side => {
    const sum = (list: MoverStock[]) => list.reduce((acc, s) => acc + (s.points as number), 0);
    const total = sum(rows);
    const top = rows.slice(0, 3);
    return { count: rows.length, total, top, sharePct: Math.abs(total) < MIN_POINTS ? null : (sum(top) / total) * 100 };
  };
  return { up: side(leaders), down: side(laggards), coveredPct, missing: stocks.length - known.length };
}

function ShareSide({ side, adding }: Readonly<{ side: Side; adding: boolean }>) {
  const verb = adding ? "adding" : "taking";
  return (
    <div className="min-w-0">
      <p>
        {side.count === 0
          ? `No stock is ${verb} points.`
          : side.sharePct == null
            ? `Less than ${MIN_POINTS} pts ${adding ? "added" : "taken"} in total.`
            : side.count <= 3
              ? `Only ${side.count} ${side.count === 1 ? "stock is" : "stocks are"} ${verb} points.`
              : `3 of ${side.count} stocks ${verb}: ${share(side.sharePct, 0)} of ${pts(side.total)}`}
      </p>
      {side.sharePct == null ? null : (
        <ol>
          {side.top.map((stock) => (
            <li key={stock.symbol} className="flex justify-between gap-2">
              <span className="truncate text-foreground">{stock.symbol}</span>
              <span className={cn("shrink-0 tabular-nums", adding ? "text-gain" : "text-loss")}>{pts(stock.points)}</span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

function ShareDetail({ id, result, scope }: Readonly<{ id: string; result: TopShare | string; scope: string }>) {
  return (
    <div id={id} role="group" aria-label="Top 3 share" className="shrink-0 space-y-1 border-t pt-1.5 text-xs text-muted-foreground">
      {typeof result === "string" ? (
        <p>{result}</p>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-x-5">
            <ShareSide side={result.up} adding />
            <ShareSide side={result.down} adding={false} />
          </div>
          <p>
            {scope}. Estimated points; each side against its own total, not the net move. Residual left out.
            {result.missing > 0 || result.coveredPct < 99.5
              ? ` Partial: covers ${share(result.coveredPct)} of index weight${result.missing > 0 ? `, ${result.missing} ${result.missing === 1 ? "stock" : "stocks"} left out` : ""}.`
              : null}
          </p>
        </>
      )}
    </div>
  );
}

type FooterProps = Readonly<{ movers: MoversData; result: TopShare | string; open: boolean; onToggle: () => void; detailId: string }>;

function Footer({ movers, result, open, onToggle, detailId }: FooterProps) {
  const top = topSector(movers.sectors);
  const sideText = (side: Side) => (side.sharePct == null ? "–" : share(side.sharePct, 0));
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
      <div className="flex gap-1.5" title="The three biggest stocks' share of all points added (▲) and of all points taken (▼).">
        <dt>Top 3 share</dt>
        <dd>
          <button
            type="button"
            aria-expanded={open}
            aria-controls={open ? detailId : undefined}
            onClick={onToggle}
            className="relative font-semibold text-foreground tabular-nums underline decoration-dotted underline-offset-4 max-lg:py-1"
          >
            {typeof result === "string" ? (
              "not available"
            ) : (
              <>
                <span aria-hidden="true">▲ </span>
                {sideText(result.up)}
                <span className="sr-only"> of points added,</span>
                <span aria-hidden="true"> ▼</span> {sideText(result.down)}
                <span className="sr-only"> of points taken</span>
                {result.missing > 0 || result.coveredPct < 99.5 ? <span className="font-normal text-muted-foreground"> partial</span> : null}
              </>
            )}
          </button>
        </dd>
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
  const [shareOpen, setShareOpen] = useState(false);
  const shareId = useId();
  // keepPreviousData shows the old index or period while the new one loads; dim it so it is not mistaken for the new one.
  const switching = movers.data != null && !matchesSelection(movers.data, period, indexName);
  const shareResult = useMemo(() => {
    if (switching) return `Loading ${indexName}, ${period}.`;
    if (movers.stale || movers.error != null) return "Not worked out from old prices. It returns when prices refresh.";
    return topShare(movers.data?.stocks ?? []);
  }, [switching, indexName, period, movers.stale, movers.error, movers.data]);
  const effective: MoversView = compact ? "list" : view;
  const skeleton = effective === "treemap" ? <Skeleton className="h-[260px] w-full" /> : <SkeletonRows rows={8} />;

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
          {movers.data?.period_start && period !== "1D" && !switching ? (
            <span className="text-xs text-muted-foreground">since {shortDate(movers.data.period_start)}</span>
          ) : null}
        </>
      }
      className={cn(compact ? "" : "min-h-[320px]")}
    >
      <Body
        result={movers}
        skeleton={skeleton}
        className={cn("flex min-h-0 flex-1 flex-col gap-2.5", switching && "opacity-50", shareOpen && "overflow-y-auto")}
      >
        {(data) =>
          (data.stocks.length === 0 || !weighted) && switching ? (
            // The previous index had no weights. That says nothing about the one being loaded.
            <div aria-busy="true">{skeleton}</div>
          ) : data.stocks.length === 0 || !weighted ? (
            <p className="text-[13px] text-muted-foreground">
              No index weights for {indexName}. Check quote coverage and the baseline in <SettingsLink>Settings</SettingsLink>.
            </p>
          ) : (
            <>
              {/* With the share detail open the stocks keep a usable height and the panel scrolls instead. */}
              <div className={cn("flex flex-1 flex-col", shareOpen ? "min-h-28" : "min-h-0")}>
                {effective === "treemap" ? (
                  <Treemap stocks={data.stocks} theme={theme} heatCap={heatCapFor(data.period ?? "1D")} selected={selected} onSelect={onSelect} />
                ) : (
                  <LeadersLaggards movers={data} onSelect={onSelect} showSectors={!compact} />
                )}
              </div>
              <Footer movers={data} result={shareResult} open={shareOpen} onToggle={() => setShareOpen((on) => !on)} detailId={shareId} />
              {shareOpen ? <ShareDetail id={shareId} result={shareResult} scope={`${indexName}, ${period}`} /> : null}
              {data.weight_basis ? <p className="text-xs text-dim">{data.weight_basis}</p> : null}
            </>
          )
        }
      </Body>
      <Warnings warnings={switching ? [] : movers.warnings} />
    </Panel>
  );
}

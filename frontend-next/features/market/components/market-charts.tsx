"use client";

import { ExternalLink } from "lucide-react";
import { useSearchParams } from "next/navigation";

import { ChartControls, ChartPanel } from "@/features/market/components/chart-panel";
import { StraddlePanel } from "@/features/market/components/straddle-panel";
import type { MarketView } from "@/features/market/hooks/use-market-view";
import { indexOption } from "@/features/market/lib/indices";
import type { IndexKey } from "@/features/market/types";
import { cn } from "@/lib/utils";

type MarketChartsProps = Readonly<{
  view: MarketView;
  update: (patch: Partial<MarketView>) => void;
  focus: string | null;
  onClearFocus: () => void;
  holiday: boolean | null;
  stacked: boolean;
  /** Shows the "open in a new tab" link (not on the pop-out page itself). */
  popOut?: boolean;
}>;

/** The index chart (or NIFTY and BANK NIFTY side by side), each with its ATM straddle below. */
export function MarketCharts({ view, update, focus, onClearFocus, holiday, stacked, popOut = false }: MarketChartsProps) {
  const query = useSearchParams().toString();
  const pair = view.pair && !focus;
  const chooseIndex = (index: IndexKey) => {
    onClearFocus();
    update({ index, pair: false });
  };
  const chooseBoth = () => {
    onClearFocus();
    update({ pair: true });
  };

  const controls = (
    <ChartControls
      index={view.index}
      pair={pair}
      onIndex={chooseIndex}
      onPair={chooseBoth}
      interval={view.interval}
      onInterval={(interval) => update({ interval })}
      straddle={view.straddle}
      onStraddle={(straddle) => update({ straddle })}
    />
  );
  const popOutLink = popOut ? (
    <a
      href={`/charts${query ? `?${query}` : ""}`}
      target="_blank"
      rel="noopener"
      aria-label="Open charts in a new tab"
      title="Open charts in a new tab"
      className="inline-flex size-7 items-center justify-center rounded-md border text-muted-foreground hover:bg-secondary hover:text-foreground"
    >
      <ExternalLink className="size-3.5" aria-hidden />
    </a>
  ) : null;

  const column = (index: IndexKey, withControls: boolean) => (
    <div key={index} className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="flex min-h-0 flex-[1.75] flex-col">
        <ChartPanel
          index={index}
          interval={view.interval}
          focusSymbol={focus}
          onIndex={chooseIndex}
          pair={view.pair}
          onPair={chooseBoth}
          controls={withControls}
          straddle={view.straddle}
          onStraddle={(straddle) => update({ straddle })}
          onInterval={(interval) => update({ interval })}
          onClearFocus={onClearFocus}
          holiday={holiday}
          extra={withControls ? popOutLink : null}
        />
      </div>
      {view.straddle && !focus ? (
        <div className="flex min-h-0 flex-1 flex-col border-t">
          <StraddlePanel index={indexOption(index)} interval={view.interval} />
        </div>
      ) : null}
    </div>
  );

  if (!pair) return <div className="flex min-h-0 flex-1 flex-col">{column(view.index, true)}</div>;
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b px-4 py-2">
        {controls}
        {popOutLink ? <span className="ml-auto">{popOutLink}</span> : null}
      </div>
      <div className={cn("min-h-0 flex-1", stacked ? "flex flex-col divide-y" : "grid grid-cols-2 divide-x")}>
        {column("NIFTY", false)}
        {column("BANKNIFTY", false)}
      </div>
    </div>
  );
}

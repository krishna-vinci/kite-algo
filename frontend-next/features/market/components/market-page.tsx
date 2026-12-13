"use client";

import { useState } from "react";

import { ChartPanel } from "@/features/market/components/chart-panel";
import { EventsPanel } from "@/features/market/components/events-panel";
import { GlobalPanel } from "@/features/market/components/global-panel";
import { MoversPanel, type MoversView } from "@/features/market/components/movers-panel";
import { OptionsPanel } from "@/features/market/components/options-panel";
import { Segmented } from "@/features/market/components/segmented";
import { SigmaPanel } from "@/features/market/components/sigma-panel";
import { useLayoutMode } from "@/features/market/hooks/use-layout-mode";
import { useMarketHotkeys } from "@/features/market/hooks/use-market-hotkeys";
import { useMarketView } from "@/features/market/hooks/use-market-view";
import { nextInterval } from "@/features/market/lib/candles";
import { indexOption } from "@/features/market/lib/indices";
import type { IndexKey } from "@/features/market/types";
import { useSafetyReadiness } from "@/features/platform/hooks/use-safety-queries";
import { marketClosed } from "@/features/platform/lib/readiness";

type BottomTab = "sigma" | "options" | "global" | "events";

/** The Market page: chart and movers on top, sigma, options, global and events below. */
export function MarketPage() {
  const { view, update } = useMarketView();
  const layout = useLayoutMode();
  const readiness = useSafetyReadiness();
  const holiday = marketClosed(readiness.data);
  const [focus, setFocus] = useState<string | null>(null);
  const [moversView, setMoversView] = useState<MoversView>("treemap");
  const [bottom, setBottom] = useState<BottomTab>("sigma");
  const option = indexOption(view.index);

  function chooseIndex(key: IndexKey) {
    setFocus(null);
    update({ index: key });
  }

  useMarketHotkeys({
    onNifty: () => chooseIndex("NIFTY"),
    onBankNifty: () => chooseIndex("BANKNIFTY"),
    onInterval: () => update({ interval: nextInterval(view.interval) }),
    onMoversView: () => setMoversView((current) => (current === "treemap" ? "list" : "treemap")),
    onSigmaMode: () => update({ sigma: view.sigma === "hist" ? "iv" : "hist" }),
    onEscape: () => setFocus(null),
  });

  const chart = (
    <ChartPanel
      index={view.index}
      interval={view.interval}
      focusSymbol={focus}
      onIndex={chooseIndex}
      onInterval={(interval) => update({ interval })}
      onClearFocus={() => setFocus(null)}
      holiday={holiday}
    />
  );
  const movers = (
    <MoversPanel
      indexName={option.name}
      view={moversView}
      onView={setMoversView}
      period={view.movers}
      onPeriod={(movers) => update({ movers })}
      selected={focus}
      onSelect={setFocus}
      compact={layout === "phone"}
    />
  );
  const sigma = (
    <SigmaPanel indexName={option.name} mode={view.sigma} onMode={(mode) => update({ sigma: mode })} wide={layout === "tabs"} />
  );
  const options = <OptionsPanel index={option} />;

  if (layout === "phone") {
    return (
      <div className="flex flex-col divide-y">
        {chart}
        {movers}
      </div>
    );
  }

  if (layout === "tabs") {
    const panels: Record<BottomTab, React.ReactNode> = { sigma, options, global: <GlobalPanel />, events: <EventsPanel /> };
    return (
      <div className="grid h-[calc(100dvh-3rem-var(--deck-h,32px))] grid-cols-[minmax(0,1.45fr)_minmax(0,1fr)] grid-rows-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <div className="flex min-h-0 flex-col border-r border-b">{chart}</div>
        <div className="flex min-h-0 flex-col border-b">{movers}</div>
        <div className="col-span-2 flex min-h-0 flex-col">
          <div className="px-4 pt-2.5">
            <Segmented
              label="More market data"
              value={bottom}
              onChange={setBottom}
              options={[
                { value: "sigma", label: "Sigma" },
                { value: "options", label: "Options" },
                { value: "global", label: "Global" },
                { value: "events", label: "Events" },
              ]}
            />
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto">{panels[bottom]}</div>
        </div>
      </div>
    );
  }

  return (
    <div className="grid h-[calc(100dvh-3rem-var(--deck-h,32px))] grid-cols-[minmax(0,1.45fr)_minmax(0,1fr)] grid-rows-[minmax(0,1.25fr)_minmax(0,1fr)]">
      <div className="flex min-h-0 flex-col border-r border-b">{chart}</div>
      <div className="flex min-h-0 flex-col border-b">{movers}</div>
      <div className="grid min-h-0 grid-cols-2 border-r">
        <div className="min-h-0 overflow-y-auto border-r">{sigma}</div>
        <div className="min-h-0 overflow-y-auto">{options}</div>
      </div>
      <div className="grid min-h-0 grid-cols-2">
        <div className="min-h-0 overflow-y-auto border-r">
          <GlobalPanel />
        </div>
        <div className="flex min-h-0 flex-col">
          <EventsPanel />
        </div>
      </div>
    </div>
  );
}

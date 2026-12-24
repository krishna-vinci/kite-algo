"use client";

import { useEffect, useState } from "react";

import { MarketCharts } from "@/features/market/components/market-charts";
import { useLayoutMode } from "@/features/market/hooks/use-layout-mode";
import { useMarketHotkeys } from "@/features/market/hooks/use-market-hotkeys";
import { useMarketView } from "@/features/market/hooks/use-market-view";
import { nextInterval } from "@/features/market/lib/candles";
import { useSafetyReadiness } from "@/features/platform/hooks/use-safety-queries";
import { marketClosed } from "@/features/platform/lib/readiness";

const noop = () => {};

/** Pop-out: the index charts and their straddles alone, full screen, for a second monitor. */
export default function ChartsPage() {
  const { view, update } = useMarketView();
  const layout = useLayoutMode();
  const readiness = useSafetyReadiness();
  const holiday = marketClosed(readiness.data);
  const [focus, setFocus] = useState<string | null>(null);

  useEffect(() => {
    document.title = "Charts";
  }, []);

  useMarketHotkeys({
    onNifty: () => update({ index: "NIFTY", pair: false }),
    onBankNifty: () => update({ index: "BANKNIFTY", pair: false }),
    onBoth: () => update({ pair: true }),
    onStraddle: () => update({ straddle: !view.straddle }),
    onInterval: () => update({ interval: nextInterval(view.interval) }),
    onMoversView: noop,
    onSigmaMode: noop,
    onEscape: () => setFocus(null),
  });

  return (
    <main className="flex h-dvh min-h-0 flex-col overflow-y-auto bg-background">
      <MarketCharts
        view={view}
        update={update}
        focus={focus}
        onClearFocus={() => setFocus(null)}
        holiday={holiday}
        stacked={layout === "phone"}
      />
    </main>
  );
}

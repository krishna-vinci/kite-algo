"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useMemo } from "react";

import { INTERVALS_DEFAULT, parseInterval } from "@/features/market/lib/candles";
import { DEFAULT_INDEX, parseIndexKey } from "@/features/market/lib/indices";
import { parseMoversPeriod } from "@/features/market/lib/movers";
import type { SigmaMode } from "@/features/market/lib/sigma";
import type { ChartRange, IndexKey, MoversPeriod } from "@/features/market/types";

/** `pair` shows NIFTY and BANK NIFTY side by side; `index` still drives movers, sigma and options. */
export type MarketView = { index: IndexKey; pair: boolean; straddle: boolean; interval: ChartRange; sigma: SigmaMode; movers: MoversPeriod };

/** Page state that a link or an agent can open: `?index=BANKNIFTY&pair=1&interval=15m&sigma=iv`. Defaults stay out of the URL. */
export function useMarketView() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const paramText = params.toString();

  const view = useMemo<MarketView>(() => {
    const search = new URLSearchParams(paramText);
    return {
      index: parseIndexKey(search.get("index")),
      pair: search.get("pair") === "1",
      straddle: search.get("options") !== "0",
      interval: parseInterval(search.get("interval")),
      sigma: search.get("sigma") === "iv" ? "iv" : "hist",
      movers: parseMoversPeriod(search.get("movers")),
    };
  }, [paramText]);

  const update = useCallback(
    (patch: Partial<MarketView>) => {
      const next = { ...view, ...patch };
      const search = new URLSearchParams(paramText);
      const set = (key: string, value: string, isDefault: boolean) => {
        if (isDefault) search.delete(key);
        else search.set(key, value);
      };
      set("index", next.index, next.index === DEFAULT_INDEX);
      set("pair", "1", !next.pair);
      set("options", "0", next.straddle);
      set("interval", next.interval, next.interval === INTERVALS_DEFAULT);
      set("sigma", next.sigma, next.sigma === "hist");
      set("movers", next.movers, next.movers === "1D");
      const text = search.toString();
      router.replace(text ? `${pathname}?${text}` : pathname, { scroll: false });
    },
    [paramText, pathname, router, view],
  );

  return { view, update };
}

"use client";

import { useStrategiesOverview } from "@/lib/owner/queries";

type StrategyRef = {
  template_id?: string | null;
  template_key?: string | null;
  display_name?: string | null;
};

/**
 * The journal stores a hosted strategy under its internal id. The owner sees
 * the name they gave it, wherever the id turns up.
 */
export function useStrategyName(): (strategy: StrategyRef | null | undefined, fallback?: string) => string {
  const strategies = useStrategiesOverview().data?.strategies;
  return (strategy, fallback = "Unnamed strategy") => {
    const raw = strategy?.display_name || strategy?.template_key || strategy?.template_id;
    if (!raw || raw === "unknown_strategy") return raw ? "Not from a strategy" : fallback;
    const id = raw.match(/hs_[0-9a-f]{32}/)?.[0];
    return id ? (strategies?.find((row) => row.strategy_id === id)?.name ?? "Deleted strategy") : raw;
  };
}

export function StrategyName({ strategy }: Readonly<{ strategy: StrategyRef | null | undefined }>) {
  return useStrategyName()(strategy);
}

"use client";

import { useSearchParams } from "next/navigation";
import { useState } from "react";

import { PerformanceState, Segmented } from "@/features/journal/components/performance-view";
import { RANGES, rangeFor, type RangeKey } from "@/features/journal/lib/ranges";
import { useStrategyPerformance } from "@/features/strategies/hooks/use-strategies-v2";
import type { JournalEnvironment } from "@/lib/journal/v3";
import { useNow } from "@/lib/owner/queries";

/** One strategy's Performance tab. Real money and practice are never mixed: the owner picks one. */
export function PerformancePanel({ strategyId, mode }: Readonly<{ strategyId: string; mode: string }>) {
  const now = useNow();
  const params = useSearchParams();
  const modeParam = params.get("environment");
  const [environment, setEnvironment] = useState<JournalEnvironment>(modeParam === "live" || modeParam === "paper" ? modeParam : mode === "live" ? "live" : "paper");
  const [range, setRange] = useState<RangeKey>("all");
  const from = params.get("from");
  const to = params.get("to");
  const isDate = (value: string | null): value is string => Boolean(value && /^\d{4}-\d{2}-\d{2}$/.test(value));
  const [useLinkedRange, setUseLinkedRange] = useState(isDate(from) && isDate(to) && from <= to);
  const dates = useLinkedRange && isDate(from) && isDate(to) ? { from, to } : rangeFor(range, now);
  const query = useStrategyPerformance(strategyId, environment, dates);

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center gap-3">
        <Segmented
          label="Money"
          value={environment}
          options={[
            { value: "live", label: "Real money" },
            { value: "paper", label: "Practice" },
          ]}
          onChange={setEnvironment}
        />
        <Segmented label="Period" value={useLinkedRange ? "linked" : range}
          options={useLinkedRange ? [...RANGES, { value: "linked", label: `${dates.from} to ${dates.to}` }] : RANGES}
          onChange={(value) => {
            if (value !== "linked") {
              setUseLinkedRange(false);
              setRange(value);
            }
          }}
        />
        <span className="flex-1" />
        <span className="text-xs text-dim">Closed trades only. Results are after charges unless a line says before.</span>
      </div>
      <PerformanceState query={query} environment={environment} />
    </div>
  );
}

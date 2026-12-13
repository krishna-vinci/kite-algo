"use client";

import { useId, useMemo, useState } from "react";

import { BellChart } from "@/features/market/components/bell-chart";
import { Body, Panel, SkeletonRows, Warnings } from "@/features/market/components/panel";
import { Segmented } from "@/features/market/components/segmented";
import { useReturns, useVolatility } from "@/features/market/hooks/use-market-queries";
import { whole, signed, percent, shortDate, moveClass, share } from "@/features/market/lib/format";
import { DEFAULT_WINDOWS, buildBell, fatTailText, parseCustomDays, windowLevels, type SigmaMode } from "@/features/market/lib/sigma";
import { Skeleton } from "@/components/ui/skeleton";
import type { SigmaLevels, VolatilityData } from "@/features/market/types";
import { cn } from "@/lib/utils";

type Horizon = "1" | "5" | "22" | "252" | "custom";

const HORIZONS = [
  { value: "1", label: "1D" },
  { value: "5", label: "1W" },
  { value: "22", label: "1M" },
  { value: "252", label: "1Y" },
  { value: "custom", label: "Custom" },
] as const;

const RETURN_PERIODS = ["1D", "1W", "1M", "3M", "1Y"] as const;

type SigmaPanelProps = Readonly<{
  indexName: string;
  mode: SigmaMode;
  onMode: (mode: SigmaMode) => void;
  /** Laptop tab: the chart sits left and the levels right, so the width is used. */
  wide?: boolean;
}>;

function LevelsTable({ levels, horizon }: Readonly<{ levels: SigmaLevels; horizon: string }>) {
  const row = (key: "1sd" | "2sd", name: string) => (
    <tr key={key}>
      <th scope="row" className="py-0.5 pr-3 text-left font-normal">
        {name}
      </th>
      <td className="py-0.5 pr-3 tabular-nums">
        {whole(levels[key].lower)} <span className="text-muted-foreground">({signed(levels[key].lower_points, 0)})</span>
      </td>
      <td className="py-0.5 tabular-nums">
        {whole(levels[key].upper)} <span className="text-muted-foreground">({signed(levels[key].upper_points, 0)})</span>
      </td>
    </tr>
  );
  return (
    <table className="w-full text-xs">
      <thead>
        <tr className="text-muted-foreground">
          <th scope="col" className="py-0.5 pr-3 text-left font-normal">
            {horizon}
          </th>
          <th scope="col" className="py-0.5 pr-3 text-left font-normal">
            Lower
          </th>
          <th scope="col" className="py-0.5 text-left font-normal">
            Upper
          </th>
        </tr>
      </thead>
      <tbody>
        {row("1sd", "±1σ")}
        {row("2sd", "±2σ")}
      </tbody>
    </table>
  );
}

function ReturnsRow({ indexName }: Readonly<{ indexName: string }>) {
  const returns = useReturns([indexName]);
  const values = returns.data?.[indexName];
  if (!values) return returns.isLoading ? <Skeleton className="h-4 w-3/4" /> : null;
  return (
    <p className="flex flex-wrap gap-x-3 text-xs text-muted-foreground">
      <span>Returns</span>
      {RETURN_PERIODS.map((period) => (
        <span key={period}>
          {period} <span className={cn("tabular-nums", moveClass(values[period]))}>{percent(values[period], 1)}</span>
        </span>
      ))}
    </p>
  );
}

function Content({
  vol,
  mode,
  horizon,
  days,
  wide,
}: Readonly<{ vol: VolatilityData; mode: SigmaMode; horizon: Horizon; days: number | null; wide: boolean }>) {
  const bell = useMemo(() => buildBell(vol, mode), [vol, mode]);
  const selected = mode === "hist" && days != null ? windowLevels(vol, days) : null;
  const implied = mode === "iv" ? vol.implied : undefined;
  const levels = implied?.levels ?? selected?.levels ?? null;
  const horizonLabel = implied
    ? `to ${shortDate(implied.expiry)} (${implied.days_to_expiry} d)`
    : horizon === "1"
      ? "1 day"
      : horizon === "252"
        ? "1 year"
        : `${days} days`;

  if (!bell) {
    return <p className="text-[13px] text-muted-foreground">Implied volatility is not available right now.</p>;
  }
  return (
    <div className={cn("flex min-h-0 flex-1 gap-2 overflow-y-auto", wide ? "flex-row gap-8" : "flex-col")}>
      <div className={cn(wide && "w-[46%] max-w-[520px] shrink-0")}>
        <BellChart
          bell={bell}
          levels={levels}
          horizonLabel={horizonLabel}
          label={`Distribution of daily moves with normal curve; today ${bell.todayRaw >= 0 ? "up" : "down"} ${Math.abs(bell.todayRaw).toFixed(2)} percent, ${bell.z == null ? "z-score not known" : `${Math.abs(bell.z).toFixed(1)} sigma ${bell.z >= 0 ? "above" : "below"} the mean`}`}
        />
      </div>
      <div className={cn("flex min-w-0 flex-col gap-2", wide && "max-w-[420px] flex-1")}>
        {levels ? <LevelsTable levels={levels} horizon={horizonLabel} /> : null}
        {mode === "hist" ? (
          <p className="text-xs text-muted-foreground">{fatTailText(vol.fluctuation)}</p>
        ) : implied ? (
          <p className="text-xs text-muted-foreground">
            ATM IV {share(implied.atm_iv * 100)} ({implied.iv_source === "india_vix" ? "India VIX" : "option chain"}), expiry {shortDate(implied.expiry)}
          </p>
        ) : null}
      </div>
    </div>
  );
}

export function SigmaPanel({ indexName, mode, onMode, wide = false }: SigmaPanelProps) {
  const [horizon, setHorizon] = useState<Horizon>("1");
  const [customText, setCustomText] = useState("30");
  const fieldId = useId();
  const parsed = parseCustomDays(customText);
  const custom = "days" in parsed ? parsed.days : null;
  const days = horizon === "custom" ? custom : Number(horizon);
  const windows = useMemo(() => (custom != null && horizon === "custom" ? [...DEFAULT_WINDOWS, custom] : DEFAULT_WINDOWS), [custom, horizon]);
  const vol = useVolatility(indexName, mode, windows);
  const waiting = vol.data !== undefined && vol.data.mode !== mode;
  const loading = waiting || (vol.data === undefined && vol.isLoading);

  return (
    <Panel
      title="σ levels"
      result={vol}
      quietBelowS={90}
      actions={
        <Segmented
          label="Sigma basis"
          value={mode}
          onChange={onMode}
          options={[
            { value: "hist", label: "Past moves", hint: "S" },
            { value: "iv", label: "Option IV" },
          ]}
        />
      }
    >
      {mode === "hist" ? (
        <div className="flex flex-wrap items-center gap-2">
          <Segmented label="Horizon" value={horizon} onChange={setHorizon} options={[...HORIZONS]} />
          {horizon === "custom" ? (
            <div className="flex flex-col">
              <label htmlFor={fieldId} className="sr-only">
                Custom window in days
              </label>
              <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <input
                  id={fieldId}
                  inputMode="numeric"
                  value={customText}
                  onChange={(event) => setCustomText(event.target.value)}
                  aria-invalid={custom == null}
                  aria-describedby={custom == null ? `${fieldId}-error` : undefined}
                  className="h-7 w-16 rounded-md border bg-transparent px-2 text-[13px] text-foreground tabular-nums"
                />
                days
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
      {horizon === "custom" && mode === "hist" && "error" in parsed ? (
        <p id={`${fieldId}-error`} className="text-xs text-loss" role="alert">
          {parsed.error}
        </p>
      ) : null}
      <Body result={vol} skeleton={<Skeleton className="h-40 w-full" />} className="flex min-h-0 flex-1 flex-col">
        {(data) =>
          loading ? (
            <SkeletonRows rows={6} />
          ) : (
            <Content vol={data} mode={mode} horizon={horizon} days={days} wide={wide} />
          )
        }
      </Body>
      <ReturnsRow indexName={indexName} />
      <Warnings warnings={vol.warnings.filter((w) => !w.startsWith("only "))} limit={1} />
    </Panel>
  );
}

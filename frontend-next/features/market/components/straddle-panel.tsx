"use client";

import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { Panel } from "@/features/market/components/panel";
import { StraddleChart } from "@/features/market/components/straddle-chart";
import { useCandles, useOptionsSnapshot } from "@/features/market/hooks/use-market-queries";
import { useNow } from "@/features/market/hooks/use-now";
import { useThemeName } from "@/features/market/hooks/use-theme-name";
import { VISIBLE_BARS, isIntraday } from "@/features/market/lib/candles";
import { pastClose } from "@/features/market/lib/market-hours";
import { istDay } from "@/features/market/lib/candles";
import { price, shortDate, whole } from "@/features/market/lib/format";
import type { IndexOption } from "@/features/market/lib/indices";
import { straddleChangePct, straddleSeries, type StraddlePoint } from "@/features/market/lib/straddle";
import type { ChartRange } from "@/features/market/types";
import { ApiClientError } from "@/lib/api/client";
import { fetchOptionChain, fetchOptionExpiries } from "@/lib/options/api";
import { Skeleton } from "@/components/ui/skeleton";

/** The at-the-money straddle for the nearest expiry: is premium expanding or being crushed. */
export function StraddlePanel({ index, interval }: Readonly<{ index: IndexOption; interval: ChartRange }>) {
  // A weekly option has only a few daily bars, so the panel stops at 1D.
  if (interval === "1M" || interval === "1Y") {
    return (
      <Panel title="Straddle" label={`${index.label} at-the-money straddle`} className="min-h-[60px] py-2">
        <p className="text-[13px] text-muted-foreground">Option chart shows 1m to 1D.</p>
      </Panel>
    );
  }
  return <StraddleBody index={index} interval={interval} />;
}

function StraddleBody({ index, interval }: Readonly<{ index: IndexOption; interval: ChartRange }>) {
  const theme = useThemeName();
  const snapshot = useOptionsSnapshot(index.key);
  const now = useNow();
  // On expiry day after the close the snapshot still names today's expiry: roll to the next one.
  const rolled = snapshot.data?.days_to_expiry === 0 && now != null && pastClose(now);
  const expiries = useQuery({
    queryKey: ["market", "straddle-expiries", index.key],
    queryFn: () => fetchOptionExpiries(index.key),
    enabled: rolled,
    staleTime: 10 * 60_000,
  });
  const today = now ? istDay(now) : "";
  const nextExpiry = rolled ? (expiries.data?.expiries.find((e) => e > today) ?? null) : null;
  const expiry = rolled ? nextExpiry : (snapshot.data?.expiry ?? null);
  const chain = useQuery({
    queryKey: ["market", "straddle-chain", index.key, expiry],
    queryFn: () => fetchOptionChain(index.key, expiry as string, 1),
    enabled: expiry != null,
    refetchInterval: 60_000,
    staleTime: 30_000,
    // The first call for an underlying with no option session answers 404 and starts the session (~5 s).
    retry: (count, error) => (error instanceof ApiClientError && error.status === 404 ? count < 4 : count < 1),
    retryDelay: 3_000,
  });
  const atm = chain.data?.atm_strike ?? (rolled ? null : (snapshot.data?.atm_strike ?? null));
  const row = atm != null ? ((chain.data?.chain ?? []).find((r) => r.strike === atm) ?? null) : null;
  const ceSymbol = row?.ce?.tsym ?? null;
  const peSymbol = row?.pe?.tsym ?? null;

  // One leg at a time (no shared limiter on Kite historical), and no faster than once a minute.
  const ce = useCandles(ceSymbol ? `NFO:${ceSymbol}` : "", interval, 60_000);
  const peWait = ce.data === undefined && !ce.error;
  const pe = useCandles(peSymbol && !peWait ? `NFO:${peSymbol}` : "", interval, 60_000);
  const points = useMemo(() => straddleSeries(ce.data ?? [], pe.data ?? []), [ce.data, pe.data]);
  const [hover, setHover] = useState<StraddlePoint | null>(null);
  const shown = hover ?? points.at(-1) ?? null;
  const change = straddleChangePct(points, interval === "1D");

  const ready = ceSymbol && peSymbol;
  const noContracts = chain.data != null && snapshot.data != null && !ready;
  const failed =
    snapshot.error || chain.error || expiries.error || (rolled && expiries.data != null && nextExpiry == null) || noContracts || (ready && (ce.error || pe.error) && points.length === 0);
  const loading = !failed && (!ready || (rolled && expiries.isLoading) || peWait || ce.isLoading || pe.isLoading);

  return (
    <Panel
      title="Straddle"
      label={`${index.label} at-the-money straddle`}
      result={ready ? ce : undefined}
      quietBelowS={90}
      actions={
        <>
          {atm != null && expiry ? (
            <span className="text-xs text-muted-foreground tabular-nums">
              {whole(atm)} · {shortDate(expiry)}
            </span>
          ) : null}
          {shown ? (
            <span className="flex flex-wrap items-baseline gap-x-3 text-xs tabular-nums" aria-live="off">
              <span className="font-medium text-foreground">
                {price(shown.straddle)}
                {change != null && !hover ? (
                  <span className={change >= 0 ? "text-gain" : "text-loss"}> {`${change >= 0 ? "+" : "−"}${Math.abs(change).toFixed(1)}% today`}</span>
                ) : null}
              </span>
              <span className="text-gain">CE {price(shown.ce)}</span>
              <span className="text-loss">PE {price(shown.pe)}</span>
            </span>
          ) : null}
        </>
      }
      className="min-h-[150px] gap-1.5 py-2"
    >
      {failed ? (
        <p className="text-[13px] text-muted-foreground" role="status">
          Option prices are not available right now.
        </p>
      ) : loading ? (
        <Skeleton className="min-h-[80px] flex-1" aria-busy="true" />
      ) : points.length === 0 ? (
        <p className="text-[13px] text-muted-foreground">No option candles on this interval yet.</p>
      ) : (
        <StraddleChart
          points={points}
          theme={theme}
          intraday={isIntraday(interval)}
          fitKey={`${ceSymbol}:${interval}`}
          visibleBars={VISIBLE_BARS[interval]}
          label={`${index.label} ${whole(atm ?? 0)} straddle, call and put premium`}
          onHover={setHover}
        />
      )}
    </Panel>
  );
}

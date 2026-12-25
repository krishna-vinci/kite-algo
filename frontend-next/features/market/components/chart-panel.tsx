"use client";

import { X } from "lucide-react";
import Link from "next/link";
import { useMemo, useState, type ReactNode } from "react";

import type { ChartLine } from "@/features/market/components/candle-chart";
import { LiveCandleChart } from "@/features/market/components/live-candle-chart";
import { indexKey, stockKey } from "@/features/live/keys";
import { Panel, Warnings } from "@/features/market/components/panel";
import { Segmented } from "@/features/market/components/segmented";
import { useCandles, useIndices, useVolatility } from "@/features/market/hooks/use-market-queries";
import { useNow } from "@/features/market/hooks/use-now";
import { useThemeName } from "@/features/market/hooks/use-theme-name";
import {
  INTERVALS,
  isIntraday,
  VISIBLE_BARS,
  barDate,
  intervalName,
  istDay,
  referenceDay,
  toChartBars,
  type ChartBar,
} from "@/features/market/lib/candles";
import { clock, price, shortDate, signed } from "@/features/market/lib/format";
import { INDEX_OPTIONS, indexOption } from "@/features/market/lib/indices";
import { DEFAULT_WINDOWS, dailySigma, levelsFor } from "@/features/market/lib/sigma";
import { sessionState } from "@/features/market/lib/market-hours";
import type { ChartRange, IndexKey } from "@/features/market/types";
import { Skeleton } from "@/components/ui/skeleton";
import { alertSeedHref } from "@/features/alerts/lib/authoring";
import { AskButton } from "@/features/assistant/components/ask-button";

type ChartPanelProps = Readonly<{
  index: IndexKey;
  interval: ChartRange;
  /** A stock picked on the treemap; its candles replace the index until Esc. */
  focusSymbol: string | null;
  onIndex: (key: IndexKey) => void;
  /** NIFTY and BANK NIFTY side by side. */
  pair: boolean;
  onPair: () => void;
  /** False when the page shows the controls once above a pair of charts. */
  controls?: boolean;
  /** The ATM straddle chart under each index chart. */
  straddle: boolean;
  onStraddle: (on: boolean) => void;
  /** Extra controls after the built-in ones (the pop-out link). */
  extra?: ReactNode;
  onInterval: (interval: ChartRange) => void;
  onClearFocus: () => void;
  /** The server's read of "closed today" (holiday), for the closed note. */
  holiday: boolean | null;
}>;

/** Short titles; the axis label shows the price. */
function levelLines(
  ref: { high: number; low: number; close: number; label: string } | null,
  fallbackClose: number | null,
  sigma: number | null,
  closeOnly: boolean,
): ChartLine[] {
  const lines: ChartLine[] = [];
  if (ref && !closeOnly) {
    lines.push(
      { price: ref.high, title: `${ref.label} H`, tone: "level" },
      { price: ref.low, title: `${ref.label} L`, tone: "level" },
    );
  }
  const close = ref?.close ?? fallbackClose;
  if (close != null) {
    lines.push({ price: close, title: `${ref?.label ?? "Prev"} C`, tone: "level", dashed: false });
    if (sigma != null && sigma > 0 && !closeOnly) {
      const levels = levelsFor(close, sigma);
      lines.push(
        { price: levels["1sd"].upper, title: "+1σ", tone: "sigma1" },
        { price: levels["1sd"].lower, title: "−1σ", tone: "sigma1" },
        { price: levels["2sd"].upper, title: "+2σ", tone: "sigma2" },
        { price: levels["2sd"].lower, title: "−2σ", tone: "sigma2" },
      );
    }
  }
  return lines;
}

type IndexChoice = IndexKey | "BOTH";

/** Index (one or both), candle interval and the straddle toggle. Shown once, above one chart or a pair. */
export function ChartControls({
  index,
  pair,
  onIndex,
  onPair,
  interval,
  onInterval,
  straddle,
  onStraddle,
}: Readonly<{
  index: IndexKey;
  pair: boolean;
  onIndex: (key: IndexKey) => void;
  onPair: () => void;
  interval: ChartRange;
  onInterval: (interval: ChartRange) => void;
  straddle: boolean;
  onStraddle: (on: boolean) => void;
}>) {
  return (
    <>
      <Segmented<IndexChoice>
        label="Index"
        value={pair ? "BOTH" : index}
        onChange={(choice) => (choice === "BOTH" ? onPair() : onIndex(choice))}
        options={[
          ...INDEX_OPTIONS.map((o) => ({ value: o.key as IndexChoice, label: o.label, hint: o.hotkey })),
          { value: "BOTH", label: "Both", hint: "3" },
        ]}
      />
      <Segmented
        label="Candle interval"
        value={interval}
        onChange={onInterval}
        options={INTERVALS.map((value) => ({ value, label: value }))}
      />
      <button
        type="button"
        aria-pressed={straddle}
        onClick={() => onStraddle(!straddle)}
        className={
          "inline-flex h-7 items-center gap-1.5 rounded-md border px-2.5 text-[13px] whitespace-nowrap " +
          (straddle ? "bg-card font-medium text-foreground" : "text-muted-foreground hover:text-foreground")
        }
      >
        Options
        <kbd aria-hidden className="font-sans text-[11px] text-dim">
          O
        </kbd>
      </button>
    </>
  );
}

export function ChartPanel({
  index,
  interval,
  focusSymbol,
  onIndex,
  pair,
  onPair,
  controls = true,
  straddle,
  onStraddle,
  extra = null,
  onInterval,
  onClearFocus,
  holiday,
}: ChartPanelProps) {
  const option = indexOption(index);
  const symbol = focusSymbol ?? option.name;
  const theme = useThemeName();
  const now = useNow();
  const [hover, setHover] = useState<ChartBar | null>(null);

  const candles = useCandles(symbol, interval);
  const daily = useCandles(symbol, "1D");
  const quote = useIndices([option.name]);
  // The 1-day sigma comes from the same call the sigma panel makes (windows 5 and 22).
  const volatility = useVolatility(option.name, "hist", DEFAULT_WINDOWS);

  const bars = useMemo(() => toChartBars(candles.data ?? []), [candles.data]);
  const last = bars.at(-1) ?? null;
  const shown = hover ?? last;

  const session = now ? sessionState(now, holiday) : null;
  const marketOpen = session?.open ?? false;
  const lines = useMemo(() => {
    const ref = daily.data && now ? referenceDay(daily.data, now, marketOpen) : null;
    const quoteClose = !focusSymbol ? (quote.data?.[0]?.prev_close ?? null) : null;
    const sigma = !focusSymbol && volatility.data ? dailySigma(volatility.data) : null;
    return levelLines(ref, quoteClose, sigma, interval === "1M" || interval === "1Y");
  }, [daily.data, now, marketOpen, focusSymbol, quote.data, volatility.data, interval]);

  const lastDate = last ? barDate(last) : null;
  const closedNote =
    session && !session.open && lastDate && now
      ? `Market closed, showing ${!isIntraday(interval) ? shortDate(lastDate) : `${istDay(lastDate) === istDay(now) ? "" : `${shortDate(lastDate)} `}${clock(lastDate)}`} close`
      : null;

  const title = focusSymbol ?? option.name;
  return (
    <Panel
      title={title}
      label="Chart"
      result={candles}
      quietBelowS={15}
      actions={
        <>
          <AskButton scope={focusSymbol ?? index} />
          <Link
            href={alertSeedHref({ instrument: focusSymbol ? stockKey(focusSymbol) : indexKey(option.name) })}
            aria-label={`New alert for ${title}`}
            className="inline-flex h-7 items-center rounded-md border px-2 text-[13px] text-muted-foreground hover:bg-secondary hover:text-foreground"
          >
            Alert
          </Link>
          {focusSymbol ? (
            <button
              type="button"
              onClick={onClearFocus}
              className="inline-flex h-7 items-center gap-1 rounded-md border px-2 text-[13px] text-muted-foreground hover:bg-secondary hover:text-foreground"
            >
              <X className="size-3.5" aria-hidden />
              Back to {option.label}
              <kbd className="font-sans text-[11px] text-dim">Esc</kbd>
            </button>
          ) : null}
          {controls ? (
            <ChartControls
              index={index}
              pair={pair && !focusSymbol}
              onIndex={onIndex}
              onPair={onPair}
              interval={interval}
              onInterval={onInterval}
              straddle={straddle}
              onStraddle={onStraddle}
            />
          ) : null}
          {extra}
        </>
      }
      className={straddle && !focusSymbol ? "min-h-[200px]" : "min-h-[320px]"}
    >
      <div className="@container flex min-h-5 items-baseline justify-between gap-x-4 text-xs whitespace-nowrap text-muted-foreground">
        <span className="min-w-0 truncate">{closedNote ?? (candles.error && !candles.data ? "" : `${intervalName(interval)} candles, IST`)}</span>
        {shown ? (
          <span className="shrink-0 tabular-nums" aria-live="off">
            <span className="@max-[30rem]:hidden">O {price(shown.open)} · H {price(shown.high)} · L {price(shown.low)} · </span>
            C {price(shown.close)}
            {shown.close - shown.open !== 0 ? ` (${signed(shown.close - shown.open)})` : ""}
          </span>
        ) : null}
      </div>
      {candles.data === undefined ? (
        candles.isLoading ? (
          <Skeleton className="min-h-[220px] flex-1 lg:min-h-[155px]" aria-busy="true" />
        ) : (
          <div className="flex flex-1 flex-wrap items-start gap-3 text-[13px] text-muted-foreground" role="status">
            <span>Candles are not available right now.</span>
            <button type="button" onClick={candles.refetch} className="rounded-md border px-2.5 py-1 font-medium text-foreground hover:bg-secondary">
              Retry
            </button>
          </div>
        )
      ) : bars.length === 0 ? (
        <p className="text-[13px] text-muted-foreground">No candles for {title} on this interval.</p>
      ) : (
        <LiveCandleChart
          liveKey={focusSymbol ? stockKey(focusSymbol) : indexKey(option.name)}
          range={interval}
          bars={bars}
          lines={lines}
          theme={theme}
          intraday={isIntraday(interval)}
          fitKey={`${symbol}:${interval}`}
          visibleBars={VISIBLE_BARS[interval]}
          label={`${title} ${intervalName(interval)} candles with ${interval === "1M" || interval === "1Y" ? "the last close" : `previous day high, low and close${focusSymbol ? "" : " and sigma bands"}`}`}
          onHover={setHover}
        />
      )}
      <Warnings warnings={candles.warnings} />
    </Panel>
  );
}

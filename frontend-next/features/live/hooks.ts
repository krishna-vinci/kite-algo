"use client";

import { useCallback, useEffect, useState, useSyncExternalStore } from "react";

import { useOptionalMarketStream } from "@/features/alerts/hooks/use-market-stream";
import type { AlertsMarketStream, MarketQuote } from "@/features/alerts/lib/market-stream";
import { DEFAULT_INSTRUMENT_LIMIT } from "@/features/live/keys";

/** A tick this recent means prices are flowing. Older, and the page falls back to polling. */
export const LIVE_TICK_MAX_AGE_MS = 15_000;
const CHECK_EVERY_MS = 2_000;

/**
 * Ticks older than this by their exchange timestamp are slower than polling (REST is about 8 s behind at worst),
 * so they are not used: the page keeps polling and says "Delayed". Raise it for a demo with `NEXT_PUBLIC_LIVE_MAX_TICK_LAG_MS`.
 */
export const MAX_TICK_LAG_MS = Number(process.env.NEXT_PUBLIC_LIVE_MAX_TICK_LAG_MS ?? 8_000);

function current(stream: AlertsMarketStream, key: string) {
  return stream.liveQuote(key, LIVE_TICK_MAX_AGE_MS, MAX_TICK_LAG_MS);
}

export function isFlowing(stream: AlertsMarketStream | null, keys?: string[]): boolean {
  if (!stream?.isLive()) return false;
  if (keys?.length) return keys.every((key) => current(stream, key) != null);
  return stream.registeredKeys().some((key) => current(stream, key) != null);
}

/**
 * True while the socket is open and ticks keep arriving. Polling pages ask this to slow down;
 * the top bar shows "Live" or "Delayed" from it. Re-renders only when the answer changes.
 */
export function useLiveOk(keys?: string[]): boolean {
  const stream = useOptionalMarketStream();
  const subscribe = useCallback(
    (notify: () => void) => {
      if (!stream) return () => undefined;
      const off = stream.subscribeStatus(notify);
      // A tick after a quiet spell turns the flag on at once; the timer turns it off when they stop.
      const offTicks = stream.subscribeTicks(notify);
      const timer = window.setInterval(notify, CHECK_EVERY_MS);
      return () => {
        off();
        offTicks();
        window.clearInterval(timer);
      };
    },
    [stream],
  );
  return useSyncExternalStore(subscribe, () => isFlowing(stream, keys), () => false);
}

/** What the server allows on this connection, once its welcome frame has arrived. */
export function useInstrumentLimit(): number {
  const stream = useOptionalMarketStream();
  const subscribe = useCallback((notify: () => void) => (stream ? stream.subscribeStatus(notify) : () => undefined), [stream]);
  return useSyncExternalStore(subscribe, () => stream?.getStatus().maxInstruments ?? DEFAULT_INSTRUMENT_LIMIT, () => DEFAULT_INSTRUMENT_LIMIT);
}

/**
 * The newest quote of one instrument, while the stream is flowing. Holds a subscription for as long
 * as the component is mounted (shared and counted, so duplicates cost nothing) and re-renders only
 * when THAT instrument ticks.
 */
export function useLiveQuote(key: string | null | undefined): MarketQuote | undefined {
  const stream = useOptionalMarketStream();
  const subscribe = useCallback(
    (notify: () => void) => {
      if (!stream || !key) return () => undefined;
      const release = stream.register(key);
      const off = stream.subscribeQuote(key, notify);
      const status = stream.subscribeStatus(notify);
      const timer = window.setInterval(notify, CHECK_EVERY_MS);
      return () => {
        off();
        status();
        window.clearInterval(timer);
        release();
      };
    },
    [stream, key],
  );
  return useSyncExternalStore(subscribe, () => (stream && key ? current(stream, key) : undefined), () => undefined);
}

/**
 * Newest prices of many instruments, collected and handed over at most every `everyMs`, so a busy
 * list (the treemap) renders a couple of times a second instead of once per tick.
 */
export function useLiveQuotes(keys: string[], enabled = true, everyMs = 500): ReadonlyMap<string, MarketQuote> {
  const stream = useOptionalMarketStream();
  const [map, setMap] = useState<ReadonlyMap<string, MarketQuote>>(EMPTY);
  const joined = keys.join("|");

  useEffect(() => {
    if (!stream || !enabled || !joined) return;
    const list = joined.split("|");
    const releases = list.map((key) => stream.register(key));
    const flush = () => {
      const next = new Map<string, MarketQuote>();
      for (const key of list) {
        const quote = current(stream, key);
        if (quote) next.set(key, quote);
      }
      setMap((prev) => prev.size === next.size && [...next].every(([k, q]) => prev.get(k) === q) ? prev : next);
    };
    const off = stream.subscribeStatus(flush);
    const initial = window.setTimeout(flush, 0);
    const timer = window.setInterval(flush, everyMs);
    return () => {
      off();
      releases.forEach((release) => release());
      window.clearTimeout(initial);
      window.clearInterval(timer);
    };
  }, [stream, enabled, joined, everyMs]);

  return enabled && joined && stream?.isLive() ? map : EMPTY;
}

const EMPTY: ReadonlyMap<string, MarketQuote> = new Map();

"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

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

export function isFlowing(stream: AlertsMarketStream | null): boolean {
  if (!stream || !stream.isLive()) return false;
  const silence = stream.tickSilenceMs();
  if (silence === null || silence >= LIVE_TICK_MAX_AGE_MS) return false;
  const lag = stream.tickLagMs();
  return lag === null || lag <= MAX_TICK_LAG_MS;
}

/**
 * True while the socket is open and ticks keep arriving. Polling pages ask this to slow down;
 * the top bar shows "Live" or "Delayed" from it. Re-renders only when the answer changes.
 */
export function useLiveOk(): boolean {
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
  return useSyncExternalStore(subscribe, () => isFlowing(stream), () => false);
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
      return () => {
        off();
        release();
      };
    },
    [stream, key],
  );
  const quote = useSyncExternalStore(subscribe, () => (stream && key ? stream.getQuote(key) : undefined), () => undefined);
  const flowing = useLiveOk();
  return flowing ? quote : undefined;
}

/**
 * Newest prices of many instruments, collected and handed over at most every `everyMs`, so a busy
 * list (the treemap) renders a couple of times a second instead of once per tick.
 */
export function useLiveQuotes(keys: string[], enabled = true, everyMs = 500): ReadonlyMap<string, MarketQuote> {
  const stream = useOptionalMarketStream();
  const flowing = useLiveOk();
  const [map, setMap] = useState<ReadonlyMap<string, MarketQuote>>(new Map());
  const pending = useRef(new Map<string, MarketQuote>());
  const timer = useRef<number | null>(null);
  const joined = keys.join("|");

  const flush = useCallback(() => {
    timer.current = null;
    if (pending.current.size === 0) return;
    const taken = pending.current;
    pending.current = new Map();
    setMap((current) => new Map([...current, ...taken]));
  }, []);

  useEffect(() => {
    if (!stream || !enabled || joined === "") return;
    const list = joined.split("|");
    const releases = list.map((key) => stream.register(key));
    const offs = list.map((key) =>
      stream.subscribeQuote(key, (quote) => {
        if (!quote) return;
        pending.current.set(key, quote);
        if (timer.current === null) timer.current = window.setTimeout(flush, everyMs);
      }),
    );
    // Whatever the stream already holds (a snapshot) shows without waiting for the next tick.
    for (const key of list) {
      const known = stream.getQuote(key);
      if (known) pending.current.set(key, known);
    }
    if (pending.current.size > 0 && timer.current === null) timer.current = window.setTimeout(flush, 50);
    return () => {
      offs.forEach((off) => off());
      releases.forEach((release) => release());
      if (timer.current !== null) window.clearTimeout(timer.current);
      timer.current = null;
    };
  }, [stream, enabled, joined, everyMs, flush]);

  return flowing && enabled ? map : EMPTY;
}

const EMPTY: ReadonlyMap<string, MarketQuote> = new Map();

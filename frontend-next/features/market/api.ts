import { apiFetch } from "@/lib/api/client";
import type {
  Candle,
  CalendarEvent,
  CandleInterval,
  GlobalQuote,
  IndexQuote,
  MarketEnvelope,
  MoversData,
  MoversPeriod,
  OptionsSnapshotData,
  ReturnsData,
  VolatilityData,
  ZerodhaFeed,
  ZerodhaItem,
} from "@/features/market/types";

const BASE = "/api/market";

function query(params: Record<string, string | number | undefined>) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export function fetchIndices(symbols: string[], signal?: AbortSignal) {
  return apiFetch<MarketEnvelope<IndexQuote[]>>(`${BASE}/indices${query({ symbols: symbols.join(",") })}`, { signal });
}

export function fetchCandles(
  params: { symbol: string; interval: CandleInterval; from?: string; to?: string },
  signal?: AbortSignal,
) {
  return apiFetch<MarketEnvelope<Candle[]>>(`${BASE}/candles${query(params)}`, { signal });
}

export function fetchMovers(index: string, period: MoversPeriod = "1D", signal?: AbortSignal) {
  return apiFetch<MarketEnvelope<MoversData>>(`${BASE}/movers${query({ index, period: period === "1D" ? undefined : period })}`, {
    signal,
  });
}

export function fetchVolatility(
  params: { symbol: string; mode: "hist" | "iv"; windows?: number[]; customDays?: number },
  signal?: AbortSignal,
) {
  return apiFetch<MarketEnvelope<VolatilityData>>(
    `${BASE}/volatility${query({
      symbol: params.symbol,
      mode: params.mode,
      windows: params.windows?.join(","),
      custom_days: params.customDays,
    })}`,
    { signal },
  );
}

export function fetchReturns(symbols: string[], signal?: AbortSignal) {
  return apiFetch<MarketEnvelope<ReturnsData>>(`${BASE}/returns${query({ symbols: symbols.join(",") })}`, { signal });
}

export function fetchOptionsSnapshot(underlying: string, signal?: AbortSignal) {
  return apiFetch<MarketEnvelope<OptionsSnapshotData>>(`${BASE}/options-snapshot${query({ underlying })}`, { signal });
}

export function fetchGlobal(signal?: AbortSignal) {
  return apiFetch<MarketEnvelope<GlobalQuote[]>>(`${BASE}/global`, { signal });
}

export function fetchCalendar(signal?: AbortSignal) {
  return apiFetch<MarketEnvelope<CalendarEvent[]>>(`${BASE}/calendar`, { signal });
}

export function fetchZerodha(feed: ZerodhaFeed, signal?: AbortSignal) {
  return apiFetch<MarketEnvelope<ZerodhaItem[]>>(`${BASE}/zerodha/${feed}`, { signal });
}

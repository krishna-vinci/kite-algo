/**
 * Typed wrappers over the option market-data API (`/api/options/*`,
 * `backend/options/api/market_router.py`). One function per endpoint used by
 * the Options page.
 */

import { ApiClientError, apiFetch } from "@/lib/api/client";
import type {
  OptionAnalyticValue,
  IvSmileResponse,
  OiProfile,
  OptionChain,
  OptionExpiries,
  OptionSession,
  ReadyMadeParams,
  ReadyMadePreview,
  StartOptionSessionsPayload,
  StartOptionSessionsResponse,
} from "@/lib/options/types";

const BASE = "/api/options";

export async function startOptionSessions(
  payload: StartOptionSessionsPayload,
): Promise<StartOptionSessionsResponse> {
  return apiFetch<StartOptionSessionsResponse>(`${BASE}/sessions`, {
    method: "POST",
    json: payload,
  });
}

/** Returns `null` when no session is active yet (404), so callers can start one. */
export async function fetchOptionSession(underlying: string): Promise<OptionSession | null> {
  try {
    return await apiFetch<OptionSession>(`${BASE}/underlyings/${encodeURIComponent(underlying)}/session`);
  } catch (error) {
    if (error instanceof ApiClientError && error.status === 404) return null;
    throw error;
  }
}

export async function fetchOptionExpiries(underlying: string): Promise<OptionExpiries> {
  return apiFetch<OptionExpiries>(`${BASE}/underlyings/${encodeURIComponent(underlying)}/expiries`);
}

export async function fetchOptionChain(underlying: string, expiry: string, window?: number): Promise<OptionChain> {
  const params = new URLSearchParams({ expiry });
  if (window != null) params.set("window", String(window));
  return apiFetch<OptionChain>(
    `${BASE}/underlyings/${encodeURIComponent(underlying)}/chain?${params.toString()}`,
  );
}

export async function fetchOptionPcr(underlying: string, expiry: string): Promise<OptionAnalyticValue> {
  const params = new URLSearchParams({ expiry });
  return apiFetch<OptionAnalyticValue>(
    `${BASE}/underlyings/${encodeURIComponent(underlying)}/analytics/pcr?${params.toString()}`,
  );
}

export async function fetchOptionMaxPain(underlying: string, expiry: string): Promise<OptionAnalyticValue> {
  const params = new URLSearchParams({ expiry });
  return apiFetch<OptionAnalyticValue>(
    `${BASE}/underlyings/${encodeURIComponent(underlying)}/analytics/max-pain?${params.toString()}`,
  );
}

export async function previewReadyMade(params: ReadyMadeParams, signal?: AbortSignal): Promise<ReadyMadePreview> {
  return apiFetch<ReadyMadePreview>(`${BASE}/ready-made/preview`, { method: "POST", json: params, signal });
}

export async function fetchOptionOiProfile(
  underlying: string,
  expiry: string,
  window?: number,
  signal?: AbortSignal,
): Promise<OiProfile> {
  const params = new URLSearchParams({ expiry });
  if (window != null) params.set("window", String(window));
  return apiFetch<OiProfile>(
    `${BASE}/underlyings/${encodeURIComponent(underlying)}/analytics/oi-profile?${params.toString()}`,
    { signal },
  );
}

/** One or two expiries; IVs are decimals. A 503 OPTION_CHAIN_UNAVAILABLE means there is no data to draw. */
export async function fetchOptionIvSmile(underlying: string, expiries: string[], signal?: AbortSignal): Promise<IvSmileResponse> {
  const params = new URLSearchParams({ expiries: expiries.join(",") });
  return apiFetch<IvSmileResponse>(
    `${BASE}/underlyings/${encodeURIComponent(underlying)}/analytics/iv-smile?${params.toString()}`,
    { signal },
  );
}

/** The structure names the server can build, in its own order. */
export async function fetchReadyMadeStructures(signal?: AbortSignal): Promise<string[]> {
  const body = await apiFetch<{ structures?: string[] }>(`${BASE}/ready-made/structures`, { signal });
  return Array.isArray(body.structures) ? body.structures : [];
}

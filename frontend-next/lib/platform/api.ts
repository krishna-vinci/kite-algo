/**
 * Typed wrappers over the platform-level live/paper control plane
 * (`/api/platform/*`). Mutations rely on `apiFetch` propagating the session
 * cookie; the server enforces same-origin on unsafe methods.
 */

import { ApiClientError, apiFetch } from "@/lib/api/client";
import type {
  AccountCloseAccepted,
  AccountClosePreview,
  AccountCloseStatus,
  KillSwitchStatus,
  OptionsSettings,
  OptionsSettingsPayload,
  PlatformLiveSettings,
  PlatformLiveSettingsPayload,
  PlatformStatus,
  TradingReadiness,
  WriteClaim,
  WriteClaimResolution,
} from "@/lib/platform/types";

const BASE = "/api/platform";

export async function fetchPlatformStatus(): Promise<PlatformStatus> {
  return apiFetch<PlatformStatus>(`${BASE}/status`);
}

export async function fetchPlatformLiveSettings(): Promise<PlatformLiveSettings> {
  return apiFetch<PlatformLiveSettings>(`${BASE}/live-settings`);
}

export async function updatePlatformLiveSettings(
  payload: PlatformLiveSettingsPayload,
): Promise<PlatformLiveSettings> {
  return apiFetch<PlatformLiveSettings>(`${BASE}/live-settings`, {
    method: "PUT",
    json: payload,
  });
}

export async function getOptionsSettings(): Promise<OptionsSettings> {
  return apiFetch<OptionsSettings>(`${BASE}/options-settings`);
}

export async function updateOptionsSettings(
  payload: OptionsSettingsPayload,
): Promise<OptionsSettings> {
  return apiFetch<OptionsSettings>(`${BASE}/options-settings`, {
    method: "PUT",
    json: payload,
  });
}

async function fetchIfPresent<T>(path: string, signal?: AbortSignal): Promise<T | null> {
  try {
    return await apiFetch<T>(path, { signal });
  } catch (error) {
    if (error instanceof ApiClientError && error.status === 404) return null;
    throw error;
  }
}

export function fetchTradingReadiness(signal?: AbortSignal) {
  return apiFetch<TradingReadiness>(`${BASE}/readiness`, { signal });
}

export function fetchAccountClosePreview() {
  return apiFetch<AccountClosePreview>(`${BASE}/account-close/preview`);
}

export function startAccountClose(payload: { confirm_token: string; reason: string }) {
  return apiFetch<AccountCloseAccepted>(`${BASE}/account-close`, { method: "POST", json: payload });
}

export function fetchActiveAccountClose(signal?: AbortSignal) {
  return fetchIfPresent<AccountCloseStatus>(`${BASE}/account-close/active`, signal);
}

export function fetchAccountClose(operationId: string, signal?: AbortSignal) {
  return apiFetch<AccountCloseStatus>(`${BASE}/account-close/${encodeURIComponent(operationId)}`, { signal });
}

export function fetchKillSwitch(signal?: AbortSignal) {
  return fetchIfPresent<KillSwitchStatus>(`${BASE}/kill-switch`, signal);
}

export function startKillSwitch(payload: { confirm: "FLATTEN ALL"; reason: string }) {
  return apiFetch<KillSwitchStatus>(`${BASE}/kill-switch`, { method: "POST", json: payload });
}

export function fetchWriteClaims(signal?: AbortSignal) {
  return apiFetch<{ claims: WriteClaim[] }>(`${BASE}/write-claims`, { signal });
}

export function resolveWriteClaim(claimId: string, payload: WriteClaimResolution) {
  return apiFetch<WriteClaim>(`${BASE}/write-claims/${encodeURIComponent(claimId)}/resolve`, {
    method: "POST",
    json: payload,
  });
}

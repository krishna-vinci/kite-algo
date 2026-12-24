import type { RuntimeStatus } from "@/lib/runtime-status";
import { apiFetch } from "@/lib/api/client";

type SessionStatusResponse = {
  app?: { authenticated?: boolean };
  broker?: {
    connected?: boolean;
    status?: string;
    mode?: "system";
    last_login?: {
      last_success_at?: string | null;
      last_failure_at?: string | null;
      last_error?: string | null;
    };
    scheduler?: { next_run?: string | null };
  };
  runtime?: {
    websocket?: { status?: string };
    paper_runtime?: { available?: boolean };
  };
};

export function normalizeRuntimeStatus(response: SessionStatusResponse): RuntimeStatus {
  const brokerStatus = String(response?.broker?.status ?? "unknown").toLowerCase();
  const websocketStatus = String(response?.runtime?.websocket?.status ?? "unknown").toLowerCase();
  return {
    brokerConnected: Boolean(response?.broker?.connected),
    brokerStatus: brokerStatus as RuntimeStatus["brokerStatus"],
    brokerMode: response?.broker?.mode ?? "system",
    brokerLastSuccessAt: response?.broker?.last_login?.last_success_at ?? null,
    brokerLastFailureAt: response?.broker?.last_login?.last_failure_at ?? null,
    brokerLastError: response?.broker?.last_login?.last_error ?? null,
    brokerNextRefreshAt: response?.broker?.scheduler?.next_run ?? null,
    websocketStatus,
    paperAvailable: Boolean(response?.runtime?.paper_runtime?.available),
    appAuthenticated: Boolean(response?.app?.authenticated),
  };
}

export async function fetchTradingRuntimeStatus(): Promise<RuntimeStatus> {
  const response = await apiFetch<SessionStatusResponse>("/api/auth/session-status");
  return normalizeRuntimeStatus(response);
}

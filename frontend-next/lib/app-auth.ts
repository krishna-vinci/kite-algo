import { ApiClientError, apiFetch } from "@/lib/api/client";

type SignedIn = { user?: { username: string; role: string } };

/** Matches the server's minimum. */
export const MIN_PASSWORD_LENGTH = 12;

export async function loginApp(payload: { username: string; password: string }): Promise<SignedIn> {
  return apiFetch("/api/auth/login", {
    method: "POST",
    json: payload,
  });
}

export async function fetchSetupStatus(): Promise<{ setup_required: false } | { setup_required: true; username: string }> {
  return apiFetch("/api/auth/setup-status");
}

export async function setupAdmin(payload: { code: string; password: string }): Promise<SignedIn> {
  return apiFetch("/api/auth/setup", { method: "POST", json: payload });
}

export async function changeAdminPassword(payload: { current_password: string; new_password: string }): Promise<SignedIn> {
  return apiFetch("/api/auth/password", { method: "POST", json: payload });
}

/** The server's plain-language reason, when it gave one. */
export function authErrorMessage(error: unknown, fallback: string) {
  if (error instanceof ApiClientError && error.body && typeof error.body === "object" && "detail" in error.body) {
    const { detail } = error.body as { detail?: unknown };
    if (typeof detail === "string") return detail;
  }
  return fallback;
}

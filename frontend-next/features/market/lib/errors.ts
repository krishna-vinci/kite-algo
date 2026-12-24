import { ApiClientError } from "@/lib/api/client";

/** One plain line for a failed market read. */
export function marketErrorText(error: unknown): string {
  if (error instanceof ApiClientError) {
    const body = error.body as { code?: string; source?: string; detail?: unknown } | null;
    if (error.status === 503 || body?.code === "MARKET_SOURCE_UNAVAILABLE") {
      const source = body?.source === "kite" ? "Kite" : body?.source === "yfinance" ? "Yahoo Finance" : body?.source === "biquote" ? "the calendar feed" : "The data source";
      return `${source} is not answering right now.`;
    }
    if (error.status === 422 && typeof body?.detail === "string") return body.detail;
    if (error.status === 401) return "You are signed out. Sign in again.";
  }
  return "Could not load this. Check the connection.";
}

/** A 422 is bad input (shown by the field), not a source outage. */
export function isInputError(error: unknown): boolean {
  return error instanceof ApiClientError && error.status === 422;
}

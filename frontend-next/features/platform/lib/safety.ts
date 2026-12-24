import { refusalSentence } from "@/features/strategies/lib/request-text";
import { ApiClientError } from "@/lib/api/client";
import type { AccountClosePreview, AccountClosePreviewRow, WriteClaim } from "@/lib/platform/types";

export const NO_CONFIRMATION = "Nothing is confirmed. Check Kite.";

function errorDetail(error: unknown) {
  if (error instanceof ApiClientError && error.body && typeof error.body === "object" && "detail" in error.body) {
    return error.body.detail;
  }
}

export function previewReplacement(error: unknown): AccountClosePreview | undefined {
  const detail = errorDetail(error);
  if (
    error instanceof ApiClientError && error.status === 409 &&
    detail && typeof detail === "object" && "code" in detail && detail.code === "ACCOUNT_CLOSE_PREVIEW_CHANGED" &&
    "preview" in detail
  ) {
    return detail.preview as AccountClosePreview;
  }
}

export function safetyRefusal(code: string) {
  return refusalSentence(code);
}

export function safetyRequestError(error: unknown) {
  const detail = errorDetail(error);
  const code = typeof detail === "string" ? detail : (
    detail && typeof detail === "object" ? ("code" in detail ? detail.code : (
      "rejection_reason" in detail ? detail.rejection_reason : undefined
    )) : undefined
  );
  return typeof code === "string" ? `${safetyRefusal(code)} ${NO_CONFIRMATION}` : NO_CONFIRMATION;
}

const previewReasons: Record<string, string> = {
  EXCHANGE_NOT_SUPPORTED: "Leave this position alone. Check it in Kite.",
  CNC_NEGATIVE_IS_HOLDING_SALE: "Leave this holding sale alone.",
  HOLDINGS_NOT_TOUCHED: "Leave holdings alone.",
  INSTRUMENT_METADATA_MISSING: "Needs your attention. The instrument or lot size could not be verified.",
  UNKNOWN_ORDER_STATUS: "Needs your attention. Kite returned an unknown order status.",
  STRATEGY_BOOK_UNAVAILABLE: "Needs your attention. The app could not verify the strategy’s position.",
};

export function previewAction(row: AccountClosePreviewRow) {
  if (row.state !== "open") return previewReasons[row.code] ?? "Needs your attention in Kite.";
  const quantity = Math.abs(row.quantity_at_start);
  const trade = row.quantity_at_start < 0 ? "Buy back" : "Sell";
  const phase = ({ 1: "short option", 2: "futures and shares", 3: "long option" })[row.phase];
  return phase ? `${trade} ${quantity} · ${phase}` : `${trade} ${quantity}`;
}

export function canResolveClaim(claim: WriteClaim) {
  return claim.state === "unknown" || claim.reconcile_reason === "AUTOSLICE_SHORT";
}

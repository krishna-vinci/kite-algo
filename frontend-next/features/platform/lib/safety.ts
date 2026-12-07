import { ApiClientError } from "@/lib/api/client";
import type { AccountClosePreview, AccountClosePreviewRow, WriteClaim } from "@/lib/platform/types";

export const NO_CONFIRMATION = "Nothing is confirmed. Check Kite.";

const refusalCopy: Record<string, string> = {
  ACCOUNT_CLOSE_CONFIRMATION_IN_PROGRESS: "An account close is already being confirmed.",
  ACCOUNT_CLOSE_PREVIEW_UNAVAILABLE: "The app could not read the positions and orders for this review.",
  ACCOUNT_CLOSE_REASON_REQUIRED: "Enter a reason of up to 1,000 characters.",
  ACCOUNT_CLOSE_UNAVAILABLE: "Account close is currently unavailable.",
  ACCOUNT_NOT_RECONCILED: "The app could not verify the original Kite account.",
  ACCOUNT_CLOSE_LINK_UNREADABLE: "The app could not read the account close linked to the kill switch.",
  ACCOUNT_CLOSE_ATTEMPT_LIMIT: "The kill switch reached its limit of three account close attempts.",
  AUTOSLICE_CHILDREN_UNVERIFIED: "Kite did not confirm that all the smaller orders are finished and accounted for.",
  AUTOSLICE_SHORT_REQUIRED: "The app could not verify that Kite accepted only part of the split order.",
  BROKER_ORDER_BOOK_UNAVAILABLE: "The app could not read the latest orders in Kite.",
  KILL_SWITCH_CONFIRM_REQUIRED: "Type FLATTEN ALL exactly as shown.",
  KILL_SWITCH_START_IN_PROGRESS: "The kill switch is already starting.",
  LIVE_LANES_NOT_CLOSED: "The app could not confirm that new live trades were turned off.",
  UNKNOWN_WRITE_CLAIM_REQUIRED: "This order no longer has an unknown result.",
  WRITE_CLAIM_CHANGED: "The order record changed. Refresh the list and check Kite again.",
  WRITE_CLAIM_HAS_BROKER_EVIDENCE: "There is evidence that Kite received this order. The app kept the lock.",
  "Write claim not found": "This order record could not be found.",
  "Reason and evidence are required": "Enter both a reason and evidence.",
  "Outcome, reason and evidence are required": "Choose what you found in Kite and enter both a reason and evidence.",
};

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
  return refusalCopy[code] ?? "The app could not finish this request.";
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

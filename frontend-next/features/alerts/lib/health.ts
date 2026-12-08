/**
 * Health vocabulary for the workflow detail page.
 *
 * `stale_reason` is a language, not a flag: each value implies a different
 * operator action (handoff §8). Collapsing it into "stale" would erase the
 * difference between a setup mistake, a quiet market, and a deliberate reset.
 */

import type { AlertsRuntimeHealth } from "@/features/alerts/types";

export type StaleReasonView = {
  label: string;
  detail: string;
  /** What the operator should actually do about it. */
  action: string;
};

const STALE_REASONS: Record<string, StaleReasonView> = {
  no_accepted_tick: {
    label: "never received data",
    detail: "Nothing has ever been checked for this alert.",
    action: "Check that it is activated and wired to an instrument that trades.",
  },
  tick_age_exceeded: {
    label: "feed has gone quiet",
    detail: "It was being checked, and the price feed has since stopped.",
    action: "This is a data problem, not a rule problem. Expect no signals until data resumes.",
  },
  continuity_invalidated: {
    label: "crossing state was reset",
    detail:
      "A silence was detected and the crossing state was deliberately invalidated so a recovery tick cannot fabricate a crossing.",
    action: "Not a bug. The alert needs a fresh crossing before it can fire again.",
  },
  not_an_ltp_subscription: {
    label: "candle clock",
    detail: "This alert is checked on completed candles, so it has no price age.",
    action: "Nothing. Candle freshness works differently and no price age is reported.",
  },
};

export function describeStaleReason(reason: string | null | undefined): StaleReasonView | null {
  if (!reason) return null;
  return (
    STALE_REASONS[reason] ?? {
      label: reason,
      detail: "The backend reported a stale reason this UI does not have copy for.",
      action: "Read the value as-is rather than assuming it means something else.",
    }
  );
}

/**
 * Runtime facts (quarantine, failure counts, task liveness) live in the
 * evaluation worker's memory, a different container from the API. When the
 * health file is unreadable they are UNKNOWN — and "0 quarantined" would tell
 * the operator the opposite of the truth, so presence is checked explicitly.
 */
export type RuntimeAvailability =
  | { kind: "available"; quarantined: number; failedSubscriptions: number; tasks: Record<string, unknown> }
  | { kind: "unknown"; reason: string; note: string };

export function readRuntimeAvailability(runtime: AlertsRuntimeHealth | undefined): RuntimeAvailability {
  if (!runtime || runtime.available !== true) {
    return {
      kind: "unknown",
      reason: runtime?.reason ?? "not_reported",
      note:
        (typeof runtime?.note === "string" && runtime.note) ||
        "The app could not read the alert checker's health, so the number of stopped or failed alerts is not known. It is not zero.",
    };
  }
  const quarantined = runtime.quarantined ? Object.keys(runtime.quarantined).length : 0;
  const failedSubscriptions = runtime.subscription_failures
    ? Object.keys(runtime.subscription_failures).length
    : 0;
  return {
    kind: "available",
    quarantined,
    failedSubscriptions,
    tasks: (runtime.tasks as Record<string, unknown>) ?? {},
  };
}

/**
 * Durable suppression reasons, in plain language.
 *
 * These counts are PERSISTED (in the same transaction that skipped the event),
 * so they are available without the worker health file — unlike the runtime
 * counters, which are in-memory and reported as unknown when unreachable.
 */
const SUPPRESSION_REASONS: Record<string, string> = {
  session_cap: "limit of messages for the session reached",
  cooldown: "too soon after the last message",
  already_fired: "already sent (once only)",
  storm_budget: "too many messages or still warming up",
  feed_gap: "the price feed had a gap",
  stale_bar: "an old candle was ignored",
  warmup: "not enough history yet",
  duplicate_occurrence: "already sent for this time",
  not_owner: "another checker is already handling it",
  lease_lost: "this checker lost its turn",
  ltp_gap: "prices stopped arriving for a while",
  candle_correction: "a corrected candle was dealt with",
};

export function describeSuppression(reason: string): string {
  return SUPPRESSION_REASONS[reason] ?? reason;
}

/** Delivery status copy. Provider acceptance is NOT human receipt. */
export function deliveryStatusLabel(status: string): { label: string; tone: "positive" | "warning" | "danger" | "neutral" } {
  switch (status) {
    case "delivered":
      return { label: "sent", tone: "positive" };
    case "pending":
      return { label: "pending", tone: "neutral" };
    case "failed":
      return { label: "failed", tone: "danger" };
    case "dropped":
      return { label: "dropped", tone: "danger" };
    default:
      return { label: status, tone: "neutral" };
  }
}

import { newIdempotencyKey as sharedIdempotencyKey } from "@/lib/ids";

/**
 * Presentation helpers for the hosted-strategy operator surface.
 *
 * These encode the product semantics verbatim so the UI cannot quietly soften
 * them: a Run-now success means *queued*, an unknown cleanup is *not* confirmed
 * stopped, and provider acceptance is not proof of receipt.
 */

import { ApiClientError } from "@/lib/api/client";
import type { FlattenManifestItem } from "@/lib/hosted-strategies/types";

export const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "Queued",
  starting: "Starting",
  running: "Running",
  fencing: "Stopping",
  recovery_required: "Held, needs clearing",
  stopped: "Finished",
  failed: "Failed",
  hung: "Not responding",
};

export function jobStatusLabel(status: string | null | undefined): string {
  const key = String(status ?? "").trim();
  return JOB_STATUS_LABELS[key] ?? (key ? key : "Unknown");
}

/**
 * Audit outcomes for an attempt's block. ``continuation`` is the server-side
 * automatic handover of a finished FINITE evaluation that deliberately left a
 * held book: it is NOT a manual reconciliation and it is NOT a flatness claim.
 */
export const BLOCK_OUTCOME_LABELS: Record<string, string> = {
  reconciled: "Cleared by you",
  blocked: "Still held",
  continuation: "Cleared by itself, kept what it bought",
};

export function blockOutcomeLabel(outcome: string | null | undefined): string {
  const key = String(outcome ?? "").trim();
  return BLOCK_OUTCOME_LABELS[key] ?? (key ? key : "Unknown");
}

export const STOP_STATE_LABELS: Record<string, string> = {
  none: "No stop requested",
  requested: "Stop requested before it started",
  stopping: "Stopping",
  confirmed: "Stopped",
  cleanup_unresolved: "Stop requested, but the app could not confirm it ended",
};

export function stopStateLabel(state: string | null | undefined, launched = true): string {
  const key = String(state ?? "").trim();
  // A never-launched attempt has no child process, so "process cleanup
  // confirmed" would overstate what actually happened.
  if (key === "confirmed" && !launched) return "Stopped before launch";
  return STOP_STATE_LABELS[key] ?? (key ? key : "Unknown");
}

export function runNowMessage(idempotent: boolean): string {
  return idempotent
    ? "Queued — this retry replayed the original launch (no new job)."
    : "Queued. The process has not started yet.";
}

export type ErrorLike = { detail?: unknown; body?: unknown; message?: string };

/**
 * Operator-facing copy for the machine-readable codes the hosted API returns.
 * The raw code is always kept alongside the copy so support and docs still line
 * up with the server.
 */
const ERROR_COPY: Record<string, string> = {
  STRATEGY_BLOCKED:
    "This strategy already has an active or unreconciled attempt. A healthy finite run clears itself automatically; anything else must be stopped and reconciled before another attempt.",
  STRATEGY_DISABLED: "This strategy is disabled. Enable it before running an attempt.",
  REPLACEMENT_CONFLICT: "This launch request conflicts with an existing job for this strategy.",
  IDEMPOTENCY_CONFLICT:
    "This idempotency key was already used with different launch inputs. Use “New key” for a new launch.",
  STOP_RACE_LOST: "The attempt changed state before the stop was applied. Reload and try again.",
  STALE_ATTEMPT: "This stop targeted a superseded attempt. Reload and stop the current attempt.",
  STALE_LEASE_EPOCH: "The attempt's lease moved on. Reload before stopping.",
  EVIDENCE_CHANGED:
    "The settlement evidence changed between inspection and commit, so nothing was unblocked. Re-inspect.",
  RECONCILE_RACE_LOST: "Another reconciliation won the race; nothing further was unblocked.",
  EXECUTION_QUIESCENCE_UNVERIFIED:
    "Execution quiescence is unverified, so trading-capable reconciliation stays blocked.",
  HOSTED_JOB_ACTIVE: "The attempt is still active; stop it before reconciling.",
  HOSTED_ATTEMPT_FENCED: "The attempt is already fenced; replacement stays blocked until reconciliation.",
  // Phase 2: governed authorization and dispatch refusals.
  GRANT_REQUIRED:
    "Automatic trading needs an active authorization for this exact version, account and environment. Issue one, or switch to review-first.",
  GRANT_REVOKED: "This authorization was revoked, so automatic trading stopped. Issue a new one to resume.",
  GRANT_SUPERSEDED: "A newer authorization replaced this one. The refusal names the grant that replaced it.",
  GRANT_EXPIRED: "This authorization expired. Issue a new one to resume automatic trading.",
  GRANT_VERSION_MISMATCH: "The authorization is bound to a different version of this strategy.",
  GRANT_SOURCE_CHANGED: "The strategy's source changed after the authorization was issued.",
  GRANT_POLICY_CHANGED:
    "The recorded limits or run protection changed, so the authorization no longer applies. Review the limits and issue a new authorization.",
  GRANT_ACCOUNT_MISMATCH: "The authorization was issued for a different account.",
  AUTHORIZATION_MODE_NOT_AUTONOMOUS:
    "This strategy is set to review trades first, so an automatic request cannot dispatch.",
  POLICY_CHANGED: "The admission limits changed after the request was recorded.",
  ADMISSION_REFUSED: "The plan was refused by the strategy's own admission limits.",
  PLAN_ALREADY_EXECUTED: "This plan was already executed once; it will not be dispatched again.",
  OWNER_REJECTED: "You rejected this request.",
  DISPATCH_OUTCOME_UNKNOWN:
    "The platform could not prove whether the broker received this request. It stays unresolved and is not retried automatically.",
  ORDER_REJECTED: "The broker rejected the order.",
  NO_OP: "No order was needed for this plan.",
  TRANSPORT_UNCERTAIN:
    "The connection to the broker failed mid-request. The outcome is unknown and is not retried automatically.",
  EXECUTION_OUTCOME_UNKNOWN: "The execution outcome is unknown; nothing further was sent.",
  HOSTED_ATTEMPT_STOPPED: "The attempt was stopped before this request could dispatch.",
  HOSTED_ATTEMPT_REPLACED: "A newer attempt superseded the one that made this request.",
  HOSTED_ATTEMPT_UNKNOWN: "The attempt that made this request is no longer known to the platform.",
  HOSTED_LEASE_EXPIRED: "The attempt's lease expired before this request could dispatch.",
  HOSTED_RAW_MUTATION_FORBIDDEN:
    "Hosted strategies place orders through a proposal and an execution request, not by sending raw orders.",
  HOSTED_OWNER_POLICY_MUTATION_FORBIDDEN:
    "Limits belong to you: the strategy cannot change the allocation or risk policy.",
  TARGET_KIND_UNKNOWN: "The proposal used a plan type this deployment does not support.",
  INSTRUMENT_UNRESOLVED:
    "The instrument in the proposal could not be matched to the current instrument catalogue.",
  PAYLOAD_INVALID: "The proposal payload was missing or malformed.",
  AUTHORITY_MISMATCH:
    "The proposal's strategy or account did not match this run's own binding, so it was refused.",
  // B2.6a: owner-facing option-run refusals.
  OPTION_STRUCTURE_ALREADY_OPEN:
    "This strategy already owns an open option structure; a new entry is refused until it resolves.",
  OPTION_STRUCTURE_UNRESOLVED:
    "This strategy's option run is not provably finished, so a new entry is refused until it resolves.",
  OPTION_ADJUSTMENT_STALE_BASIS:
    "This adjustment was computed against a basis that is no longer current. Re-check the run and retry.",
  OPTION_ADJUSTMENT_WOULD_UNHEDGE:
    "This adjustment would leave a short leg without its hedge, so it was refused.",
  OPTION_ADJUSTMENT_PROTECTION_ACTIVE:
    "An active protective order owns this run's risk right now, so the adjustment was refused.",
  OPTION_RUN_ADJUST_IN_FLIGHT: "An adjustment is still in flight for this run, so this request was refused.",
  OPTION_PROTECTIVE_EXIT_UNRESOLVED: "A protective exit for this run has not resolved yet.",
  OPTION_RUN_REPAIR_AMBIGUOUS:
    "The platform cannot explain this run's own holdings well enough to repair it automatically; it needs manual review.",
  OPTION_RUN_REPAIR_EVIDENCE_CHANGED:
    "This run's evidence changed since this repair was assessed. Re-check before repairing.",
  OPTION_RUN_REPAIR_LIVE_UNSUPPORTED: "A live residual close has no governed submission path yet.",
  OPTION_RUN_NOT_REPAIRABLE: "This run's status is not one the repair path covers.",
  OPTION_RUN_REPAIR_ACTION_MISMATCH: "That repair action is not supported for this run.",
  OPTION_RUN_REPAIR_STATE_CHANGED:
    "This run's state changed before the repair could commit. Re-check before repairing.",
  OPTION_RUN_REPAIR_AUDIT_UNAVAILABLE: "This run has no hosted job to record the repair against.",
  // B2.6b: owner-facing safe actions (cancel pending work, exit, flatten,
  // dead-submission disposition).
  CANCEL_EVIDENCE_CHANGED:
    "This pending-work preview changed since it was read. Refresh the preview before cancelling.",
  CANCEL_ORDER_NOT_OWNED:
    "This order could not be proven to belong to this strategy, account and environment, so it was refused.",
  CANCEL_PROTECTIVE_ORDER_FORBIDDEN:
    "This is protective (hedge) work. This action never cancels protective orders.",
  CANCEL_REDUCTION_FORBIDDEN:
    "This is exit, reduction, adjust, roll or square-off work. This action never cancels risk-reducing work.",
  OPTION_RUN_STATE_CHANGED: "This run's state changed before the request could commit. Re-check before retrying.",
  OPTION_RUN_EVIDENCE_AMBIGUOUS:
    "The platform cannot read this run's own fills well enough to act automatically; it needs manual review.",
  DEAD_SUBMISSION_EVIDENCE_UNAVAILABLE:
    "The platform has no readable evidence for this step yet, so no disposition can be recorded.",
  DEAD_SUBMISSION_EVIDENCE_CHANGED:
    "This step's evidence changed since it was read. Re-check before resolving it.",
  DEAD_SUBMISSION_OPEN_REMAINDER: "This step still has an open remainder, so it is not a dead submission yet.",
  DEAD_SUBMISSION_PROTECTIVE_FORBIDDEN:
    "This is staged protective exit work; it resolves through the protective exit, not this disposition.",
  FLATTEN_EVALUATION_ACTIVE: "An active evaluation could not be proven stopped, so flatten was refused.",
  FLATTEN_LIVE_NONOPTION_UNSUPPORTED:
    "This earlier attempt could not close live shares or futures. A new Flatten can close them.",
  DEAD_SUBMISSION_UNRESOLVED:
    "This strategy has unanswered submissions that must be resolved before flatten can proceed. Resolve each listed step, then resume.",
  FLATTEN_OPERATION_NONE: "No flatten operation has been started for this strategy yet.",
  FLATTEN_PLAN_INCREASES_EXPOSURE:
    "A candidate reduction plan would increase exposure instead of reducing it, so it was refused.",
  FLATTEN_REDUCTION_RUN_UNBOUND:
    "This reduction could not be bound to a governed run, so it was refused.",
  FLATTEN_REDUCTION_PLAN_REFUSED:
    "The governed reduction plan was refused by the platform's own admission checks.",
  FLATTEN_REDUCTION_INSTRUMENT_UNKNOWN:
    "This instrument could not be matched to the current instrument catalogue, so its reduction was refused.",
  FLATTEN_REDUCTION_PIPELINE_UNAVAILABLE:
    "The governed reduction pipeline is unavailable right now, so this position could not be closed.",
  FLATTEN_UNATTRIBUTED_EXPOSURE:
    "Exposure exists that could not be attributed to this strategy with proof, so flatten cannot certify it is done.",
  FLATTEN_OPTION_RUN_COVERAGE_UNKNOWN:
    "The platform could not prove it read every option run for this strategy, so flatten cannot certify option risk is flat.",
  OPTION_OWNER_EXIT_LIVE_UNAVAILABLE:
    "Live discretionary exit has no available execution boundary right now, so this stays refused rather than guessing.",
  OPTION_RUN_EXIT_EVIDENCE_CHANGED:
    "The run changed since this exit plan was shown. Refresh to see the current close plan.",
  OPTION_RUN_EXIT_NOT_APPLICABLE:
    "This run is not in a state that an owner exit can act on.",
  OPTION_EXIT_BEFORE_ENTRY:
    "This structure has not been entered yet, so there is nothing to exit.",
};

function withCopy(code: string): string {
  const copy = ERROR_COPY[code];
  return copy ? `${copy} (${code})` : code;
}

/**
 * Operator copy for one machine-readable code. The raw code is kept alongside
 * the sentence so support and the server agree on what was refused.
 */
export function withRefusalCopy(code: string | null | undefined): string {
  const key = String(code ?? "").trim();
  return key ? withCopy(key) : "";
}

const PLAIN_REFUSALS: Record<string, string> = {
  MARGIN_UNAVAILABLE: "Kite showed no usable cash for it.",
  MARGIN_INSUFFICIENT: "There was not enough cash in the account.",
  ALLOCATION_EXCEEDED: "It needed more money than you allow this strategy to use.",
  INSTRUMENT_NOTIONAL_EXCEEDED: "It was more than you allow in one share.",
  GROSS_NOTIONAL_EXCEEDED: "It was more than you allow in all its positions together.",
  MAX_OPEN_INSTRUMENTS_EXCEEDED: "It would hold more shares at once than you allow.",
  ORDER_RATE_EXCEEDED: "It had already opened as many new trades as you allow in that time.",
  DAILY_LOSS_BUDGET_EXCEEDED: "The strategy had reached its loss limit for the day.",
  ACCOUNT_DAILY_LOSS_CAP_REACHED: "Your account had reached its loss limit for the day.",
  ADMISSION_POLICY_MISSING: "No limits are set for this strategy.",
  ADMISSION_REFUSED: "It was outside the limits you set.",
  MARKET_CLOSED: "The market was closed.",
  REFERENCE_PRICE_UNAVAILABLE: "There was no live price to size the order with.",
  LIVE_APPROVAL_INVALID: "What you hold changed after the approval, so it no longer fits.",
  APPROVAL_EXPIRED: "The approval came too late.",
  LIVE_ENTRY_NOT_READY: "A safety check was failing, so buying was blocked.",
  LIVE_LANE_NOT_ENABLED: "Real-money trading of this kind is switched off in Settings.",
  LIVE_DISABLED: "Real-money trading is switched off.",
  LIVE_ORDER_REJECTED: "Kite rejected the order.",
  ORDER_REJECTED: "Kite rejected the order.",
};

/** One plain sentence for a refusal. The code stays visible for support. */
export function refusalSentence(code: string | null | undefined): string {
  const key = String(code ?? "").trim();
  if (!key) return "No reason was recorded.";
  return PLAIN_REFUSALS[key] ? `${PLAIN_REFUSALS[key]} (${key})` : withCopy(key);
}

/**
 * Extract a human-readable error from an ApiClientError (or anything), pulling
 * the structured `rejection_reason`/`message` the backend returns when present.
 */
export function hostedErrorMessage(error: unknown): string {
  if (error instanceof ApiClientError) {
    const body = error.body as unknown;
    if (body && typeof body === "object") {
      const detail = (body as { detail?: unknown }).detail;
      if (typeof detail === "string") return withCopy(detail);
      if (detail && typeof detail === "object") {
        const record = detail as Record<string, unknown>;
        const reason = record.rejection_reason;
        const message = record.message;
        if (typeof reason === "string") {
          const blocking = Array.isArray(record.blocking_reasons)
            ? (record.blocking_reasons as unknown[]).filter((item): item is string => typeof item === "string")
            : [];
          const base = blocking.length > 0 && !ERROR_COPY[reason]
            ? `${reason} (${blocking.join(", ")})`
            : withCopy(reason);
          return typeof message === "string" && message ? `${base} — ${message}` : base;
        }
        if (typeof message === "string") return message;
      }
    }
    return error.message;
  }
  if (error instanceof Error) return error.message;
  return "Request failed";
}

/**
 * The machine-readable refusal code from a 409 `ApiClientError`, or null.
 * Used where the UI must react to ONE specific named refusal (e.g. prompting
 * a preview refresh on `CANCEL_EVIDENCE_CHANGED`) rather than just showing
 * `hostedErrorMessage`'s prose.
 */
export function hostedRefusalCode(error: unknown): string | null {
  if (!(error instanceof ApiClientError)) return null;
  const body = error.body as unknown;
  if (!body || typeof body !== "object") return null;
  const detail = (body as { detail?: unknown }).detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object") {
    const reason = (detail as Record<string, unknown>).rejection_reason;
    if (typeof reason === "string") return reason;
  }
  return null;
}

function hostedRefusalDetailField(error: unknown, field: string): unknown[] {
  if (!(error instanceof ApiClientError)) return [];
  const body = error.body as unknown;
  if (!body || typeof body !== "object") return [];
  const detail = (body as { detail?: unknown }).detail;
  if (!detail || typeof detail !== "object") return [];
  const value = (detail as Record<string, unknown>)[field];
  return Array.isArray(value) ? value : [];
}

/**
 * The unanswered steps a `DEAD_SUBMISSION_UNRESOLVED` 409 names (its own
 * `detail.steps`), so flatten can point the owner at exactly what to resolve
 * (design §3 step 2: "list the disposition URLs"). Empty for any other
 * refusal or an unrecognized shape.
 */
export function hostedRefusalDeadSubmissionSteps(
  error: unknown,
): { plan_id: string; step_no: number }[] {
  return hostedRefusalDetailField(error, "steps").filter(
    (step): step is { plan_id: string; step_no: number } =>
      Boolean(step) &&
      typeof step === "object" &&
      typeof (step as Record<string, unknown>).plan_id === "string" &&
      typeof (step as Record<string, unknown>).step_no === "number",
  );
}

/**
 * The still-open protective stages a `DEAD_SUBMISSION_UNRESOLVED` 409 names
 * (its own `detail.protective_stages`), which block flatten the same way an
 * unanswered step does. Shape is not pinned down further than "an array", so
 * this is rendered defensively.
 */
export function hostedRefusalProtectiveStages(error: unknown): unknown[] {
  return hostedRefusalDetailField(error, "protective_stages");
}

/**
 * A stable idempotency key for one launch request (retries reuse it).
 *
 * Delegates to the shared helper: `crypto.randomUUID()` is secure-context only,
 * so the previous `Math.random()` fallback was both unreachable in the browsers
 * that need a fallback and unsuitable for an identity.
 */
export function newIdempotencyKey(prefix = "launch"): string {
  return sharedIdempotencyKey(prefix);
}

/**
 * A stored timestamp for a table cell.
 *
 * An ISO string is one unbreakable token ~30 characters long, which both reads
 * badly and widens a narrow layout; this is the same short local form the rest
 * of the app uses for stored times (`en-IN`, 24-hour, no seconds).
 */
export function formatTimestamp(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "—";
  return parsed.toLocaleString("en-IN", {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

/** Tailwind classes for a job status badge. */
export function jobStatusTone(status: string | null | undefined): string {
  switch (status) {
    case "running":
      return "border-emerald-500/40 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400";
    case "queued":
    case "starting":
      return "border-sky-500/40 bg-sky-500/10 text-sky-600 dark:text-sky-400";
    case "fencing":
      return "border-amber-500/40 bg-amber-500/10 text-amber-600 dark:text-amber-400";
    case "recovery_required":
    case "hung":
      return "border-orange-500/40 bg-orange-500/10 text-orange-600 dark:text-orange-400";
    case "failed":
      return "border-destructive/40 bg-destructive/10 text-destructive";
    default:
      return "border-border bg-muted/40 text-muted-foreground";
  }
}

// ---------------------------------------------------------------------------
// Governed execution requests (Phase 2 contract)
// ---------------------------------------------------------------------------

/**
 * A request status is about the REQUEST, never about the trade. "Queued" means
 * the platform has not started; "dispatched" means the platform sent work, not
 * that the broker accepted it or that anything filled.
 */
export const EXECUTION_REQUEST_STATUS_LABELS: Record<string, string> = {
  requested: "Recorded",
  awaiting_approval: "Waiting for your decision",
  queued: "Queued (not started)",
  dispatching: "Dispatching now",
  executed: "Dispatched — check the outcome",
  refused: "Refused",
  rejected: "Rejected by you",
  dispatch_unresolved: "Outcome unresolved",
};

export function executionRequestStatusLabel(status: string | null | undefined): string {
  const key = String(status ?? "").trim();
  return EXECUTION_REQUEST_STATUS_LABELS[key] ?? (key ? key : "Unknown");
}

export function executionRequestStatusTone(status: string | null | undefined): string {
  switch (String(status ?? "")) {
    case "executed":
      return "border-emerald-500/40 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400";
    case "queued":
    case "requested":
      return "border-sky-500/40 bg-sky-500/10 text-sky-600 dark:text-sky-400";
    case "awaiting_approval":
    case "dispatching":
      return "border-amber-500/40 bg-amber-500/10 text-amber-600 dark:text-amber-400";
    case "dispatch_unresolved":
      return "border-orange-500/40 bg-orange-500/10 text-orange-600 dark:text-orange-400";
    case "refused":
    case "rejected":
      return "border-destructive/40 bg-destructive/10 text-destructive";
    default:
      return "border-border bg-muted/40 text-muted-foreground";
  }
}

/**
 * The executor's own word about what the broker did. Preserved verbatim from
 * the server, because "dispatched" is not "filled".
 */
export const OUTCOME_STATE_LABELS: Record<string, string> = {
  submitted: "Sent to the broker — acceptance not yet confirmed",
  accepted: "Accepted by the broker — fill not yet confirmed",
  filled: "Filled",
  partial: "Partially filled",
  rejected: "Rejected by the broker",
  no_op: "No order needed",
  uncertain: "Transport result unknown",
  failed: "Failed",
};

export function outcomeStateLabel(outcome: string | null | undefined): string {
  const key = String(outcome ?? "").trim();
  return OUTCOME_STATE_LABELS[key] ?? (key ? key : "");
}

/** Occurrences the scheduler itself wrote: missed and expired are not silence. */
export const OCCURRENCE_STATUS_LABELS: Record<string, string> = {
  pending: "Waiting to run",
  fired: "Ran",
  skipped: "Skipped",
  expired: "Missed",
};

export function occurrenceStatusLabel(status: string | null | undefined): string {
  const key = String(status ?? "").trim();
  return OCCURRENCE_STATUS_LABELS[key] ?? (key ? key : "Unknown");
}

export const SCHEDULE_KIND_LABELS: Record<string, string> = {
  daily: "Every day",
  weekly: "Every week",
  monthly: "Every month",
  calendar: "On chosen dates",
  market_session: "All day, while the market is open",
};

export function scheduleKindLabel(kind: string | null | undefined): string {
  const key = String(kind ?? "").trim();
  return SCHEDULE_KIND_LABELS[key] ?? (key ? key : "Unknown");
}

const WEEKDAY_LABELS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

export function weekdayLabel(weekday: number | null | undefined): string | null {
  if (weekday === null || weekday === undefined) return null;
  return WEEKDAY_LABELS[weekday] ?? String(weekday);
}

/** Plain wording for one schedule's timing, without exposing cron language. */
export function scheduleCadenceLabel(schedule: {
  schedule_kind: string;
  at_time: string;
  weekday?: number | null;
  day_of_month?: number | null;
  calendar_dates?: string[];
  timezone: string;
  start_offset_min?: number | null;
  stop_offset_min?: number | null;
}): string {
  const zone = schedule.timezone === "Asia/Kolkata" ? "" : ` ${schedule.timezone}`;
  const time = `${schedule.at_time}${zone}`;
  switch (String(schedule.schedule_kind)) {
    case "weekly": {
      const day = weekdayLabel(schedule.weekday) ?? "a weekday";
      return `Every ${day} at ${time}`;
    }
    case "monthly":
      return `Day ${schedule.day_of_month ?? 1} of every month at ${time}`;
    case "calendar": {
      const dates = schedule.calendar_dates ?? [];
      const shown = dates.slice(0, 5).map((date) =>
        new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" }).format(new Date(date)),
      );
      const more = dates.length > shown.length ? ` and ${dates.length - shown.length} more days` : "";
      return dates.length > 0 ? `On ${shown.join(", ")}${more} at ${time}` : `On chosen dates at ${time}`;
    }
    case "market_session": {
      const start = schedule.start_offset_min ?? 0;
      const stop = schedule.stop_offset_min ?? 5;
      const startText = start > 0 ? `${start} min after market open` : "market open";
      return `Every trading day from ${startText} until ${stop} min before close`;
    }
    default:
      return `Every day at ${time}`;
  }
}

/**
 * What the platform does when an occurrence is due while the previous one is
 * still unresolved, and how late a missed run may still fire. Reported from the
 * server's own values.
 */
// ---------------------------------------------------------------------------
// B2.6a: owner-facing option-run operations
// ---------------------------------------------------------------------------

export const OPTION_RUN_STATUS_LABELS: Record<string, string> = {
  created: "Created",
  entry_previewed: "Entry previewed",
  entering: "Entering",
  entered: "Entered",
  partial_entry: "Partial entry",
  cleanup_required: "Cleanup required",
  adjusting: "Adjusting",
  exit_previewed: "Exit previewed",
  exiting: "Exiting",
  partial_exit: "Partial exit",
  exited: "Exited",
  settled: "Settled",
  unknown: "Unknown",
};

export function optionRunStatusLabel(status: string | null | undefined): string {
  const key = String(status ?? "").trim();
  return OPTION_RUN_STATUS_LABELS[key] ?? (key ? key : "Unknown");
}

/** Tailwind classes for an option-run status badge. Text always carries the label too. */
export function optionRunStatusTone(status: string | null | undefined): string {
  switch (String(status ?? "")) {
    case "entered":
    case "exited":
    case "settled":
      return "border-emerald-500/40 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400";
    case "created":
    case "entry_previewed":
    case "entering":
    case "exit_previewed":
    case "exiting":
      return "border-sky-500/40 bg-sky-500/10 text-sky-600 dark:text-sky-400";
    case "adjusting":
      return "border-amber-500/40 bg-amber-500/10 text-amber-600 dark:text-amber-400";
    case "partial_entry":
    case "partial_exit":
      return "border-orange-500/40 bg-orange-500/10 text-orange-600 dark:text-orange-400";
    case "cleanup_required":
      return "border-destructive/40 bg-destructive/10 text-destructive";
    case "unknown":
    default:
      return "border-border bg-muted/40 text-muted-foreground";
  }
}

export const OPTION_LEG_STATE_LABELS: Record<string, string> = {
  open: "Open",
  pending: "Pending",
  failed: "Failed",
  flat: "Flat",
};

export function optionLegStateLabel(state: string | null | undefined): string {
  const key = String(state ?? "").trim();
  return OPTION_LEG_STATE_LABELS[key] ?? (key ? key : "Unknown");
}

export function optionLegStateTone(state: string | null | undefined): string {
  switch (String(state ?? "")) {
    case "open":
      return "text-emerald-600 dark:text-emerald-400";
    case "pending":
      return "text-amber-600 dark:text-amber-400";
    case "failed":
      return "text-destructive";
    case "flat":
      return "text-muted-foreground";
    default:
      return "text-muted-foreground";
  }
}

// ---------------------------------------------------------------------------
// B2.6b: owner-facing safe actions (cancel pending work, dead-submission)
// ---------------------------------------------------------------------------

/** The ONLY outcomes the dead-submission disposition ever accepts. */
export const DEAD_SUBMISSION_DISPOSITION_LABELS: Record<string, string> = {
  filled: "Filled — proven fills cover the full requested quantity",
  rejected: "Rejected — broker/paper terminal rejection, zero filled",
  cancelled: "Cancelled — terminal cancellation, any proven fill preserved",
  failed_never_submitted: "Never submitted — durable records prove it never reached the order path",
  failed_residual_abandoned: "Residual abandoned — terminal order, zero remaining, fills recorded",
};

export function deadSubmissionDispositionLabel(value: string | null | undefined): string {
  const key = String(value ?? "").trim();
  return DEAD_SUBMISSION_DISPOSITION_LABELS[key] ?? (key ? key : "Unknown");
}

// ---------------------------------------------------------------------------
// B2.6b S3: owner-facing flatten orchestration
// ---------------------------------------------------------------------------

export const FLATTEN_ITEM_KIND_LABELS: Record<string, string> = {
  cancel_pending: "Pending entry cancel",
  option_exit: "Option structure exit",
  nonoption_reduction: "Position reduction",
};

export function flattenItemKindLabel(kind: string | null | undefined): string {
  const key = String(kind ?? "").trim();
  return FLATTEN_ITEM_KIND_LABELS[key] ?? (key ? key : "Item");
}

/**
 * A readable label for one manifest row, derived from `kind` + `detail` — the
 * server's own `key` (e.g. `"cancel:plan-entry:1"`) is a technical identity,
 * never a display label on its own.
 */
export function flattenItemLabel(item: FlattenManifestItem): string {
  const detail = (item.detail ?? {}) as Record<string, unknown>;
  switch (item.kind) {
    case "cancel_pending": {
      const planId = typeof detail.plan_id === "string" ? detail.plan_id : null;
      const stepNo = typeof detail.step_no === "number" ? detail.step_no : null;
      return planId && stepNo !== null ? `Pending entry ${planId} step ${stepNo}` : "Pending entry";
    }
    case "option_exit": {
      const runId = typeof detail.option_run_id === "string" ? detail.option_run_id : null;
      return runId ? `Option run ${runId}` : "Option structure";
    }
    case "nonoption_reduction": {
      const book = detail.book;
      const symbol = book && typeof book === "object" && "tradingsymbol" in book &&
        typeof book.tradingsymbol === "string" ? book.tradingsymbol : null;
      const instrumentId = typeof detail.instrument_id === "string" ? detail.instrument_id : null;
      const product = typeof detail.product === "string" ? detail.product : null;
      const name = symbol ?? instrumentId;
      return name ? `${name}${product ? ` (${product})` : ""}` : "Position";
    }
    default:
      return item.key;
  }
}

/**
 * The reason code for a blocked manifest row: the top-level `reason_code`
 * when present, else `detail.rejection_reason` (populated on blocked
 * `option_exit` rows per the backend contract).
 */
export function flattenItemReasonCode(item: FlattenManifestItem): string | null {
  if (item.reason_code) return item.reason_code;
  const nested = (item.detail as Record<string, unknown> | null | undefined)?.rejection_reason;
  return typeof nested === "string" ? nested : null;
}

export const FLATTEN_ITEM_STATE_LABELS: Record<string, string> = {
  done: "Done",
  in_progress: "In progress",
  blocked: "Blocked",
  pending: "Not started yet",
};

export function flattenItemStateLabel(state: string | null | undefined): string {
  const key = String(state ?? "").trim();
  return FLATTEN_ITEM_STATE_LABELS[key] ?? (key ? key : "Unknown");
}

export function flattenItemStateTone(state: string | null | undefined): string {
  switch (String(state ?? "")) {
    case "done":
      return "border-emerald-500/40 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400";
    case "in_progress":
      return "border-sky-500/40 bg-sky-500/10 text-sky-600 dark:text-sky-400";
    case "blocked":
      return "border-destructive/40 bg-destructive/10 text-destructive";
    case "pending":
    default:
      return "border-border bg-muted/40 text-muted-foreground";
  }
}

export const FLATTEN_STATUS_LABELS: Record<string, string> = {
  complete: "Complete",
  accepted: "Accepted — running",
  in_progress: "In progress",
  blocked: "Blocked",
};

export function flattenStatusLabel(status: string | null | undefined): string {
  const key = String(status ?? "").trim();
  return FLATTEN_STATUS_LABELS[key] ?? (key ? key : "Unknown");
}

/** Every condition flatten's own `done` proof requires (design §3). */
export const FLATTEN_DONE_CONDITION_LABELS: Record<string, string> = {
  no_qualifying_pending_entry: "No qualifying pending entry work remains",
  no_live_unresolved_submission: "No unresolved live submission remains",
  option_runs_flat: "Every option run's own fills are flat and terminal",
  books_zero: "Every attributed equity/future position is zero against broker truth",
  no_live_evaluation_authority: "No live evaluation authority remains",
  no_in_flight_governed_work: "No in-flight governed work remains",
};

export function flattenDoneConditionLabel(key: string | null | undefined): string {
  const trimmed = String(key ?? "").trim();
  return FLATTEN_DONE_CONDITION_LABELS[trimmed] ?? (trimmed ? trimmed : "Unknown condition");
}

export function schedulePolicyCopy(schedule: {
  misfire_grace_seconds: number;
  overlap_policy: string;
}): string {
  const minutes = Math.max(0, Math.round(schedule.misfire_grace_seconds / 60));
  const grace =
    minutes >= 60
      ? `${Math.round(minutes / 60)} hour${Math.round(minutes / 60) === 1 ? "" : "s"}`
      : `${minutes} minute${minutes === 1 ? "" : "s"}`;
  const overlap =
    schedule.overlap_policy === "defer_until_resolved"
      ? "a new run waits until the earlier one has finished"
      : `overlap policy: ${schedule.overlap_policy}`;
  return `A missed run still starts if it is within ${grace}; ${overlap}.`;
}

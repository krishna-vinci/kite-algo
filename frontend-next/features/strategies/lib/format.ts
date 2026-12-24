import { newIdempotencyKey as sharedIdempotencyKey } from "@/lib/ids";

/**
 * Presentation helpers for the strategy screens.
 *
 * These encode the product semantics verbatim so the UI cannot quietly soften
 * them: a Run-now success means *queued*, an unknown cleanup is *not* confirmed
 * stopped, and provider acceptance is not proof of receipt.
 */

import { ApiClientError } from "@/lib/api/client";
import { refusalSentence } from "@/features/strategies/lib/request-text";
import type { FlattenManifestItem } from "@/lib/hosted-strategies/types";

export const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "Queued",
  starting: "Starting",
  running: "Running",
  fencing: "Stopping",
  recovery_required: "Stopped, needs checking",
  stopped: "Finished",
  failed: "Failed",
  hung: "Not responding",
};

export function jobStatusLabel(status: string | null | undefined): string {
  const key = String(status ?? "").trim();
  return JOB_STATUS_LABELS[key] ?? (key ? key : "Unknown");
}

/** How a held run was cleared. "Kept what it bought" is not a claim that it is flat. */
export const BLOCK_OUTCOME_LABELS: Record<string, string> = {
  reconciled: "Checked by you",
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
  // A run that never started has nothing to clean up, so "confirmed" would overstate it.
  if (key === "confirmed" && !launched) return "Stopped before launch";
  return STOP_STATE_LABELS[key] ?? (key ? key : "Unknown");
}

export function runNowMessage(idempotent: boolean): string {
  return idempotent
    ? "Already queued. This repeat did not start a second run."
    : "Queued. It has not started yet.";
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
      if (typeof detail === "string") return plainCode(detail);
      if (detail && typeof detail === "object") {
        const record = detail as Record<string, unknown>;
        const message = record.message;
        // Some routes name the refusal "code". Their own sentence, when there is one, is better than ours.
        const reason = record.rejection_reason ?? (message ? undefined : record.code);
        if (typeof reason === "string") {
          const base = plainCode(reason);
          return typeof message === "string" && message && !CODE_LIKE.test(reason) ? `${base}. ${message}` : base;
        }
        if (typeof message === "string") return message;
      }
    }
    return error.message;
  }
  if (error instanceof Error) return error.message;
  return "Request failed";
}

const CODE_LIKE = /^[A-Z][A-Z0-9]*(_[A-Z0-9]+)+$/;

/** A refusal code becomes a sentence; any other text is already a sentence. */
function plainCode(text: string): string {
  return CODE_LIKE.test(text.trim()) ? refusalSentence(text) : text;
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
  dispatching: "Sending now",
  executed: "Sent. Check the result",
  refused: "Not placed",
  rejected: "You said no",
  dispatch_unresolved: "Result not known",
};

/**
 * The executor's own word about what the broker did. Preserved verbatim from
 * the server, because "dispatched" is not "filled".
 */
export const OUTCOME_STATE_LABELS: Record<string, string> = {
  submitted: "Sent to Kite, not yet accepted",
  accepted: "Accepted by Kite, not yet filled",
  filled: "Filled",
  partial: "Partially filled",
  rejected: "Rejected by Kite",
  no_op: "No order needed",
  uncertain: "Result not known",
  failed: "Failed",
};

/** Scheduled runs the app wrote down: missed is not silence. */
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
  interval: "Every few minutes",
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
  window_end?: string | null;
  interval_minutes?: number | null;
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
    case "interval": {
      const minutes = schedule.interval_minutes ?? 1;
      return `Every ${minutes === 1 ? "minute" : `${minutes} minutes`} from ${schedule.at_time} to ${schedule.window_end} on market days`;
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
  cleanup_required: "Needs checking",
  adjusting: "Adjusting",
  exit_previewed: "Exit previewed",
  exiting: "Exiting",
  partial_exit: "Partial exit",
  exited: "Exited",
  settled: "Closed at expiry",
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
  filled: "Filled completely",
  rejected: "Rejected, nothing filled",
  cancelled: "Cancelled, any fill is kept",
  failed_never_submitted: "Never sent to Kite",
  failed_residual_abandoned: "Finished, nothing left to fill",
};

export function deadSubmissionDispositionLabel(value: string | null | undefined): string {
  const key = String(value ?? "").trim();
  return DEAD_SUBMISSION_DISPOSITION_LABELS[key] ?? (key ? key : "Unknown");
}

// ---------------------------------------------------------------------------
// B2.6b S3: owner-facing flatten orchestration
// ---------------------------------------------------------------------------

export const FLATTEN_ITEM_KIND_LABELS: Record<string, string> = {
  cancel_pending: "Cancel waiting buy order",
  option_exit: "Close options position",
  nonoption_reduction: "Sell position",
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
      return planId && stepNo !== null ? `Waiting buy order, step ${stepNo}` : "Waiting buy order";
    }
    case "option_exit": {
      const runId = typeof detail.option_run_id === "string" ? detail.option_run_id : null;
      return runId ? "Options position" : "Options position";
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
  accepted: "Started, running",
  in_progress: "In progress",
  blocked: "Blocked",
};

export function flattenStatusLabel(status: string | null | undefined): string {
  const key = String(status ?? "").trim();
  return FLATTEN_STATUS_LABELS[key] ?? (key ? key : "Unknown");
}

/** Every condition flatten's own `done` proof requires (design §3). */
export const FLATTEN_DONE_CONDITION_LABELS: Record<string, string> = {
  no_qualifying_pending_entry: "No buy orders are waiting",
  no_live_unresolved_submission: "No real-money order has an unknown result",
  option_runs_flat: "Every options position is closed",
  books_zero: "Kite shows nothing left of what the strategy bought",
  no_live_evaluation_authority: "The strategy is no longer running",
  no_in_flight_governed_work: "No order is still being sent",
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
      ? "a new run waits for the earlier one to finish"
      : "runs may overlap";
  return `A missed run still starts if it is within ${grace}; ${overlap}.`;
}

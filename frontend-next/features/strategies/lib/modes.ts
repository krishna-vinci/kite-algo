/**
 * Execution-mode semantics for the hosted-strategy operator surface.
 *
 * The server owns the vocabulary and the capability: `/api/strategies/options`
 * reports the modes this deployment offers and — when live is offered — the
 * lanes a live plan may use. Nothing here hardcodes that list, and a strategy
 * row alone never proves that live is available.
 */

import type { HostedJobSummary, HostedStrategyOptions } from "@/lib/hosted-strategies/types";

import { jobStatusLabel } from "./format";

export const PAPER_MODE = "paper";
export const DRY_RUN_MODE = "dry_run";
export const LIVE_MODE = "live";

const MODE_LABELS: Record<string, string> = {
  [PAPER_MODE]: "Practice",
  [DRY_RUN_MODE]: "Test only",
  [LIVE_MODE]: "Real money",
};

export function executionModeLabel(mode: string | null | undefined): string {
  const key = String(mode ?? "").trim();
  if (!key) return "Unknown";
  return MODE_LABELS[key] ?? key;
}

/**
 * Where the money goes. Deliberately separate wording from the authorization
 * mode below: "paper" is an environment, "review first" is a decision rule.
 */
const ENVIRONMENT_LABELS: Record<string, string> = {
  [PAPER_MODE]: "Practice (no real orders)",
  [DRY_RUN_MODE]: "Test only (no orders at all)",
  [LIVE_MODE]: "Real money (real orders)",
};

export function environmentLabel(mode: string | null | undefined): string {
  const key = String(mode ?? "").trim();
  if (!key) return "Unknown";
  return ENVIRONMENT_LABELS[key] ?? executionModeLabel(key);
}

export const APPROVAL_BASED = "approval_based";
export const AUTONOMOUS = "autonomous";

const AUTHORIZATION_MODE_LABELS: Record<string, string> = {
  [APPROVAL_BASED]: "Ask me each time",
  [AUTONOMOUS]: "Allow it to trade by itself",
};

export function authorizationModeLabel(mode: string | null | undefined): string {
  const key = String(mode ?? "").trim();
  return AUTHORIZATION_MODE_LABELS[key] ?? (key ? key : "Unknown");
}

/** The selected mode in two words, or null when it is not known. It does not say that a permission is active. */
export function authorityLabel(mode: string | null | undefined): string | null {
  return mode === APPROVAL_BASED ? "Approval-based" : mode === AUTONOMOUS ? "Autonomous mode" : null;
}

export function authorizationModeExplanation(mode: string | null | undefined): string {
  switch (String(mode ?? "").trim()) {
    case APPROVAL_BASED:
      return "Every trade waits until you approve it.";
    case AUTONOMOUS:
      return "It trades without asking, within the money you set. If you change its code or its money, you must allow it again.";
    default:
      return "The app does not know whether this strategy asks first.";
  }
}

/**
 * Permissions are labelled by what they let the strategy DO. Importing or
 * scanning the source grants nothing: the operator's own declaration is the
 * only thing that becomes a child capability.
 */
export const PERMISSION_KEYS = ["data", "trade", "notify"] as const;
export type PermissionKey = (typeof PERMISSION_KEYS)[number];

/** The version's saved permissions, wherever this server version nests them. */
export function versionCapabilities(
  version: { capabilities_snapshot?: Record<string, unknown> } | undefined,
): Record<PermissionKey, boolean> {
  const snapshot = version?.capabilities_snapshot ?? {};
  const nested = snapshot.capabilities;
  const source = (nested && typeof nested === "object" ? nested : snapshot) as Record<string, unknown>;
  return { data: source.data === true, trade: source.trade === true, notify: source.notify === true };
}

/** The modes this deployment's server actually offers, in server order. */
export function supportedExecutionModes(options: HostedStrategyOptions | undefined): string[] {
  return options?.execution_modes ?? [];
}

export function isModeSupported(
  options: HostedStrategyOptions | undefined,
  mode: string,
): boolean {
  return supportedExecutionModes(options).includes(String(mode ?? "").trim());
}

export function liveModeSupported(options: HostedStrategyOptions | undefined): boolean {
  return isModeSupported(options, LIVE_MODE);
}

/**
 * Lane codes are the server's (`cnc`, `mis`, `futures`, `options`); the label
 * is presentation only, and an unknown lane keeps its raw code.
 */
export const LIVE_LANE_LABELS: Record<string, string> = {
  cnc: "Delivery",
  mis: "Intraday",
  futures: "Futures and rolls",
  options: "Options",
};

export function liveLaneLabel(lane: string): string {
  const key = String(lane ?? "").trim();
  return LIVE_LANE_LABELS[key] ?? key;
}

export function liveLanes(options: HostedStrategyOptions | undefined): string[] {
  return options?.live_lanes ?? [];
}

/** `null` when the server reports no lanes (an unknown capability, not "none"). */
export function liveLaneSummary(options: HostedStrategyOptions | undefined): string | null {
  const lanes = liveLanes(options);
  if (lanes.length === 0) return null;
  return lanes.map(liveLaneLabel).join(" · ");
}

/**
 * The server's own answer to "is a live attempt approved by the owner rather
 * than by the platform?".
 *
 * The flag means **the owner's authority is required**, and the owner can
 * provide it in either of the two lanes: a decision on that one plan
 * (review-first) or a standing authorization they issue for a version, account,
 * limits and environment (autonomous). It never means "per-plan approval is
 * always required", and it is never the platform's own consent: a deployment
 * that omits the field is an older one whose live path is owner-gated too, so
 * only an explicit `false` relaxes this.
 */
export function liveRequiresOwnerApproval(options: HostedStrategyOptions | undefined): boolean {
  return options?.live_requires_owner_approval !== false;
}

/**
 * The mode a create form starts on: `paper` whenever the deployment offers it.
 * A first-time default must never be the live mode.
 *
 * The offered list is never auto-selected when it is `live` alone (or empty): a
 * live-only deployment starts on `paper`, which the form marks "not offered
 * here" and which the server refuses if it is ever submitted.
 */
export function preferredCreateMode(modes: readonly string[]): string {
  const list = modes.map((mode) => String(mode));
  if (list.includes(PAPER_MODE)) return PAPER_MODE;
  if (list.includes(DRY_RUN_MODE)) return DRY_RUN_MODE;
  return PAPER_MODE;
}

/**
 * The attempt that would refuse a new launch. `replacement_blocked` is the
 * server's own answer, and the status mirror below is the same rule the store
 * applies (`queued`/`starting`/`running`, or an unreconciled `recovery_required`),
 * so a summary that predates the flag behaves identically.
 */
const BLOCKING_JOB_STATUSES = new Set(["queued", "starting", "running"]);

/**
 * Statuses that mean the attempt is still moving. The strategy job list polls
 * while any visible job is in one of these, so a job that was ``queued`` when
 * the page loaded keeps refreshing until it reports its real terminal state
 * (queued -> starting -> running -> stopped/failed/recovery_required) instead of
 * showing a stale "Queued" long after the run finished.
 */
export const MOVING_JOB_STATUSES = new Set(["queued", "starting", "running", "fencing"]);

export function anyJobStillMoving(jobs: readonly HostedJobSummary[] | undefined): boolean {
  if (!jobs || jobs.length === 0) return false;
  return jobs.some((job) => MOVING_JOB_STATUSES.has(String(job?.status ?? "").trim()));
}

export function blockingJob(jobs: readonly HostedJobSummary[]): HostedJobSummary | undefined {
  return jobs.find(
    (job) =>
      job.replacement_blocked === true ||
      BLOCKING_JOB_STATUSES.has(String(job.status)) ||
      (String(job.status) === "recovery_required" && !job.reconciled_at),
  );
}

export type HostedScope = typeof LIVE_MODE | typeof PAPER_MODE;

/** The book a mode reads and writes. Test-only and unknown modes have no book of their own: never live. */
export function hostedScopeOf(mode: string | null | undefined): HostedScope | null {
  const key = String(mode ?? "").trim();
  return key === LIVE_MODE ? LIVE_MODE : key === PAPER_MODE ? PAPER_MODE : null;
}

export type HostedTargets = {
  /** Real orders are, or may be, in play. Never inferred from the default mode alone. */
  realOrders: boolean;
  /** The book shown first: the first of the run going now, the schedule, the default that says anything. Never live on a test-only or unknown mode. */
  primary: HostedScope;
  /** Every book this strategy can act in, primary first. More than one means the views must be labelled and selectable. */
  scopes: HostedScope[];
  /** The environment the journal views open on (the primary book). */
  journal: HostedScope;
  /** More than one book is possible, so a single list would hide the other. */
  mixed: boolean;
};

/**
 * Where this strategy can send orders: the run going now, its schedule and its default. The first of those that
 * says anything decides the book shown first. If that is a test-only or unknown mode the first book is practice,
 * never a live default further down; a confirmed live book stays a selectable, labelled choice. A schedule that
 * could not be read warns about possible real orders but adds no book to choose.
 * A stopped job can leave positions. Its book stays selectable without becoming primary.
 */
export function hostedTargets({ defaultMode, schedule, scheduleUnknown, jobs }: {
  defaultMode: string;
  schedule: { execution_mode?: string | null } | null | undefined;
  scheduleUnknown: boolean;
  jobs: readonly HostedJobSummary[] | undefined;
}): HostedTargets {
  const active = (jobs ?? []).filter((job) =>
    MOVING_JOB_STATUSES.has(String(job.status)) || blockingJob([job])).map((job) => job.execution_mode);
  const chain = [...active, schedule?.execution_mode, defaultMode];
  const decider = chain.find((mode) => String(mode ?? "").trim() !== "");
  const primary = hostedScopeOf(decider) ?? PAPER_MODE;
  const scopes = new Set<HostedScope>([primary]);
  for (const mode of [...chain, ...(jobs ?? []).map((job) => job.execution_mode)]) {
    const scope = hostedScopeOf(mode);
    if (scope) scopes.add(scope);
  }
  return {
    realOrders: scopes.has(LIVE_MODE) || scheduleUnknown,
    primary,
    scopes: [...scopes],
    journal: primary,
    mixed: scopes.size > 1,
  };
}

export function unsupportedModeReason(mode: string): string {
  if (String(mode) === LIVE_MODE) {
    return "Real-money trading is switched off, so this strategy cannot run now. Its history and schedule are kept. Practice strategies still run.";
  }
  return `${executionModeLabel(mode)} is not available.`;
}

export function blockingJobReason(job: HostedJobSummary): string {
  if (job.status === "recovery_required") {
    return `Run #${job.attempt} was stopped and still needs checking, so a new run cannot start until you check it.`;
  }
  return `Run #${job.attempt} is ${jobStatusLabel(job.status).toLowerCase()}. Stop it before starting another run.`;
}

export type RunNowGate = { blocked: boolean; reason: string | null };

/** Whether the options query has answered yet. */
export type ModeCapabilityState = "ready" | "loading" | "unavailable";

export function modeCapabilityState(
  options: HostedStrategyOptions | undefined,
  failed: boolean,
): ModeCapabilityState {
  if (options) return "ready";
  return failed ? "unavailable" : "loading";
}

/**
 * Why Run now is unavailable, kept explicit about which condition applies: the
 * server's capability for the strategy's pinned mode, or the status of an
 * attempt that is still running.
 *
 * Until the capability is known the launch is HELD rather than allowed: the
 * browser cannot prove the pinned mode is offered, and the server stays the
 * authority for the launch itself.
 */
export function runNowGate({
  mode,
  options,
  jobs,
  capability = options ? "ready" : "loading",
}: {
  mode: string;
  options: HostedStrategyOptions | undefined;
  jobs: readonly HostedJobSummary[];
  capability?: ModeCapabilityState;
}): RunNowGate {
  const pinned = String(mode ?? "").trim();
  if (capability === "loading") {
    return {
      blocked: true,
      reason:
        "Checking what this strategy can do. Run now is off until that finishes.",
    };
  }
  if (capability === "unavailable" || !options) {
    return {
      blocked: true,
      reason:
        "The app could not check what this strategy can do, so Run now is off. Reload the page to try again.",
    };
  }
  if (!isModeSupported(options, pinned)) {
    return { blocked: true, reason: unsupportedModeReason(pinned) };
  }
  const blocker = blockingJob(jobs);
  if (blocker) {
    return { blocked: true, reason: blockingJobReason(blocker) };
  }
  return { blocked: false, reason: null };
}

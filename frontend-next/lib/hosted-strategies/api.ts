/**
 * Typed wrappers over the hosted-strategy operator API (`/api/strategies/*`).
 *
 * One function per documented endpoint. Mutations rely on `apiFetch`
 * propagating the session cookie; the server enforces same-origin on unsafe
 * methods. Nothing here invents a route or hardcodes account choices.
 */

import { ApiClientError, apiFetch } from "@/lib/api/client";
import type {
  CreateHostedStrategyPayload,
  CreateHostedVersionPayload,
  AdmissionPolicy,
  AdmissionPolicyPayload,
  AdmissionVerdict,
  AuthorizationModeResponse,
  AuthorizationStatus,
  CalendarSessions,
  CancelPendingPayload,
  DeadSubmissionActionPayload,
  DeadSubmissionActionResult,
  DeadSubmissionEvidence,
  ExecutionDiagnostics,
  ExecutionGrant,
  ExecutionGrantRevokeResponse,
  ExecutionRequestDecisionResponse,
  ExecutionRequestList,
  PendingApprovalList,
  FlattenActionPayload,
  FlattenOperationResult,
  HostedPositionList,
  HostedJobDetail,
  HostedJobList,
  HostedSchedule,
  HostedScheduleOccurrence,
  HostedSchedulePayload,
  HostedStrategy,
  HostedStrategyList,
  HostedStrategyOptions,
  HostedVersion,
  HostedVersionList,
  JobLogs,
  ManualInterventionAction,
  ManualInterventionView,
  OptionExitActionPayload,
  OptionExitActionResult,
  OptionExitAssessment,
  OptionRunDetail,
  OptionRunList,
  OptionRunRepairActionPayload,
  OptionRunRepairActionResult,
  OptionRunRepairAssessment,
  OwnerActionResult,
  PendingWorkPreview,
  PlanDetail,
  ReconciliationAction,
  ReconciliationInspection,
  RunNotificationList,
  RunNowPayload,
  RunNowResponse,
  SharedOptionsFunding,
  SourceReadiness,
  StopJobPayload,
  StopJobResponse,
  UpdateHostedStrategyPayload,
} from "@/lib/hosted-strategies/types";

const BASE = "/api/strategies";

/** `?environment=` for the routes that take an explicit book; empty keeps the server's own default. */
function scoped(environment?: string): string {
  return environment ? `?${new URLSearchParams({ environment }).toString()}` : "";
}

export async function fetchHostedOptions(): Promise<HostedStrategyOptions> {
  return apiFetch<HostedStrategyOptions>(`${BASE}/options`);
}

export async function fetchHostedStrategies(): Promise<HostedStrategyList> {
  return apiFetch<HostedStrategyList>(BASE);
}

export async function fetchHostedStrategy(strategyId: string): Promise<HostedStrategy> {
  return apiFetch<HostedStrategy>(`${BASE}/${encodeURIComponent(strategyId)}`);
}

export async function createHostedStrategy(
  payload: CreateHostedStrategyPayload,
): Promise<HostedStrategy> {
  return apiFetch<HostedStrategy>(BASE, { method: "POST", json: payload });
}

export async function updateHostedStrategy(
  strategyId: string,
  payload: UpdateHostedStrategyPayload,
): Promise<HostedStrategy> {
  return apiFetch<HostedStrategy>(`${BASE}/${encodeURIComponent(strategyId)}`, {
    method: "PATCH",
    json: payload,
  });
}

export async function fetchHostedVersions(strategyId: string): Promise<HostedVersionList> {
  return apiFetch<HostedVersionList>(`${BASE}/${encodeURIComponent(strategyId)}/versions`);
}

export async function createHostedVersion(
  strategyId: string,
  payload: CreateHostedVersionPayload,
): Promise<HostedVersion> {
  return apiFetch<HostedVersion>(`${BASE}/${encodeURIComponent(strategyId)}/versions`, {
    method: "POST",
    json: payload,
  });
}

export async function fetchHostedJobs(strategyId: string): Promise<HostedJobList> {
  return apiFetch<HostedJobList>(`${BASE}/${encodeURIComponent(strategyId)}/jobs`);
}

export async function fetchHostedJob(strategyId: string, jobId: string): Promise<HostedJobDetail> {
  return apiFetch<HostedJobDetail>(
    `${BASE}/${encodeURIComponent(strategyId)}/jobs/${encodeURIComponent(jobId)}`,
  );
}

export function fetchExecutionDiagnostics(strategyId: string, jobId: string, signal?: AbortSignal) {
  return apiFetch<ExecutionDiagnostics>(
    `${BASE}/${encodeURIComponent(strategyId)}/jobs/${encodeURIComponent(jobId)}/execution-diagnostics`,
    { cache: "no-store", signal },
  );
}

export async function runHostedStrategy(
  strategyId: string,
  payload: RunNowPayload,
): Promise<RunNowResponse> {
  return apiFetch<RunNowResponse>(`${BASE}/${encodeURIComponent(strategyId)}/jobs`, {
    method: "POST",
    json: payload,
  });
}

export async function stopHostedJob(
  strategyId: string,
  jobId: string,
  payload: StopJobPayload,
): Promise<StopJobResponse> {
  return apiFetch<StopJobResponse>(
    `${BASE}/${encodeURIComponent(strategyId)}/jobs/${encodeURIComponent(jobId)}/stop`,
    { method: "POST", json: payload },
  );
}

export async function fetchHostedJobLogs(
  strategyId: string,
  jobId: string,
  params?: { after_seq?: number; limit?: number },
): Promise<JobLogs> {
  const search = new URLSearchParams();
  if (params?.after_seq !== undefined) search.set("after_seq", String(params.after_seq));
  if (params?.limit !== undefined) search.set("limit", String(params.limit));
  const qs = search.toString();
  return apiFetch<JobLogs>(
    `${BASE}/${encodeURIComponent(strategyId)}/jobs/${encodeURIComponent(jobId)}/logs${qs ? `?${qs}` : ""}`,
  );
}

export async function fetchHostedJobNotifications(
  strategyId: string,
  jobId: string,
): Promise<RunNotificationList> {
  return apiFetch<RunNotificationList>(
    `${BASE}/${encodeURIComponent(strategyId)}/jobs/${encodeURIComponent(jobId)}/notifications`,
  );
}

export async function inspectHostedReconciliation(
  strategyId: string,
  jobId: string,
): Promise<ReconciliationInspection> {
  return apiFetch<ReconciliationInspection>(
    `${BASE}/${encodeURIComponent(strategyId)}/jobs/${encodeURIComponent(jobId)}/reconciliation`,
  );
}

export async function reconcileHostedJob(
  strategyId: string,
  jobId: string,
  payload: { attempt: number; lease_epoch?: number },
): Promise<ReconciliationAction> {
  return apiFetch<ReconciliationAction>(
    `${BASE}/${encodeURIComponent(strategyId)}/jobs/${encodeURIComponent(jobId)}/reconciliation`,
    { method: "POST", json: payload },
  );
}

/**
 * First-run readiness for a source file. Parses with `ast` server-side; the
 * browser never executes the uploaded code and no row is written.
 */
export async function checkSourceReadiness(source: string): Promise<SourceReadiness> {
  return apiFetch<SourceReadiness>(`${BASE}/readiness`, { method: "POST", json: { source } });
}

export async function fetchAuthorization(strategyId: string): Promise<AuthorizationStatus> {
  return apiFetch<AuthorizationStatus>(`${BASE}/${encodeURIComponent(strategyId)}/authorization`);
}

export async function setAuthorizationMode(
  strategyId: string,
  payload: { mode: "approval_based" | "autonomous"; reason?: string | null },
): Promise<AuthorizationModeResponse> {
  return apiFetch<AuthorizationModeResponse>(
    `${BASE}/${encodeURIComponent(strategyId)}/authorization`,
    { method: "PUT", json: payload },
  );
}

export async function fetchExecutionGrants(strategyId: string): Promise<ExecutionGrant[]> {
  return apiFetch<ExecutionGrant[]>(
    `${BASE}/${encodeURIComponent(strategyId)}/authorization/grants`,
  );
}

/**
 * Issue the owner's standing authorization. The version's source hash, the
 * account and the policy hash are derived server-side; only the environment is
 * chosen. The idempotency key is a technical identity and is never rendered.
 */
export async function issueExecutionGrant(
  strategyId: string,
  payload: { idempotency_key: string; version_id: string; execution_environment: string; expires_at?: string | null;
    shared_options_funding?: SharedOptionsFunding; account_funding?: SharedOptionsFunding; setup_loss_stop?: boolean },
): Promise<ExecutionGrant> {
  return apiFetch<ExecutionGrant>(
    `${BASE}/${encodeURIComponent(strategyId)}/authorization/grants`,
    { method: "POST", json: payload },
  );
}

export async function revokeExecutionGrant(
  strategyId: string,
  payload: { grant_id?: string | null; reason?: string | null },
): Promise<ExecutionGrantRevokeResponse> {
  return apiFetch<ExecutionGrantRevokeResponse>(
    `${BASE}/${encodeURIComponent(strategyId)}/authorization/grants/revoke`,
    { method: "POST", json: payload },
  );
}

export async function fetchExecutionRequests(strategyId: string): Promise<ExecutionRequestList> {
  return apiFetch<ExecutionRequestList>(
    `${BASE}/${encodeURIComponent(strategyId)}/execution-requests`,
  );
}

export async function approveExecutionRequest(
  strategyId: string,
  requestId: string,
  payload: { reason?: string | null } = {},
): Promise<ExecutionRequestDecisionResponse> {
  return apiFetch<ExecutionRequestDecisionResponse>(
    `${BASE}/${encodeURIComponent(strategyId)}/execution-requests/${encodeURIComponent(requestId)}/approve`,
    { method: "POST", json: payload },
  );
}

export async function rejectExecutionRequest(
  strategyId: string,
  requestId: string,
  payload: { reason?: string | null } = {},
): Promise<ExecutionRequestDecisionResponse> {
  return apiFetch<ExecutionRequestDecisionResponse>(
    `${BASE}/${encodeURIComponent(strategyId)}/execution-requests/${encodeURIComponent(requestId)}/reject`,
    { method: "POST", json: payload },
  );
}

/**
 * Every execution request in `awaiting_approval` across the owner's
 * strategies, source `hosted_execution_requests`. Approve/reject reuse the
 * per-strategy execution-request decision routes below.
 */
export async function fetchPendingApprovals(): Promise<PendingApprovalList> {
  return apiFetch<PendingApprovalList>(`${BASE}/approvals/pending`);
}

export async function fetchAdmissionPolicy(strategyId: string): Promise<AdmissionPolicy | null> {
  try {
    return await apiFetch<AdmissionPolicy>(
      `${BASE}/${encodeURIComponent(strategyId)}/admission-policy`,
    );
  } catch (error) {
    if (error instanceof ApiClientError && error.status === 404) return null;
    throw error;
  }
}

export async function saveAdmissionPolicy(
  strategyId: string,
  payload: AdmissionPolicyPayload,
): Promise<AdmissionPolicy> {
  return apiFetch<AdmissionPolicy>(`${BASE}/${encodeURIComponent(strategyId)}/admission-policy`, {
    method: "PUT",
    json: payload,
  });
}

export async function fetchHostedSchedule(strategyId: string): Promise<HostedSchedule | null> {
  return apiFetch<HostedSchedule | null>(`${BASE}/${encodeURIComponent(strategyId)}/schedule`);
}

export async function saveHostedSchedule(
  strategyId: string,
  payload: HostedSchedulePayload,
): Promise<HostedSchedule> {
  return apiFetch<HostedSchedule>(`${BASE}/${encodeURIComponent(strategyId)}/schedule`, {
    method: "PUT",
    json: payload,
  });
}

export async function setHostedScheduleEnabled(
  strategyId: string,
  enabled: boolean,
): Promise<HostedSchedule> {
  return apiFetch<HostedSchedule>(`${BASE}/${encodeURIComponent(strategyId)}/schedule/enabled`, {
    method: "POST",
    json: { enabled },
  });
}

export async function fetchHostedScheduleOccurrences(
  strategyId: string,
): Promise<HostedScheduleOccurrence[]> {
  return apiFetch<HostedScheduleOccurrence[]>(
    `${BASE}/${encodeURIComponent(strategyId)}/schedule/occurrences`,
  );
}

/**
 * Exchange sessions for the schedule editor. Exchange and segment are explicit
 * so an MCX or currency schedule is never shown NSE/CM timing.
 */
export async function fetchOperatorCalendar(params: {
  exchange: string;
  segment: string;
  from: string;
  to: string;
}): Promise<CalendarSessions> {
  const search = new URLSearchParams({
    exchange: params.exchange,
    segment: params.segment,
    from: params.from,
    to: params.to,
  });
  return apiFetch<CalendarSessions>(`${BASE}/calendar?${search.toString()}`);
}

/**
 * One frozen plan, by its own id. A durable execution request records the plan
 * id, so this is the lookup the operator's plan review uses.
 */
export async function fetchPlan(strategyId: string, planId: string): Promise<PlanDetail> {
  return apiFetch<PlanDetail>(
    `${BASE}/${encodeURIComponent(strategyId)}/plans/by-id/${encodeURIComponent(planId)}`,
  );
}

export async function previewPlanAdmission(
  strategyId: string,
  planId: string,
): Promise<AdmissionVerdict> {
  return apiFetch<AdmissionVerdict>(
    `${BASE}/${encodeURIComponent(strategyId)}/plans/${encodeURIComponent(planId)}/admission`,
    { method: "POST", json: {} },
  );
}

export async function fetchHostedPositions(
  strategyId: string,
  environment: string,
): Promise<HostedPositionList> {
  const search = new URLSearchParams({ environment });
  return apiFetch<HostedPositionList>(
    `${BASE}/${encodeURIComponent(strategyId)}/positions?${search.toString()}`,
  );
}

// ---------------------------------------------------------------------------
// B2.6a: owner-facing option-run operations
// ---------------------------------------------------------------------------

/** `environment` names the scope explicitly, so an unrecognised default mode is never read as live by the server. */
export async function fetchOptionRuns(strategyId: string, environment?: string): Promise<OptionRunList> {
  return apiFetch<OptionRunList>(`${BASE}/${encodeURIComponent(strategyId)}/option-runs${scoped(environment)}`);
}

export async function fetchOptionRun(
  strategyId: string,
  optionRunId: string,
  cache?: RequestCache,
  environment?: string,
): Promise<OptionRunDetail> {
  return apiFetch<OptionRunDetail>(
    `${BASE}/${encodeURIComponent(strategyId)}/option-runs/${encodeURIComponent(optionRunId)}${scoped(environment)}`,
    cache ? { cache } : undefined,
  );
}

export function fetchManualIntervention(strategyId: string, optionRunId: string, signal?: AbortSignal) {
  return apiFetch<ManualInterventionView>(
    `${BASE}/${encodeURIComponent(strategyId)}/option-runs/${encodeURIComponent(optionRunId)}/manual-intervention`,
    { cache: "no-store", signal },
  );
}

export function respondToManualIntervention(
  strategyId: string,
  optionRunId: string,
  action: ManualInterventionAction,
) {
  return apiFetch<ManualInterventionView>(
    `${BASE}/${encodeURIComponent(strategyId)}/option-runs/${encodeURIComponent(optionRunId)}/manual-intervention`,
    { method: "POST", json: action },
  );
}

export async function fetchOptionRunRepair(
  strategyId: string,
  optionRunId: string,
): Promise<OptionRunRepairAssessment> {
  return apiFetch<OptionRunRepairAssessment>(
    `${BASE}/${encodeURIComponent(strategyId)}/option-runs/${encodeURIComponent(optionRunId)}/repair`,
  );
}

/**
 * Apply one governed repair, pinned to the digest the operator read from the
 * assessment. A 409 names the refusal (e.g. the evidence changed underneath
 * the operator); the caller re-reads the assessment after either outcome.
 */
export async function submitOptionRunRepair(
  strategyId: string,
  optionRunId: string,
  payload: OptionRunRepairActionPayload,
): Promise<OptionRunRepairActionResult> {
  return apiFetch<OptionRunRepairActionResult>(
    `${BASE}/${encodeURIComponent(strategyId)}/option-runs/${encodeURIComponent(optionRunId)}/repair`,
    { method: "POST", json: payload },
  );
}

// ---------------------------------------------------------------------------
// B2.6b: owner-facing safe actions (cancel pending work, dead-submission
// disposition)
// ---------------------------------------------------------------------------

/**
 * A preview of exactly what "Cancel pending work" would act on, with a stable
 * `evidence_digest` the POST must carry. Never rendered as final until the
 * POST response is read.
 */
export async function fetchPendingWork(strategyId: string, environment?: string): Promise<PendingWorkPreview> {
  return apiFetch<PendingWorkPreview>(
    `${BASE}/${encodeURIComponent(strategyId)}/owner-actions/pending-work${scoped(environment)}`,
  );
}

/**
 * Cancel only the qualifying, exposure-increasing pending entry work named by
 * the preview's own digest. A 409 names the refusal (e.g. the preview's
 * evidence changed underneath the owner); the caller re-reads the preview
 * after either outcome.
 */
export async function cancelPendingWork(
  strategyId: string,
  payload: CancelPendingPayload,
  environment?: string,
): Promise<OwnerActionResult> {
  return apiFetch<OwnerActionResult>(
    `${BASE}/${encodeURIComponent(strategyId)}/owner-actions/cancel-pending${scoped(environment)}`,
    { method: "POST", json: payload },
  );
}

/**
 * Platform evidence for one unanswered plan-step submission, plus the ONLY
 * dispositions the server will accept for it. The owner never types an
 * outcome; they pick from `allowed_dispositions`.
 */
export async function fetchDeadSubmission(
  strategyId: string,
  planId: string,
  stepNo: number,
): Promise<DeadSubmissionEvidence> {
  return apiFetch<DeadSubmissionEvidence>(
    `${BASE}/${encodeURIComponent(strategyId)}/plans/${encodeURIComponent(planId)}/steps/${encodeURIComponent(String(stepNo))}/dead-submission`,
  );
}

/**
 * Record one allowed terminal disposition for a dead plan-step submission,
 * pinned to the digest read from `fetchDeadSubmission`. This resolves the
 * step so takeover/repair can proceed; it never sends an order itself.
 */
export async function resolveDeadSubmission(
  strategyId: string,
  planId: string,
  stepNo: number,
  payload: DeadSubmissionActionPayload,
): Promise<DeadSubmissionActionResult> {
  return apiFetch<DeadSubmissionActionResult>(
    `${BASE}/${encodeURIComponent(strategyId)}/plans/${encodeURIComponent(planId)}/steps/${encodeURIComponent(String(stepNo))}/dead-submission`,
    { method: "POST", json: payload },
  );
}

// ---------------------------------------------------------------------------
// B2.6b S2: owner-facing single-run governed exit (design §2, §5)
// ---------------------------------------------------------------------------

/**
 * The current owner-exit assessment for one option run: whether an in-flight
 * adjust or an unresolved protective stage blocks a new submission, THIS
 * stage's own close plan (shorts first, derived from the run's own confirmed
 * fills), and the digest the POST must carry.
 */
export async function fetchOptionExit(
  strategyId: string,
  optionRunId: string,
  signal?: AbortSignal,
): Promise<OptionExitAssessment> {
  return apiFetch<OptionExitAssessment>(
    `${BASE}/${encodeURIComponent(strategyId)}/option-runs/${encodeURIComponent(optionRunId)}/exit`,
    { signal },
  );
}

/**
 * Authorize the complete option-run exit using the digest from `fetchOptionExit`.
 * The server advances the stages. Read their progress through the GET route.
 */
export async function submitOptionExit(
  strategyId: string,
  optionRunId: string,
  payload: OptionExitActionPayload,
): Promise<OptionExitActionResult> {
  return apiFetch<OptionExitActionResult>(
    `${BASE}/${encodeURIComponent(strategyId)}/option-runs/${encodeURIComponent(optionRunId)}/exit`,
    { method: "POST", json: payload },
  );
}

// ---------------------------------------------------------------------------
// B2.6b S3: owner-facing flatten orchestration (design §3, §5)
// ---------------------------------------------------------------------------

/**
 * The latest flatten operation's own manifest and status for this strategy,
 * or `null` when no flatten has ever been started (the backend returns 404
 * `FLATTEN_OPERATION_NONE`), read the same way `fetchAdmissionPolicy`/
 * `fetchHostedSchedule` treat "no record yet".
 */
export async function fetchFlattenStatus(strategyId: string, environment?: string): Promise<FlattenOperationResult | null> {
  try {
    return await apiFetch<FlattenOperationResult>(
      `${BASE}/${encodeURIComponent(strategyId)}/owner-actions/flatten${scoped(environment)}`,
    );
  } catch (error) {
    if (error instanceof ApiClientError && error.status === 404) return null;
    throw error;
  }
}

/**
 * Start, or resume, the strategy-scoped flatten orchestration (design §3):
 * stop the evaluator first, cancel only qualifying pending entries, exit
 * option structures one at a time (shorts first), and close other positions
 * with governed reductions. This is never a whole-account liquidation. A 409
 * names the refusal (e.g. an active evaluation, or unresolved dead
 * submissions that must be disposed of first).
 */
export async function submitFlatten(
  strategyId: string,
  payload: FlattenActionPayload,
  environment?: string,
): Promise<FlattenOperationResult> {
  return apiFetch<FlattenOperationResult>(
    `${BASE}/${encodeURIComponent(strategyId)}/owner-actions/flatten${scoped(environment)}`,
    { method: "POST", json: payload },
  );
}

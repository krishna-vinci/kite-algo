"use client";

/**
 * Owner-facing "Options" operations view (B2.6a): the list of option runs for
 * this strategy, a per-run detail (edges, frozen policies, refusals, greeks,
 * P&L), a governed repair panel for stranded runs, and the four separated
 * controls.
 *
 * `coverage: "unknown"` on the list means the list is NOT complete. It is
 * never rendered as "no structures" — a short or empty list under unknown
 * coverage says so explicitly instead of going quiet.
 */

import { OwnerExitProgress, optionExitReady } from "@/features/strategies/components/exit-now-dialog";
import { ManualInterventionPanel } from "@/features/strategies/components/manual-intervention-panel";
import { OptionBackupStatus } from "@/features/strategies/components/option-backup-status";
import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import { ChevronDownIcon, ChevronRightIcon, Loader2Icon } from "lucide-react";
import { toast } from "sonner";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  useCancelPendingWork,
  useDeadSubmission,
  useFlattenStatus,
  useOptionExitAssessment,
  useOptionRun,
  useOptionRunRepairAssessment,
  useOptionRuns,
  usePendingWork,
  useResolveDeadSubmission,
  useSubmitFlatten,
  useSubmitOptionExit,
  useSubmitOptionRunRepair,
} from "@/features/strategies/hooks/use-hosted-strategies-queries";
import {
  deadSubmissionDispositionLabel,
  flattenDoneConditionLabel,
  flattenItemKindLabel,
  flattenItemLabel,
  flattenItemReasonCode,
  flattenItemStateLabel,
  flattenItemStateTone,
  flattenStatusLabel,
  formatTimestamp,
  hostedErrorMessage,
  hostedRefusalCode,
  hostedRefusalDeadSubmissionSteps,
  hostedRefusalProtectiveStages,
  optionLegStateLabel,
  optionLegStateTone,
  optionRunStatusLabel,
  optionRunStatusTone,
} from "@/features/strategies/lib/format";
import { refusalCode, withRefusalCopy } from "@/features/strategies/lib/request-text";
import { LIVE_MODE, type HostedScope } from "@/features/strategies/lib/modes";
import { plainWord } from "@/lib/format";
import type {
  DeadSubmissionDisposition,
  DeadSubmissionEvidence,
  FlattenDeadSubmissionStepRef,
  FlattenDoneConditions,
  FlattenManifestItem,
  FlattenOperationResult,
  FlattenStopView,
  OptionExitAssessment,
  OptionRun,
  OptionRunLeg,
  OptionRunRepairActionPayload,
  PendingWorkItem,
  ProtectionOwner,
} from "@/lib/hosted-strategies/types";

// ---------------------------------------------------------------------------
// Protection owner (design §5: option runs carry `protection_owner`)
// ---------------------------------------------------------------------------

/**
 * `null` is a neutral fact — no protective stage currently owns this run.
 * `{ state: "unknown" }` is NOT neutral: the platform could not read who (if
 * anyone) owns this run's protection, so it is shown as a warning, because new
 * exposure is blocked while ownership is unreadable.
 */
function ProtectionOwnerLine({ owner, optionRunId }: Readonly<{ owner: ProtectionOwner; optionRunId: string }>) {
  if (owner === null) {
    return (
      <p className="text-xs text-muted-foreground" data-testid={`protection-owner-none-${optionRunId}`}>
        Nothing is protecting this run.
      </p>
    );
  }
  if (!("owner_run_id" in owner)) {
    return (
      <Alert variant="destructive" data-testid={`protection-owner-unknown-${optionRunId}`}>
        <AlertTitle>Cannot tell what protects this run</AlertTitle>
        <AlertDescription>
          The app could not read what protects this run. New buying is paused until it can.
        </AlertDescription>
      </Alert>
    );
  }
  return (
    <p className="text-xs text-muted-foreground" data-testid={`protection-owner-info-${optionRunId}`}>
      Protected by: <span className="font-mono">{owner.owner_run_id.slice(0, 8)}…</span> ·{" "}
      {owner.owner_epoch} · {owner.action_state} · policy{" "}
      <span className="font-mono">{owner.policy_version.slice(0, 8)}…</span>
    </p>
  );
}

// ---------------------------------------------------------------------------
// Legs table
// ---------------------------------------------------------------------------

function OptionLegsTable({ legs }: Readonly<{ legs: OptionRunLeg[] }>) {
  if (legs.length === 0) {
    return <p className="text-sm text-muted-foreground">No legs recorded on this run.</p>;
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Symbol</TableHead>
          <TableHead>Side</TableHead>
          <TableHead>Part</TableHead>
          <TableHead>Size</TableHead>
          <TableHead>Wanted</TableHead>
          <TableHead>Held</TableHead>
          <TableHead>State</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {legs.map((leg) => (
          <TableRow key={leg.leg_id}>
            <TableCell className="font-mono text-xs">{leg.tradingsymbol}</TableCell>
            <TableCell className="text-sm">{leg.side}</TableCell>
            <TableCell className="text-sm text-muted-foreground">{leg.role ?? "—"}</TableCell>
            <TableCell className="text-sm">{leg.ratio}</TableCell>
            <TableCell className="text-sm">{leg.quantity}</TableCell>
            <TableCell className="text-sm">
              {leg.own_open_quantity === null ? (
                <span className="text-amber-600 dark:text-amber-400">unreadable</span>
              ) : (
                leg.own_open_quantity
              )}
            </TableCell>
            <TableCell className="text-sm">
              <span className={optionLegStateTone(leg.state)}>{optionLegStateLabel(leg.state)}</span>
              {leg.state === "pending" || leg.state === "failed" ? (
                <span aria-hidden className="ml-1">
                  {leg.state === "pending" ? "⏳" : "⚠"}
                </span>
              ) : null}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

// ---------------------------------------------------------------------------
// Run detail (edges, frozen policies, refusals, greeks, P&L)
// ---------------------------------------------------------------------------

function OptionRunDetailSection({
  strategyId,
  optionRunId,
  environment,
}: Readonly<{ strategyId: string; optionRunId: string; environment: HostedScope }>) {
  const detailQuery = useOptionRun(strategyId, optionRunId, environment);

  if (detailQuery.isLoading) {
    return <Skeleton className="h-24 w-full rounded-md" />;
  }
  if (detailQuery.isError || !detailQuery.data) {
    return (
      <Alert variant="destructive">
        <AlertTitle>Could not load run detail</AlertTitle>
        <AlertDescription>{hostedErrorMessage(detailQuery.error)}</AlertDescription>
      </Alert>
    );
  }

  const detail = detailQuery.data;

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h4 className="text-sm font-medium">What happened</h4>
        {detail.edges.length === 0 ? (
          <p className="mt-1 text-xs text-muted-foreground">Nothing recorded yet.</p>
        ) : (
          <ul className="mt-1 flex flex-col gap-1 text-xs">
            {detail.edges.map((edge, index) => (
              <li key={`${edge.plan_id}-${index}`} className="flex flex-wrap items-center gap-2">
                <Badge variant="outline">{edge.phase}</Badge>
                <span className="font-mono text-muted-foreground">{edge.plan_id}</span>
                <span className="text-muted-foreground">{formatTimestamp(edge.created_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div>
        <h4 className="text-sm font-medium">Rules for this run</h4>
        <dl className="mt-1 grid gap-2 text-xs sm:grid-cols-3">
          <div>
            <dt className="text-muted-foreground">Protection</dt>
            <dd>{detail.frozen.protection_policy ? JSON.stringify(detail.frozen.protection_policy) : "not declared"}</dd>
          </div>
          <div>
            <dt className="text-muted-foreground">Max loss</dt>
            <dd>{detail.frozen.max_loss ? JSON.stringify(detail.frozen.max_loss) : "not declared"}</dd>
          </div>
          <div>
            <dt className="text-muted-foreground">Expiry policy</dt>
            <dd>{detail.frozen.expiry_policy ?? "not declared"}</dd>
          </div>
        </dl>
      </div>
      <div>
        <h4 className="text-sm font-medium">Orders not placed</h4>
        {detail.refusals.length === 0 ? (
          <p className="mt-1 text-xs text-muted-foreground">No orders were refused for this run.</p>
        ) : (
          <ul className="mt-1 flex flex-col gap-1 text-xs">
            {detail.refusals.map((refusal) => (
              <li key={refusal.request_id}>
                {withRefusalCopy(refusal.refusal_code)}
                <span className="ml-1 text-muted-foreground">({formatTimestamp(refusal.at)})</span>
                <details className="inline-block align-top">
                  <summary className="ml-2 cursor-pointer text-muted-foreground">Details</summary>
                  <span className="font-mono">{refusalCode(refusal.refusal_code)}</span>
                </details>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <h4 className="text-sm font-medium">Greeks</h4>
          {detail.greeks.available ? (
            <p className="mt-1 text-xs">
              delta {detail.greeks.delta} · gamma {detail.greeks.gamma} · theta {detail.greeks.theta} · vega{" "}
              {detail.greeks.vega}
            </p>
          ) : (
            <p className="mt-1 text-xs text-muted-foreground">
              not available
            </p>
          )}
        </div>
        <div>
          <h4 className="text-sm font-medium">P&amp;L</h4>
          {detail.pnl.available ? (
            <p className="mt-1 text-xs">
              premium {detail.pnl.premium} · open profit or loss {detail.pnl.mtm}
            </p>
          ) : (
            <p className="mt-1 text-xs text-muted-foreground">
              not available
            </p>
          )}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Dead-submission disposition (B2.6b §4)
// ---------------------------------------------------------------------------

function DeadSubmissionEvidencePanel({ evidence }: Readonly<{ evidence: DeadSubmissionEvidence }>) {
  return (
    <dl className="grid gap-2 text-xs sm:grid-cols-2">
      <div>
        <dt className="text-muted-foreground">Trailing stop</dt>
        <dd>{evidence.trail_state}</dd>
      </div>
      <div>
        <dt className="text-muted-foreground">Source</dt>
        <dd>{evidence.source}</dd>
      </div>
      <div>
        <dt className="text-muted-foreground">Status</dt>
        <dd>{plainWord(evidence.status)}</dd>
      </div>
      <div>
        <dt className="text-muted-foreground">Filled quantity</dt>
        <dd>{evidence.filled_quantity ?? "—"}</dd>
      </div>
      <div>
        <dt className="text-muted-foreground">Remaining quantity</dt>
        <dd>{evidence.remaining_quantity ?? "—"}</dd>
      </div>
    </dl>
  );
}

/**
 * Resolve one unanswered plan-step submission. The owner never types an
 * outcome: only the `allowed_dispositions` the server names for THIS step's
 * own evidence are offered, and the POST is pinned to that evidence's digest.
 * Resolving it does not send an order; it lets takeover/repair proceed.
 */
export function ResolveDeadSubmissionDialog({
  strategyId,
  planId,
  stepNo,
  open,
  onOpenChange,
}: Readonly<{
  strategyId: string;
  planId: string;
  stepNo: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}>) {
  const evidenceQuery = useDeadSubmission(strategyId, planId, stepNo, open);
  const mutation = useResolveDeadSubmission(strategyId, planId, stepNo);
  const [disposition, setDisposition] = useState<DeadSubmissionDisposition | null>(null);
  const [reason, setReason] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);

  const evidence = evidenceQuery.data;

  function reset() {
    setDisposition(null);
    setReason("");
    setActionError(null);
  }

  async function confirm() {
    if (!evidence || !disposition) return;
    setActionError(null);
    try {
      await mutation.mutateAsync({
        evidence_digest: evidence.evidence_digest,
        disposition,
        reason: reason.trim(),
      });
      toast.success("Saved. You can now fix or close this run.");
      onOpenChange(false);
      reset();
    } catch (error) {
      setActionError(hostedErrorMessage(error));
    } finally {
      void evidenceQuery.refetch();
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(openState) => {
        onOpenChange(openState);
        if (!openState) setActionError(null);
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Mark an unknown order</DialogTitle>
          <DialogDescription>
            This records what you found in Kite for one order whose result is not known. It does not send any order. Choose from the outcomes below.
          </DialogDescription>
        </DialogHeader>
        {evidenceQuery.isLoading ? (
          <Skeleton className="h-24 w-full rounded-md" />
        ) : evidenceQuery.isError || !evidence ? (
          <Alert variant="destructive">
            <AlertTitle>Could not load this order&apos;s details</AlertTitle>
            <AlertDescription>{hostedErrorMessage(evidenceQuery.error)}</AlertDescription>
          </Alert>
        ) : (
          <>
            <DeadSubmissionEvidencePanel evidence={evidence} />
            {evidence.allowed_dispositions.length === 0 ? (
              <p className="text-xs text-muted-foreground">
                There is nothing to choose for this order yet.
              </p>
            ) : (
              <div className="flex flex-col gap-2">
                <p className="text-xs font-medium">Choose what happened to it:</p>
                <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="What happened">
                  {evidence.allowed_dispositions.map((option) => (
                    <Button
                      key={option}
                      type="button"
                      size="sm"
                      variant={disposition === option ? "default" : "outline"}
                      aria-pressed={disposition === option}
                      onClick={() => setDisposition(option)}
                      data-testid={`dead-submission-disposition-${option}`}
                    >
                      {deadSubmissionDispositionLabel(option)}
                    </Button>
                  ))}
                </div>
              </div>
            )}
            <Input
              aria-label="Reason"
              placeholder="Reason"
              value={reason}
              onChange={(event) => setReason(event.target.value)}
            />
          </>
        )}
        {actionError ? (
          <p className="text-xs text-destructive" data-testid="dead-submission-error">
            {actionError}
          </p>
        ) : null}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Close
          </Button>
          <Button
            onClick={confirm}
            disabled={!evidence || !disposition || !reason.trim() || mutation.isPending}
            data-testid="dead-submission-confirm"
          >
            {mutation.isPending ? <Loader2Icon className="size-3 animate-spin" aria-hidden /> : null}
            Save
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Repair panel
// ---------------------------------------------------------------------------

function OptionRunRepairPanel({
  strategyId,
  optionRunId,
}: Readonly<{ strategyId: string; optionRunId: string }>) {
  const assessmentQuery = useOptionRunRepairAssessment(strategyId, optionRunId);
  const mutation = useSubmitOptionRunRepair(strategyId, optionRunId);
  const [confirmAction, setConfirmAction] = useState<OptionRunRepairActionPayload["action"] | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [resolveStep, setResolveStep] = useState<{ planId: string; stepNo: number } | null>(null);

  const assessment = assessmentQuery.data;
  const unresolvedSteps = assessment?.unresolved_steps ?? [];

  async function confirm() {
    if (!assessment || !confirmAction) return;
    setActionError(null);
    try {
      await mutation.mutateAsync({ action: confirmAction, evidence_digest: assessment.evidence_digest });
      toast.success(
        confirmAction === "close_flat" ? "Run closed." : "Closing order sent.",
      );
      setConfirmAction(null);
    } catch (error) {
      setActionError(hostedErrorMessage(error));
    } finally {
      void assessmentQuery.refetch();
    }
  }

  return (
    <div className="flex flex-col gap-3 rounded-lg border p-3">
      <h4 className="text-sm font-medium">Fix this run</h4>
      {assessmentQuery.isLoading ? (
        <Skeleton className="h-16 w-full rounded-md" />
      ) : assessmentQuery.isError || !assessment ? (
        <Alert variant="destructive">
          <AlertTitle>Could not check this run</AlertTitle>
          <AlertDescription>{hostedErrorMessage(assessmentQuery.error)}</AlertDescription>
        </Alert>
      ) : (
        <>
          <p className="text-xs text-muted-foreground" data-testid={`option-repair-state-${optionRunId}`}>
            State: <span className="font-medium text-foreground">{plainWord(assessment.state).toLowerCase()}</span>
            {assessment.reason_code ? `. ${withRefusalCopy(assessment.reason_code)}` : ""}
          </p>
          {assessment.reasons.length > 0 ? (
            <ul className="list-disc pl-5 text-xs text-muted-foreground">
              {assessment.reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          ) : null}
          {assessment.state === "residual" && assessment.close_plan.length > 0 ? (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Symbol</TableHead>
                  <TableHead>Buy or sell</TableHead>
                  <TableHead>Qty</TableHead>
                  <TableHead>Product</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {assessment.close_plan.map((leg, index) => (
                  <TableRow key={`${leg.tradingsymbol}-${index}`}>
                    <TableCell className="font-mono text-xs">{leg.tradingsymbol}</TableCell>
                    <TableCell className="text-sm">{leg.transaction_type}</TableCell>
                    <TableCell className="text-sm">{leg.quantity}</TableCell>
                    <TableCell className="text-sm text-muted-foreground">{leg.product ?? "—"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          ) : null}
          <div className="flex flex-wrap items-center gap-2">
            {assessment.state === "flat" ? (
              <Button
                size="sm"
                onClick={() => setConfirmAction("close_flat")}
                disabled={mutation.isPending}
              >
                Mark as closed
              </Button>
            ) : null}
            {assessment.state === "residual" ? (
              <Button
                size="sm"
                onClick={() => setConfirmAction("close_residual")}
                disabled={mutation.isPending}
              >
                Close what is left
              </Button>
            ) : null}
            {assessment.state === "ambiguous" || assessment.state === "not_repairable" ? (
              <p className="text-xs text-muted-foreground">
                No repair action is available while this run&apos;s state is {plainWord(assessment.state).toLowerCase()}.
              </p>
            ) : null}
          </div>
          {unresolvedSteps.length > 0 ? (
            <div
              className="flex flex-col gap-2 border-t pt-3"
              data-testid={`option-resolve-dead-submission-${optionRunId}`}
            >
              <h5 className="text-xs font-medium">{unresolvedSteps.length > 1 ? "Orders with unknown results" : "Order with unknown result"}</h5>
              <p className="text-xs text-muted-foreground">
                This run may still have an order in progress. If an order below never reached Kite, or is already finished there, mark it so you can fix or close this run. This does not send any order.
              </p>
              <div className="flex flex-col gap-2">
                {unresolvedSteps.map((step) => (
                  <div
                    key={`${step.plan_id}-${step.step_no}`}
                    className="flex flex-wrap items-center gap-2 text-xs"
                  >
                    <span className="font-mono">
                      {step.plan_id} · step {step.step_no}
                    </span>
                    <span className="text-muted-foreground">{step.state || "unreadable"}</span>
                    <span className="font-mono text-muted-foreground">{step.order_id ?? "—"}</span>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => setResolveStep({ planId: step.plan_id, stepNo: step.step_no })}
                      data-testid={`option-resolve-dead-submission-trigger-${step.plan_id}-${step.step_no}`}
                    >
                      Mark an unknown order
                    </Button>
                  </div>
                ))}
              </div>
              {resolveStep ? (
                <ResolveDeadSubmissionDialog
                  strategyId={strategyId}
                  planId={resolveStep.planId}
                  stepNo={resolveStep.stepNo}
                  open
                  onOpenChange={(openState) => {
                    if (!openState) setResolveStep(null);
                  }}
                />
              ) : null}
            </div>
          ) : null}
          {actionError ? (
            <p className="text-xs text-destructive" data-testid="option-repair-error">
              {actionError}
            </p>
          ) : null}
        </>
      )}
      <Dialog
        open={confirmAction !== null}
        onOpenChange={(openState) => {
          if (!openState) setConfirmAction(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {confirmAction === "close_flat" ? "Mark this run as closed?" : "Send the closing order?"}
            </DialogTitle>
            <DialogDescription>
              {confirmAction === "close_flat"
                ? "Its fills show nothing left open. Confirming marks the run as closed. No orders are sent."
                : "This sends the closing orders listed below."}
            </DialogDescription>
          </DialogHeader>
          {confirmAction === "close_residual" && assessment ? (
            <ul className="flex flex-col gap-1 text-xs">
              {assessment.close_plan.map((leg, index) => (
                <li key={`${leg.tradingsymbol}-${index}`} className="font-mono">
                  {leg.transaction_type} {leg.quantity} × {leg.tradingsymbol}
                </li>
              ))}
            </ul>
          ) : null}
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmAction(null)}>
              Cancel
            </Button>
            <Button onClick={confirm} disabled={mutation.isPending}>
              {mutation.isPending ? <Loader2Icon className="size-3 animate-spin" aria-hidden /> : null}
              Confirm
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Exit structure (B2.6b S2 — single-run governed exit, design §2)
// ---------------------------------------------------------------------------

function OptionExitClosePlanTable({ legs }: Readonly<{ legs: OptionExitAssessment["close_plan"] }>) {
  if (legs.length === 0) {
    return <p className="text-xs text-muted-foreground">Its fills show nothing left to close.</p>;
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Symbol</TableHead>
          <TableHead>Buy or sell</TableHead>
          <TableHead>Qty</TableHead>
          <TableHead>Product</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {legs.map((leg, index) => (
          <TableRow key={`${leg.tradingsymbol}-${index}`}>
            <TableCell className="font-mono text-xs">{leg.tradingsymbol}</TableCell>
            <TableCell className="text-sm">{leg.transaction_type}</TableCell>
            <TableCell className="text-sm">{leg.quantity}</TableCell>
            <TableCell className="text-sm text-muted-foreground">{leg.product ?? "—"}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function OptionRunExitPanel({
  strategyId,
  optionRunId,
}: Readonly<{ strategyId: string; optionRunId: string }>) {
  const [open, setOpen] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const assessmentQuery = useOptionExitAssessment(strategyId, optionRunId, open, submitted);
  const mutation = useSubmitOptionExit(strategyId, optionRunId);
  const [actionError, setActionError] = useState<string | null>(null);

  const assessment = assessmentQuery.data;
  const tracking = submitted || Boolean(assessment?.action_id) || assessment?.stage === "done";

  async function confirmExit() {
    if (!assessment || tracking || !optionExitReady(assessment) || mutation.isPending) return;
    setActionError(null);
    try {
      const result = await mutation.mutateAsync({ evidence_digest: assessment.evidence_digest, reason: "owner_exit" });
      if (result.action_id) setSubmitted(true);
      if (result.status === "blocked") {
        setActionError(result.refusal ? withRefusalCopy(result.refusal) : "The exit needs your attention.");
      }
    } catch (error) {
      setActionError(hostedErrorMessage(error));
      void assessmentQuery.refetch();
    }
  }

  return (
    <div className="flex flex-col gap-3 rounded-lg border p-3">
      <h4 className="text-sm font-medium">Close this options position</h4>
      <p className="text-xs text-muted-foreground">
        Sold options are bought back first. The protective options are sold only after that, so it can take more than one step.
      </p>
      <Button
        size="sm"
        variant="outline"
        onClick={() => setOpen(true)}
        data-testid={`option-exit-structure-trigger-${optionRunId}`}
      >
        Close this options position
      </Button>
      <Dialog
        open={open}
        onOpenChange={(openState) => {
          setOpen(openState);
          if (!openState) setActionError(null);
        }}
      >
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>Close this options position?</DialogTitle>
            <DialogDescription>
              One confirmation starts the entire exit. The app confirms the short fills before it sells the hedges.
            </DialogDescription>
          </DialogHeader>
          {assessmentQuery.isLoading ? (
            <Skeleton className="h-24 w-full rounded-md" />
          ) : assessmentQuery.isError || !assessment ? (
            <Alert variant="destructive">
              <AlertTitle>Could not check whether this can be closed</AlertTitle>
              <AlertDescription>{hostedErrorMessage(assessmentQuery.error)}</AlertDescription>
            </Alert>
          ) : (
            <>
              {assessment.protective_stage_state !== "resolved" ? (
                <Alert variant="destructive" data-testid="option-exit-structure-protective-unresolved">
                  <AlertTitle>Protective exit not finished</AlertTitle>
                  <AlertDescription>{withRefusalCopy("OPTION_PROTECTIVE_EXIT_UNRESOLVED")}</AlertDescription>
                </Alert>
              ) : null}
              {assessment.adjust_owner_state !== "finished" ? (
                <Alert variant="destructive" data-testid="option-exit-structure-adjust-in-flight">
                  <AlertTitle>Change in progress</AlertTitle>
                  <AlertDescription>{withRefusalCopy("OPTION_RUN_ADJUST_IN_FLIGHT")}</AlertDescription>
                </Alert>
              ) : null}
              {assessment.state === "ambiguous" ? (
                <Alert variant="destructive" data-testid="option-exit-structure-ambiguous">
                  <AlertTitle>Cannot tell what is held</AlertTitle>
                  <AlertDescription>{withRefusalCopy("OPTION_RUN_EVIDENCE_AMBIGUOUS")}</AlertDescription>
                </Alert>
              ) : null}
              {assessment.reason_code ? (
                <p className="text-xs text-muted-foreground">{withRefusalCopy(assessment.reason_code)}</p>
              ) : null}
              {assessment.reasons && assessment.reasons.length > 0 ? (
                <ul className="list-disc pl-5 text-xs text-muted-foreground">
                  {assessment.reasons.map((reason) => (
                    <li key={reason}>{reason}</li>
                  ))}
                </ul>
              ) : null}
              {tracking ? (
                <OwnerExitProgress assessment={assessment} />
              ) : (
                <div>
                  <h5 className="text-xs font-medium">First orders</h5>
                  <OptionExitClosePlanTable legs={assessment.close_plan} />
                </div>
              )}
            </>
          )}
          {actionError ? (
            <p className="text-xs text-destructive" data-testid={`option-exit-structure-error-${optionRunId}`}>
              {actionError}
            </p>
          ) : null}
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Close
            </Button>
            {!tracking ? (
              <Button
                onClick={() => void confirmExit()}
                disabled={!optionExitReady(assessment) || assessmentQuery.isError || mutation.isPending}
                data-testid="option-exit-structure-confirm"
              >
                {mutation.isPending ? <Loader2Icon className="size-3 animate-spin" aria-hidden /> : null}
                Confirm
              </Button>
            ) : null}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

// ---------------------------------------------------------------------------
// One run card
// ---------------------------------------------------------------------------

function OptionRunCard({
  strategyId,
  run,
  showIntervention,
  environment,
}: Readonly<{ strategyId: string; run: OptionRun; showIntervention: boolean; environment: HostedScope }>) {
  const [open, setOpen] = useState(false);

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <CardTitle className="font-mono text-sm">{run.option_run_id}</CardTitle>
            <span
              className={`inline-flex rounded-full border px-2 py-0.5 text-xs font-medium ${optionRunStatusTone(run.status)}`}
              data-testid={`option-run-status-${run.option_run_id}`}
            >
              {optionRunStatusLabel(run.status)}
            </span>
            <Badge variant="outline">gen {run.structure_generation}</Badge>
          </div>
          <Button
            size="sm"
            variant="ghost"
            aria-expanded={open}
            aria-controls={`option-run-detail-${run.option_run_id}`}
            onClick={() => setOpen((value) => !value)}
          >
            {open ? (
              <ChevronDownIcon className="size-4" aria-hidden />
            ) : (
              <ChevronRightIcon className="size-4" aria-hidden />
            )}
            Details
          </Button>
        </div>
        <CardDescription>
          {run.underlying} · {run.expiry} · {run.product}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {run.protective_exit_unresolved ? (
          <Alert variant="destructive" data-testid={`option-run-protective-warning-${run.option_run_id}`}>
            <AlertTitle>Protective exit not finished</AlertTitle>
            <AlertDescription>
              This run&apos;s protective exit is not finished. Treat it as unprotected until it is.
            </AlertDescription>
          </Alert>
        ) : null}
        {run.coverage === "unknown" ? (
          <p className="text-xs text-amber-600 dark:text-amber-400">
            The app could not check every part of this run, so the list below may be incomplete.
          </p>
        ) : null}
        <ProtectionOwnerLine owner={run.protection_owner} optionRunId={run.option_run_id} />
        <p className="text-xs text-muted-foreground">
          Backup protection · <OptionBackupStatus protection={run.backup_protection} />
        </p>
        <OptionLegsTable legs={run.legs} />
        {open ? (
          <div id={`option-run-detail-${run.option_run_id}`} className="flex flex-col gap-4 border-t pt-4">
            <OptionRunDetailSection strategyId={strategyId} optionRunId={run.option_run_id} environment={environment} />
            {showIntervention ? (
              <ManualInterventionPanel strategyId={strategyId} optionRunId={run.option_run_id} run={run}
                environment={environment} />
            ) : null}
            <OptionRunExitPanel strategyId={strategyId} optionRunId={run.option_run_id} />
            {run.repairable ? (
              <OptionRunRepairPanel strategyId={strategyId} optionRunId={run.option_run_id} />
            ) : null}
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Coverage warning
// ---------------------------------------------------------------------------

function OptionRunsCoverageWarning({ coverageReason }: Readonly<{ coverageReason: string }>) {
  return (
    <Alert variant="destructive" data-testid="option-runs-coverage-warning">
      <AlertTitle>This list may be incomplete</AlertTitle>
      <AlertDescription>
        {coverageReason === "option_backup_inventory_truncated" ? (
          <span>Some runs with possible backup protection are missing from this list.</span>
        ) : <span>
          The app could not read every options position for this strategy
          {coverageReason ? ` (${coverageReason})` : ""}. A short or empty list does not mean nothing is open. Try again, or check Kite.
        </span>}
      </AlertDescription>
    </Alert>
  );
}

// ---------------------------------------------------------------------------
// Cancel waiting orders (B2.6b §1)
// ---------------------------------------------------------------------------

function PendingWorkPreviewTable({ items }: Readonly<{ items: PendingWorkItem[] }>) {
  const eligible = items.filter((item) => item.eligibility === "eligible");
  const ineligible = items.filter((item) => item.eligibility !== "eligible");
  return (
    <div className="flex flex-col gap-4">
      <p className="text-xs text-muted-foreground">
        Protective orders and orders that close a position are never cancelled here.
      </p>
      <div>
        <h5 className="text-xs font-medium">Can be cancelled ({eligible.length})</h5>
        {eligible.length === 0 ? (
          <p className="mt-1 text-xs text-muted-foreground">
            No waiting buy orders can be cancelled.
          </p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Order</TableHead>
                <TableHead>Kite order id</TableHead>
                <TableHead>Left</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {eligible.map((item) => (
                <TableRow key={`${item.plan_id}-${item.step_no}`} data-testid="pending-work-eligible-row">
                  <TableCell className="font-mono text-xs">
                    {item.plan_id} · step {item.step_no}
                  </TableCell>
                  <TableCell className="font-mono text-xs">{item.order_id ?? "—"}</TableCell>
                  <TableCell className="text-sm">{item.remaining_quantity ?? "—"}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </div>
      <div>
        <h5 className="text-xs font-medium">Cannot be cancelled ({ineligible.length})</h5>
        {ineligible.length === 0 ? (
          <p className="mt-1 text-xs text-muted-foreground">All of them can be cancelled.</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Order</TableHead>
                <TableHead>Kite order id</TableHead>
                <TableHead>Left</TableHead>
                <TableHead>Reason</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {ineligible.map((item) => (
                <TableRow key={`${item.plan_id}-${item.step_no}`} data-testid="pending-work-ineligible-row">
                  <TableCell className="font-mono text-xs">
                    {item.plan_id} · step {item.step_no}
                  </TableCell>
                  <TableCell className="font-mono text-xs">{item.order_id ?? "—"}</TableCell>
                  <TableCell className="text-sm">{item.remaining_quantity ?? "—"}</TableCell>
                  <TableCell className="text-xs text-muted-foreground">
                    {item.reason_code ? withRefusalCopy(item.reason_code) : "Cannot be cancelled."}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </div>
    </div>
  );
}

export function CancelPendingWorkControl({ environment, ...rest }: Readonly<{ strategyId: string; environment: HostedScope }>) {
  // A new book is a new control: the open dialog, its preview and any error never carry over.
  return <CancelPendingWorkDialog key={environment} environment={environment} {...rest} />;
}

function CancelPendingWorkDialog({ strategyId, environment }: Readonly<{ strategyId: string; environment: HostedScope }>) {
  const [open, setOpen] = useState(false);
  const previewQuery = usePendingWork(strategyId, open, environment);
  const mutation = useCancelPendingWork(strategyId, environment);
  const [actionError, setActionError] = useState<string | null>(null);
  const [promptRefresh, setPromptRefresh] = useState(false);

  const preview = previewQuery.data;
  const coverageUnknown = preview?.coverage === "unknown";
  const eligibleCount = preview?.items.filter((item) => item.eligibility === "eligible").length ?? 0;
  const confirmDisabled = mutation.isPending || !preview || coverageUnknown || eligibleCount === 0;

  async function confirmCancel() {
    if (!preview) return;
    setActionError(null);
    setPromptRefresh(false);
    try {
      await mutation.mutateAsync({ evidence_digest: preview.evidence_digest, reason: "owner_cancel" });
      toast.success("Cancel sent for the waiting orders.");
      setOpen(false);
    } catch (error) {
      setActionError(hostedErrorMessage(error));
      setPromptRefresh(hostedRefusalCode(error) === "CANCEL_EVIDENCE_CHANGED");
    } finally {
      void previewQuery.refetch();
    }
  }

  return (
    <>
      <Button
        size="sm"
        variant="outline"
        onClick={() => setOpen(true)}
        data-testid="option-control-cancel-pending"
      >
        Cancel waiting orders
      </Button>
      <Dialog
        open={open}
        onOpenChange={(openState) => {
          setOpen(openState);
          if (!openState) {
            setActionError(null);
            setPromptRefresh(false);
          }
        }}
      >
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>Cancel waiting orders</DialogTitle>
            <DialogDescription>
              Cancels only the buy orders this strategy has waiting in its {environment === LIVE_MODE ? "real-money" : "practice"} book. Protective orders and orders that close a position are never cancelled here.
            </DialogDescription>
          </DialogHeader>
          {previewQuery.isLoading ? (
            <Skeleton className="h-24 w-full rounded-md" />
          ) : previewQuery.isError || !preview ? (
            <Alert variant="destructive">
              <AlertTitle>Could not load the list</AlertTitle>
              <AlertDescription>{hostedErrorMessage(previewQuery.error)}</AlertDescription>
            </Alert>
          ) : (
            <>
              {coverageUnknown ? (
                <Alert variant="destructive" data-testid="pending-work-coverage-warning">
                  <AlertTitle>Cannot tell if the list is complete</AlertTitle>
                  <AlertDescription>
                    The app could not read every order, so cancelling is off until it can.
                  </AlertDescription>
                </Alert>
              ) : null}
              <PendingWorkPreviewTable items={preview.items} />
            </>
          )}
          {actionError ? (
            <div className="flex flex-col gap-2" data-testid="cancel-pending-error">
              <p className="text-xs text-destructive">{actionError}</p>
              {promptRefresh ? (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => void previewQuery.refetch()}
                  data-testid="cancel-pending-refresh"
                >
                  Refresh the list
                </Button>
              ) : null}
            </div>
          ) : null}
          {!coverageUnknown && preview && eligibleCount === 0 ? (
            <p className="text-xs text-muted-foreground">Nothing to cancel right now.</p>
          ) : null}
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Close
            </Button>
            <Button onClick={confirmCancel} disabled={confirmDisabled} data-testid="cancel-pending-confirm">
              {mutation.isPending ? <Loader2Icon className="size-3 animate-spin" aria-hidden /> : null}
              Confirm
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

// ---------------------------------------------------------------------------
// Flatten (B2.6b S3, design §3)
// ---------------------------------------------------------------------------

/** What the owner should do next for one blocked manifest item, by its kind. */
function blockedItemGuidance(item: FlattenManifestItem): ReactNode {
  if (item.kind === "option_exit") {
    return (
      <span className="text-foreground">
        Open this run&apos;s <span className="font-medium">Details</span>, then use{" "}
        <span className="font-medium">Close this options position</span> (or mark its unknown order) below.
      </span>
    );
  }
  if (item.kind === "cancel_pending") {
    return (
      <span className="text-foreground">
        Review this order through <span className="font-medium">Cancel waiting orders</span> above.
      </span>
    );
  }
  if (item.kind === "nonoption_reduction") {
    return <span className="text-foreground">Check the reason above before selling everything again.</span>;
  }
  return null;
}

function FlattenManifestTable({ items }: Readonly<{ items: FlattenManifestItem[] }>) {
  if (items.length === 0) {
    return <p className="text-xs text-muted-foreground">Nothing to close yet.</p>;
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Item</TableHead>
          <TableHead>Type</TableHead>
          <TableHead>State</TableHead>
          <TableHead>Left, and why</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {items.map((item) => {
          const reasonCode = flattenItemReasonCode(item);
          const detail = item.detail ?? {};
          const quantity = "quantity_left" in detail ? detail.quantity_left
            : item.kind === "nonoption_reduction" ? detail.remaining_quantity : undefined;
          const reason = typeof detail.reason === "string" && detail.reason ? detail.reason : null;
          const legs = Array.isArray(detail.stage_items) ? (detail.stage_items as Record<string, unknown>[]) : [];
          return (
            <TableRow key={item.key} data-testid="flatten-manifest-row">
              <TableCell className="text-sm">
                <div className="flex flex-col">
                  <span>{flattenItemLabel(item)}</span>
                  <span className="font-mono text-xs text-muted-foreground">{item.key}</span>
                </div>
              </TableCell>
              <TableCell className="text-xs text-muted-foreground">{flattenItemKindLabel(item.kind)}</TableCell>
              <TableCell>
                <span
                  className={`inline-flex rounded-full border px-2 py-0.5 text-xs font-medium ${flattenItemStateTone(item.state)}`}
                >
                  {flattenItemStateLabel(item.state)}
                </span>
              </TableCell>
              <TableCell className="min-w-36 whitespace-normal text-xs text-muted-foreground">
                {quantity === null || typeof quantity === "number"
                  ? <p>Quantity left: {quantity ?? "Unknown"}</p> : null}
                {item.state === "blocked" ? (
                  <div className="flex flex-col gap-1" data-testid={`flatten-item-blocked-${item.key}`}>
                    <span>{reason ?? (reasonCode ? withRefusalCopy(reasonCode) : "Blocked.")}</span>
                    {blockedItemGuidance(item)}
                  </div>
                ) : reason && <p>{reason}</p>}
                {legs.length > 0 && (
                  <ul className="space-y-1">
                    {legs.map((leg, index) => typeof leg?.tradingsymbol === "string" && (
                      <li key={`${leg.tradingsymbol}:${index}`} className="break-words">
                        <span className="font-medium">{leg.tradingsymbol}</span>
                        {typeof leg.quantity_left === "number" ? ` · ${leg.quantity_left} left` : " · Quantity left unknown"}
                        {typeof leg.reason === "string" && leg.reason && <span className="block">{leg.reason}</span>}
                      </li>
                    ))}
                  </ul>
                )}
                {quantity === undefined && !reason && item.state !== "blocked" && !legs.length && "—"}
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}

/** The evaluator-stop half of a flatten operation (design §3 step 1). */
function FlattenStopSummary({ stop }: Readonly<{ stop: FlattenStopView | null | undefined }>) {
  if (!stop) return null;
  return (
    <p className="text-xs text-muted-foreground" data-testid="flatten-stop-state">
      Strategy stopped:{" "}
      <span className="font-medium text-foreground">{stop.requested ? "requested" : "not requested"}</span> ·
      {plainWord(stop.state).toLowerCase()}
      {stop.jobs.length > 0 ? ` · ${stop.jobs.length} run(s)` : ""}
      {stop.reason ? ` · ${plainWord(stop.reason)}` : ""}
    </p>
  );
}

/** The checklist flatten's own `done` proof requires (design §3, "Done means…"). */
function FlattenDoneConditionsList({
  doneConditions,
  missing,
}: Readonly<{ doneConditions: FlattenDoneConditions | null | undefined; missing: string[] }>) {
  if (!doneConditions) return null;
  const entries = Object.entries(doneConditions);
  if (entries.length === 0) return null;
  return (
    <div className="flex flex-col gap-1" data-testid="flatten-done-conditions">
      <h5 className="text-xs font-medium">Done when</h5>
      <ul className="flex flex-col gap-0.5 text-xs">
        {entries.map(([key, met]) => (
          <li key={key} className="flex items-center gap-2">
            <span
              aria-hidden
              className={met ? "text-emerald-600 dark:text-emerald-400" : "text-muted-foreground"}
            >
              {met ? "✓" : "○"}
            </span>
            <span className={met ? "" : "text-muted-foreground"}>{flattenDoneConditionLabel(key)}</span>
          </li>
        ))}
      </ul>
      {missing.length > 0 ? (
        <p className="text-xs text-muted-foreground" data-testid="flatten-missing">
          Still to do: {missing.map((key) => flattenDoneConditionLabel(key)).join(", ")}
        </p>
      ) : null}
    </div>
  );
}

/**
 * Strategy-scoped flatten orchestration (design §3): stops the evaluator
 * first, cancels only eligible pending entries, exits option structures one
 * at a time (shorts first), and closes other positions with governed
 * reductions. This is never a whole-account liquidation. A fresh flatten
 * needs the owner to type the strategy's own name; resuming an already
 * confirmed, blocked operation does not re-prompt for it.
 */
export function FlattenControl({ environment, ...rest }: Readonly<{
  strategyId: string;
  strategyName: string;
  /** The exact book this sells from. It is sent with both the status read and the sell. */
  environment: HostedScope;
}>) {
  // A new book is a new control: a typed name, a progress list or an open dialog never retargets.
  return <FlattenDialog key={environment} environment={environment} {...rest} />;
}

function FlattenDialog({
  strategyId,
  strategyName,
  environment,
}: Readonly<{ strategyId: string; strategyName: string; environment: HostedScope }>) {
  const live = environment === LIVE_MODE;
  const [open, setOpen] = useState(false);
  const [confirmText, setConfirmText] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [unresolvedSteps, setUnresolvedSteps] = useState<FlattenDeadSubmissionStepRef[]>([]);
  const [protectiveStages, setProtectiveStages] = useState<unknown[]>([]);
  const [result, setResult] = useState<FlattenOperationResult | null>(null);

  const statusQuery = useFlattenStatus(strategyId, open, environment);
  const mutation = useSubmitFlatten(strategyId, environment);

  useEffect(() => {
    if (statusQuery.data) setResult(statusQuery.data);
  }, [statusQuery.data]);

  const items = result?.items ?? [];
  const missing = result?.missing ?? [];
  const nameLoaded = strategyName.trim().length > 0;
  const confirmed = nameLoaded && confirmText.trim() === strategyName.trim();

  function reset() {
    setConfirmText("");
    setActionError(null);
    setUnresolvedSteps([]);
    setProtectiveStages([]);
  }

  async function runFlatten() {
    setActionError(null);
    setUnresolvedSteps([]);
    setProtectiveStages([]);
    try {
      const response = await mutation.mutateAsync({ reason: "owner_flatten", stop_evaluator: true });
      setResult(response);
      toast.success(
        response.status === "complete"
          ? "Done. This strategy holds nothing and has no open orders."
          : "Closing has started. Watch the progress here.",
      );
      setConfirmText("");
    } catch (error) {
      const code = hostedRefusalCode(error);
      if (code === "DEAD_SUBMISSION_UNRESOLVED") {
        setUnresolvedSteps(hostedRefusalDeadSubmissionSteps(error));
        setProtectiveStages(hostedRefusalProtectiveStages(error));
      }
      setActionError(hostedErrorMessage(error));
    } finally {
      void statusQuery.refetch();
    }
  }

  return (
    <>
      <Button
        variant="outline"
        className="text-loss hover:text-loss"
        onClick={() => setOpen(true)}
        data-testid="option-control-flatten"
      >
        Sell everything it holds
      </Button>
      <Dialog
        open={open}
        onOpenChange={(openState) => {
          setOpen(openState);
          if (!openState) setActionError(null);
        }}
      >
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>Sell everything this strategy holds?</DialogTitle>
            <DialogDescription>
              {live ? (
                <span className="font-medium text-live">This sends real orders to Kite from your real-money account. </span>
              ) : (
                <span className="font-medium">Practice only: this changes the practice book and sends no real orders. </span>
              )}
              It sells or buys back only what this strategy holds. Your own shares and your other
              strategies are not touched.
            </DialogDescription>
          </DialogHeader>
          <ul className="list-disc pl-5 text-xs text-muted-foreground">
            <li>First, the strategy is stopped so it cannot place new orders.</li>
            <li>Its open buy orders are cancelled. Orders that protect or close a position stay.</li>
            <li>Options trades are closed one at a time, sold options first.</li>
            <li>Then shares and futures are closed. It may take a minute, and you can watch each one here.</li>
          </ul>

          {result && items.length > 0 ? (
            <div className="flex flex-col gap-2">
              <div className="flex items-center justify-between">
                <h5 className="text-xs font-medium">Progress</h5>
                <span
                  className={`inline-flex rounded-full border px-2 py-0.5 text-xs font-medium ${flattenItemStateTone(
                    result.status === "complete" ? "done" : result.status === "blocked" ? "blocked" : "in_progress",
                  )}`}
                  data-testid="flatten-status"
                >
                  {flattenStatusLabel(result.status)}
                </span>
              </div>
              <FlattenManifestTable items={items} />
            </div>
          ) : null}

          {result ? <FlattenStopSummary stop={result.stop} /> : null}
          {result ? <FlattenDoneConditionsList doneConditions={result.done_conditions} missing={missing} /> : null}

          {result && (result.status === "in_progress" || result.status === "accepted") ? (
            <p className="text-xs text-muted-foreground" data-testid="flatten-running-note">
              Still working. This list updates by itself until everything is closed.
            </p>
          ) : null}

          {!result || result.status === "blocked" ? (
            result && result.status === "blocked" ? (
              <p className="text-xs text-muted-foreground">
                It stopped at the items above. Fix what each one says, then continue. What is already closed stays closed.
              </p>
            ) : (
              <div className="flex flex-col gap-2">
                <p className="text-xs text-muted-foreground">
                  To confirm, type the strategy&apos;s name:{" "}
                  <span className="font-mono text-foreground">
                    {nameLoaded ? strategyName : "loading…"}
                  </span>
                  .
                </p>
                <Input
                  aria-label="Type the strategy name to confirm"
                  placeholder={nameLoaded ? strategyName : ""}
                  value={confirmText}
                  onChange={(event) => setConfirmText(event.target.value)}
                  disabled={!nameLoaded}
                  data-testid="flatten-confirm-name-input"
                />
              </div>
            )
          ) : null}

          {unresolvedSteps.length > 0 || protectiveStages.length > 0 ? (
            <div
              className="flex flex-col gap-2 rounded-md border border-destructive/40 p-2"
              data-testid="flatten-unresolved-steps"
            >
              <p className="text-xs font-medium text-destructive">
                {withRefusalCopy("DEAD_SUBMISSION_UNRESOLVED")}
              </p>
              {unresolvedSteps.length > 0 ? (
                <div>
                  <p className="text-xs font-medium">Orders to check:</p>
                  <ul className="list-disc pl-5 text-xs">
                    {unresolvedSteps.map((step) => (
                      <li key={`${step.plan_id}-${step.step_no}`} className="font-mono">
                        {step.plan_id} · step {step.step_no}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
              {protectiveStages.length > 0 ? (
                <div data-testid="flatten-protective-stages">
                  <p className="text-xs font-medium">Protective orders still open:</p>
                  <ul className="list-disc pl-5 text-xs">
                    {protectiveStages.map((stage, index) => (
                      <li key={index} className="font-mono break-all">
                        {typeof stage === "string" ? stage : JSON.stringify(stage)}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>
          ) : null}

          {actionError ? (
            <p className="text-xs text-destructive" data-testid="flatten-error">
              {actionError}
            </p>
          ) : null}

          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Go back
            </Button>
            {result && result.status === "blocked" ? (
              <Button onClick={runFlatten} disabled={mutation.isPending} data-testid="flatten-resume">
                {mutation.isPending ? <Loader2Icon className="size-3 animate-spin" aria-hidden /> : null}
                Continue closing
              </Button>
            ) : result && result.status === "complete" ? (
              <Button variant="outline" onClick={() => setResult(null)} data-testid="flatten-restart">
                Close again
              </Button>
            ) : !result ? (
              <Button
                variant="destructive"
                onClick={runFlatten}
                disabled={!confirmed || mutation.isPending}
                data-testid="flatten-confirm"
              >
                {mutation.isPending ? <Loader2Icon className="size-3 animate-spin" aria-hidden /> : null}
                Sell everything
              </Button>
            ) : null}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

// ---------------------------------------------------------------------------
// Top-level panel
// ---------------------------------------------------------------------------

export function HostedOptionsPanel({ strategyId, environment, interventionRunId }: Readonly<{
  strategyId: string;
  /** The book these positions, details and actions are read for. Real orders only in the live book. */
  environment: HostedScope;
  /** A run the page already shows its own intervention panel for. */
  interventionRunId?: string;
}>) {
  const live = environment === LIVE_MODE;
  const runsQuery = useOptionRuns(strategyId, environment);
  const runs = runsQuery.data?.runs ?? [];
  const coverage = runsQuery.data?.coverage;

  return (
    <div className="flex flex-col gap-6" key={environment}>
      <p className="text-xs text-muted-foreground" data-testid="option-runs-scope">
        Showing <span className={live ? "font-medium text-live" : "font-medium"}>{live ? "real-money" : "practice"}</span> positions.
      </p>
      {runsQuery.isLoading ? (
        <Skeleton className="h-24 w-full rounded-md" />
      ) : runsQuery.isError ? (
        <Alert variant="destructive">
          <AlertTitle>Could not load options positions</AlertTitle>
          <AlertDescription>{hostedErrorMessage(runsQuery.error)}</AlertDescription>
        </Alert>
      ) : (
        <>
          {coverage === "unknown" ? (
            <OptionRunsCoverageWarning coverageReason={runsQuery.data?.coverage_reason ?? ""} />
          ) : null}
          {runs.length === 0 && coverage !== "unknown" ? (
            <p className="text-sm text-muted-foreground">No options positions for this strategy.</p>
          ) : null}
          {runs.length > 0 ? (
            <div className="flex flex-col gap-4">
              {runs.map((run) => (
                <OptionRunCard key={run.option_run_id} strategyId={strategyId} run={run} environment={environment}
                  showIntervention={live && run.option_run_id !== interventionRunId} />
              ))}
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}

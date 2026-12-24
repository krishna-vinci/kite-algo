"use client";

/**
 * What the strategy asked for, what came of it, and the yes/no buttons when a
 * trade is waiting for the owner. Technical records stay under Details.
 */

import { ChevronDownIcon, Loader2Icon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { LoadError, LoadingRows, Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import {
  useExecutionRequestDecision,
  useExecutionRequests,
  useHostedPlan,
} from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { useBlockedApprovals } from "@/features/strategies/hooks/use-strategies-v2";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { refusalCode, refusalSentence } from "@/features/strategies/lib/request-text";
import { requestOutcome, requestTitle, type RequestOutcome } from "@/features/strategies/lib/request-text";
import { dayAndTime, price, sentenceCase } from "@/lib/format";
import { previewPlanAdmission } from "@/lib/hosted-strategies/api";
import type { ExecutionRequestRow, PlanDetail } from "@/lib/hosted-strategies/types";
import { useNow, useStrategyTrades } from "@/lib/owner/queries";
import type { StrategyTrade } from "@/lib/owner/types";
import { cn } from "@/lib/utils";

const TONE: Record<RequestOutcome["tone"], string> = {
  good: "text-gain",
  bad: "text-loss",
  wait: "text-warn",
  quiet: "text-foreground",
};

function PlanLegs({ plan }: Readonly<{ plan: PlanDetail }>) {
  const raw = (plan.resolved_plan as { legs?: unknown }).legs;
  const legs = Array.isArray(raw) ? (raw as Record<string, unknown>[]) : [];
  const invalidation = plan.invalidation_state as { valid?: boolean; reason_code?: string };
  return (
    <>
      {legs.length === 0 ? (
        <p className="text-muted-foreground">No shares are listed for this order.</p>
      ) : (
        <ul className="flex flex-col gap-1">
          {legs.map((leg, index) => {
            const quantity = Number(leg.signed_quantity);
            return (
              <li key={index}>
                {quantity < 0 ? "Sell" : "Buy"} {Number.isFinite(quantity) ? Math.abs(quantity) : "?"}{" "}
                {String(leg.tradingsymbol ?? leg.instrument_id ?? "unknown")} ({String(leg.product ?? "unknown")})
                {leg.reference_price != null ? ` near ${price(Number(leg.reference_price))}` : ""}
              </li>
            );
          })}
        </ul>
      )}
      {invalidation.valid === false ? (
        <p className="text-warn">
          This order is out of date. Run the strategy again.
        </p>
      ) : null}
    </>
  );
}

function CheckNow({ strategyId, planId }: Readonly<{ strategyId: string; planId: string }>) {
  const [verdict, setVerdict] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function check() {
    setBusy(true);
    try {
      const result = await previewPlanAdmission(strategyId, planId);
      setVerdict(
        result.admitted
          ? "It fits your money and cash right now."
          : `It would not be placed now. ${refusalSentence(result.rejection_reason ?? "ADMISSION_REFUSED")}`,
      );
    } catch (error) {
      setVerdict(hostedErrorMessage(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-3">
      <Button size="sm" variant="outline" onClick={check} disabled={busy}>
        {busy ? <Loader2Icon className="size-3 animate-spin" aria-hidden /> : null}
        Check it against my money and cash
      </Button>
      {verdict ? <span role="status">{verdict}</span> : null}
    </div>
  );
}

function RequestRow({
  strategyId,
  request,
  trades,
  now,
  onDecision,
  busy,
  blocked,
}: Readonly<{
  strategyId: string;
  request: ExecutionRequestRow;
  trades: readonly StrategyTrade[];
  now: Date;
  onDecision: (request: ExecutionRequestRow, decision: "approve" | "reject") => void;
  busy: boolean;
  /** Why it can no longer be approved, when that is known. */
  blocked: string | undefined;
}>) {
  const awaiting = request.status === "awaiting_approval";
  const [open, setOpen] = useState(awaiting);
  const planQuery = useHostedPlan(strategyId, open ? request.plan_id : null);
  const outcome = requestOutcome(request, trades);
  const live = request.execution_environment === "live";

  return (
    <li className="px-4 py-3">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-1">
        <div className="min-w-0 flex-1 basis-60">
          <p className="font-medium break-words">{requestTitle(request)}</p>
          <p className="text-muted-foreground">{sentenceCase(dayAndTime(request.created_at, now))}</p>
        </div>
        <div className="min-w-0 flex-1 basis-60">
          <p className={cn("font-medium", TONE[outcome.tone])} data-testid={`request-status-${request.request_id}`}>
            {outcome.label}
          </p>
          {outcome.detail ? (
            <p
              className="text-muted-foreground"
              data-testid={request.status === "refused" ? "request-refusal" : undefined}
            >
              {outcome.detail}
            </p>
          ) : null}
        </div>
        <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
          Details
          <ChevronDownIcon className={cn("size-4 transition-transform", open && "rotate-180")} aria-hidden />
        </Button>
      </div>

      {open ? (
        <div className="mt-3 flex flex-col gap-3">
          {planQuery.isLoading ? (
            <Skeleton className="h-10 w-full" />
          ) : planQuery.isError ? (
            <p className="text-loss">{hostedErrorMessage(planQuery.error)}</p>
          ) : planQuery.data ? (
            <PlanLegs plan={planQuery.data} />
          ) : null}
          {awaiting ? <CheckNow planId={request.plan_id} strategyId={strategyId} /> : null}
          <p className="text-sm text-muted-foreground">
            {request.decision_kind === "automatic"
              ? "Allowed by the money you set. "
              : request.decision_kind === "manual"
                ? "Decided by you. "
                : ""}
            Version {request.version_number ?? "not known"}, {live ? "real money" : request.execution_environment}.
          </p>
          <p className="font-mono text-xs break-all text-muted-foreground">
            Request {request.request_id}
            {request.refusal_code ? ` · ${refusalCode(request.refusal_code)}` : ""}
          </p>
        </div>
      ) : null}

      {awaiting ? (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {blocked ? (
            <p className="basis-full text-warn">{blocked}</p>
          ) : (
            <Button
              onClick={() => onDecision(request, "approve")}
              disabled={busy}
              className={live ? "bg-live text-primary-foreground hover:bg-live/90" : undefined}
            >
              {busy ? <Loader2Icon className="size-4 animate-spin" aria-hidden /> : null}
              {live ? "Approve with real money" : "Approve"}
            </Button>
          )}
          <Button variant="outline" onClick={() => onDecision(request, "reject")} disabled={busy}>
            Reject
          </Button>
        </div>
      ) : null}
    </li>
  );
}

export function HostedExecutionRequestsPanel({ strategyId }: Readonly<{ strategyId: string }>) {
  const now = useNow();
  const requestsQuery = useExecutionRequests(strategyId);
  const trades = useStrategyTrades(strategyId);
  const decision = useExecutionRequestDecision(strategyId);
  const blocked = useBlockedApprovals();
  const [deciding, setDeciding] = useState<string | null>(null);
  const requests = requestsQuery.data?.requests ?? [];

  async function onDecision(request: ExecutionRequestRow, kind: "approve" | "reject") {
    setDeciding(request.request_id);
    try {
      await decision.mutateAsync({ requestId: request.request_id, decision: kind });
      toast.success(
        kind === "approve" ? "Approved. It is sent once, and the result shows here." : "Rejected. Nothing will be sent.",
      );
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    } finally {
      setDeciding(null);
    }
  }

  if (requestsQuery.isLoading) {
    return (
      <Surface>
        <LoadingRows rows={2} />
      </Surface>
    );
  }
  if (requestsQuery.isError) {
    return (
      <Surface>
        <LoadError what="its trade requests" onRetry={() => void requestsQuery.refetch()} />
      </Surface>
    );
  }
  if (requests.length === 0) return <p className="text-muted-foreground">It has not asked for any trade yet.</p>;
  return (
    <Surface>
      <ul className="divide-y">
        {requests.map((request) => (
          <RequestRow
            key={request.request_id}
            strategyId={strategyId}
            request={request}
            trades={trades.data?.trades ?? []}
            now={now}
            onDecision={onDecision}
            busy={deciding === request.request_id}
            blocked={blocked[request.request_id]}
          />
        ))}
      </ul>
    </Surface>
  );
}

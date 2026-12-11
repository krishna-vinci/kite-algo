"use client";

/** Every trade waiting for the owner's yes or no, across all strategies. */

import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { ModeChip } from "@/components/shared/mode-chip";
import { Empty, LoadError, LoadingRows, PageHeader, Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { hostedKeys } from "@/features/strategies/hooks/keys";
import { usePendingApprovals } from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { age, dayAndTime, rupees } from "@/lib/format";
import { approveExecutionRequest, rejectExecutionRequest } from "@/lib/hosted-strategies/api";
import type { OptionRequestMargin, PendingApprovalItem } from "@/lib/hosted-strategies/types";
import { ownerKeys, useNow } from "@/lib/owner/queries";

function expiresText(value: string | null, now: Date): string {
  if (!value) return "No time limit";
  const left = (Date.parse(value) - now.getTime()) / 1000;
  if (Number.isNaN(left)) return "Time limit not known";
  return left <= 0 ? "Too late to approve" : `${age(left)} left to decide`;
}

/** Kite's own margin for the exact entry legs, read when the trade was asked for. */
function MarginLine({ margin, id }: { margin: OptionRequestMargin; id: string }) {
  if (margin.source !== "kite_basket" || margin.required_inr == null) {
    return (
      <p data-testid={`margin-${id}`} className="mt-1 text-warn">
        Kite could not tell us the margin for this trade. Check it in Kite before you approve.
      </p>
    );
  }
  const short = margin.available_inr != null && margin.required_inr > margin.available_inr;
  return (
    <p data-testid={`margin-${id}`} className={short ? "mt-1 text-destructive" : "mt-1 text-muted-foreground"}>
      Margin needed {rupees(margin.required_inr, 0)}
      {margin.available_inr != null ? `, you have ${rupees(margin.available_inr, 0)} free` : ""}.
      {short ? " Not enough margin: Kite will reject this trade." : ""}
    </p>
  );
}

export function ApprovalsInboxPage() {
  const now = useNow();
  const approvalsQuery = usePendingApprovals();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const items = approvalsQuery.data?.items ?? [];

  async function decide(item: PendingApprovalItem, decision: "approve" | "reject") {
    setBusy(item.request_id);
    try {
      if (decision === "approve") await approveExecutionRequest(item.strategy_id, item.request_id);
      else await rejectExecutionRequest(item.strategy_id, item.request_id);
      toast.success(decision === "approve" ? "Approved. It is sent once." : "Rejected. Nothing will be sent.");
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    } finally {
      setBusy(null);
      void queryClient.invalidateQueries({ queryKey: hostedKeys.pendingApprovals() });
      void queryClient.invalidateQueries({ queryKey: ownerKeys.strategies });
    }
  }

  return (
    <div className="flex flex-col gap-6">
      <PageHeader title="Approvals" description="Trades your strategies want to make. Nothing is sent until you approve it." />
      <Surface>
        {approvalsQuery.isLoading ? (
          <LoadingRows rows={2} />
        ) : approvalsQuery.isError ? (
          <LoadError what="approvals" onRetry={() => void approvalsQuery.refetch()} />
        ) : items.length === 0 ? (
          <Empty title="Nothing is waiting for you" />
        ) : (
          <ul className="divide-y">
            {items.map((item) => {
              const live = item.environment === "live";
              return (
                <li key={item.request_id} className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 px-4 py-3.5">
                  <div className="min-w-0 flex-1 basis-72">
                    <p className="font-medium break-words">{item.summary}</p>
                    <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-muted-foreground">
                      <Link
                        href={`/strategies/${item.strategy_id}?tab=activity`}
                        className="underline-offset-4 hover:text-foreground hover:underline"
                      >
                        {item.strategy_name}
                      </Link>
                      <ModeChip mode={item.environment} />
                      <span>Asked {dayAndTime(item.created_at, now)}.</span>
                      <span data-testid={`expires-${item.request_id}`}>{expiresText(item.expires_at, now)}</span>
                    </p>
                    {item.margin ? <MarginLine margin={item.margin} id={item.request_id} /> : null}
                  </div>
                  <div className="flex gap-2">
                    <Button
                      disabled={busy === item.request_id}
                      onClick={() => void decide(item, "approve")}
                      className={live ? "bg-live text-primary-foreground hover:bg-live/90" : undefined}
                    >
                      {live ? "Approve with real money" : "Approve"}
                    </Button>
                    <Button variant="outline" disabled={busy === item.request_id} onClick={() => void decide(item, "reject")}>
                      Reject
                    </Button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </Surface>
    </div>
  );
}

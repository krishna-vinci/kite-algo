"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";

import { Panel } from "@/components/operator/panel";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { safetyKeys, useWriteClaims } from "@/features/platform/hooks/use-safety-queries";
import { canResolveClaim, NO_CONFIRMATION, safetyRequestError } from "@/features/platform/lib/safety";
import { resolveWriteClaim } from "@/lib/platform/api";
import type { WriteClaim, WriteClaimResolution } from "@/lib/platform/types";

import type { SafetyPost } from "@/features/platform/hooks/use-safety-queries";

const attestations = {
  never_created: "I checked Kite. This order was never created",
  accepted_children_only: "I checked Kite. Only the smaller orders shown in Kite were created",
} as const;

function ClaimResolution({ claim, post, onResolved }: {
  claim: WriteClaim;
  post: SafetyPost;
  onResolved: () => void;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [outcome, setOutcome] = useState<WriteClaimResolution["outcome"] | null>(null);
  const [reason, setReason] = useState("");
  const [evidence, setEvidence] = useState("");
  const [error, setError] = useState("");
  const client = useQueryClient();
  const resolution = useMutation({
    mutationFn: (payload: WriteClaimResolution) => resolveWriteClaim(claim.claim_id, payload),
  });
  const canAttest = (choice: WriteClaimResolution["outcome"]) => choice === "never_created"
    ? claim.state === "unknown"
    : claim.reconcile_reason === "AUTOSLICE_SHORT";
  const valid = outcome && canAttest(outcome) && reason.trim() && evidence.trim();

  function submit() {
    if (!valid || !outcome || resolution.isSuccess) return;
    void post.run(async () => {
      setError("");
      try {
        await resolution.mutateAsync({ outcome, reason: reason.trim(), evidence: evidence.trim() });
        setOpen(false);
        onResolved();
        void client.invalidateQueries({ queryKey: safetyKeys.writeClaims });
        void client.invalidateQueries({ queryKey: safetyKeys.readiness });
      } catch (error) {
        setOutcome(null);
        setError(safetyRequestError(error));
      }
    });
  }

  return (
    <Dialog open={open} onOpenChange={(next) => {
      if (post.pending) return;
      if (next) {
        setOutcome(null);
        setReason("");
        setEvidence("");
        setError("");
      }
      setOpen(next);
    }}>
      <DialogTrigger asChild>
        <Button size="sm" variant="outline" disabled={post.pending || resolution.isSuccess}
          aria-label={`Resolve unknown order for ${claim.tradingsymbol}`}>
          Resolve
        </Button>
      </DialogTrigger>
      <DialogContent showCloseButton={!post.pending} className="max-h-[90dvh] overflow-y-auto p-4 sm:p-6">
        <DialogHeader>
          <DialogTitle className="break-words">Resolve order for {claim.tradingsymbol}</DialogTitle>
          <DialogDescription>Check the orders in Kite before recording what you found.</DialogDescription>
        </DialogHeader>
        <form className="space-y-3" onSubmit={(event) => { event.preventDefault(); submit(); }}>
          <fieldset className="space-y-2" disabled={post.pending}>
            <legend className="mb-2 text-sm font-medium">What did you find?</legend>
            {(Object.keys(attestations) as (keyof typeof attestations)[]).filter(canAttest).map((choice) => (
              <label className="flex items-start gap-2 text-sm" key={choice}>
                <input
                  type="radio"
                  name={`${id}-outcome`}
                  className="mt-0.5 size-4 shrink-0 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                  checked={outcome === choice}
                  onChange={() => setOutcome(choice)}
                  required
                />
                {attestations[choice]}
              </label>
            ))}
          </fieldset>
          <div className="space-y-2">
            <Label htmlFor={`${id}-reason`}>Reason</Label>
            <Textarea id={`${id}-reason`} value={reason} onChange={(event) => setReason(event.target.value)} disabled={post.pending} required />
          </div>
          <div className="space-y-2">
            <Label htmlFor={`${id}-evidence`}>Evidence from Kite</Label>
            <Textarea id={`${id}-evidence`} value={evidence} onChange={(event) => setEvidence(event.target.value)} disabled={post.pending} required />
          </div>
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={post.pending} onClick={() => setOpen(false)}>Cancel</Button>
            <Button type="submit" disabled={!valid || post.pending}>{post.pending ? "Saving…" : "Confirm resolution"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function claimAge(seconds: number) {
  const [value, unit] = seconds >= 86_400 ? [Math.floor(seconds / 86_400), "day"]
    : seconds >= 3_600 ? [Math.floor(seconds / 3_600), "hour"]
    : seconds >= 60 ? [Math.floor(seconds / 60), "minute"] : [seconds, "second"];
  return `${value} ${unit}${value === 1 ? "" : "s"} ago`;
}

export function WriteClaimsPanel({ post }: { post: SafetyPost }) {
  const claims = useWriteClaims();
  const [notice, setNotice] = useState("");
  const unknown = claims.data?.claims.filter(canResolveClaim) ?? [];

  return (
    <Panel aria-labelledby="unknown-orders-heading" className="space-y-4 p-3 sm:p-5">
      <h2 id="unknown-orders-heading" className="text-lg font-semibold">Orders with an unknown result</h2>
      <p className="text-sm text-muted-foreground">The app locks the affected position so nothing is sent twice. Check the orders in Kite before resolving a lock.</p>
      <Button variant="outline" size="sm" disabled={claims.isFetching || post.pending} onClick={() => {
        setNotice("");
        void claims.refetch();
      }}>
        Refresh orders
      </Button>
      {notice && <p role="status" className="text-sm">{notice}</p>}
      {claims.isPending && <p role="status" className="text-sm">Checking for orders…</p>}
      {claims.isError && <p role="alert" className="text-sm text-destructive">The orders could not be loaded. {NO_CONFIRMATION}</p>}
      {claims.isSuccess && !unknown.length && <p className="text-sm">No orders with an unknown result.</p>}
      {unknown.length > 0 && (
        <ul className="divide-y rounded-md border">
          {unknown.map((claim) => (
            <li key={claim.claim_id} className="flex flex-wrap items-center justify-between gap-2 p-2.5 text-sm">
              <div className="min-w-0 break-words">
                <p className="font-medium">{claim.tradingsymbol} ({claim.exchange} · {claim.product})</p>
                <p className="text-muted-foreground">
                  {claim.side === "BUY" ? "Buy" : "Sell"} · Quantity {claim.quantity} · {claimAge(claim.age_seconds)}
                </p>
              </div>
              <ClaimResolution claim={claim} post={post} onResolved={() => setNotice(`Resolution recorded for ${claim.tradingsymbol}.`)} />
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

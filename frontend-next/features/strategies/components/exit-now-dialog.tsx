"use client";

import { useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Pnl } from "@/features/strategies/components/strategy-parts";
import { useOptionExitAssessment } from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { useExitNow } from "@/features/strategies/hooks/use-strategies-v2";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { refusalSentence } from "@/features/strategies/lib/request-text";
import { exitOrders, isLive } from "@/features/strategies/lib/v2-model";
import { price, sentenceCase } from "@/lib/format";
import type { OptionExitAssessment } from "@/lib/hosted-strategies/types";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";

export function OwnerExitProgress({ assessment }: Readonly<{ assessment: OptionExitAssessment | undefined }>) {
  return (
    <div role="status" className="rounded-md border bg-secondary/40 p-3 text-sm">
      <p className="font-medium">{assessment ? sentenceCase(assessment.stage) : "Checking exit progress"}</p>
      {assessment?.needs_action ? <p className="mt-1 text-loss">{refusalSentence(assessment.needs_action)}</p> : null}
    </div>
  );
}

export function optionExitReady(assessment: OptionExitAssessment | undefined) {
  return assessment?.adjust_owner_state === "finished" && assessment.protective_stage_state === "resolved" &&
    assessment.state === "residual" && assessment.close_plan.length > 0 && !assessment.action_id;
}

/** `book` is shown in the title only; the row's own name and target are never altered. */
export function ExitNowDialog({
  row,
  book,
  onOpenChange,
}: Readonly<{ row: StrategyRowV2 | null; book?: string; onOpenChange: (open: boolean) => void }>) {
  return row ? <ExitConfirmation row={row} book={book} onOpenChange={onOpenChange} /> : null;
}

function ExitConfirmation({
  row,
  book,
  onOpenChange,
}: Readonly<{ row: StrategyRowV2; book?: string; onOpenChange: (open: boolean) => void }>) {
  // What was on screen when the confirmation opened. A later row never retargets it.
  const [opened] = useState(row);
  const moved = row.strategy_id !== opened.strategy_id || row.mode !== opened.mode ||
    (row.option_run_id ?? null) !== (opened.option_run_id ?? null);
  const exit = useExitNow();
  const cancel = useRef<HTMLButtonElement>(null);
  const submitting = useRef(false);
  const [submitted, setSubmitted] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const option = row.type === "options_trade";
  const assessment = useOptionExitAssessment(
    row.strategy_id, option ? row.option_run_id : null, option, submitted || row.state === "exiting",
  );
  const view = assessment.data;
  const tracking = option && (submitted || row.state === "exiting" || Boolean(view?.action_id) || view?.stage === "done");
  const ready = !moved && (!option || (optionExitReady(view) && !assessment.isError));
  const orders = exitOrders(row.holdings);
  const hasShorts = orders.some((order) => order.action === "Buy back");

  async function confirm() {
    if (!ready || tracking || submitting.current) return;
    submitting.current = true;
    setError(null);
    try {
      const result = await exit.mutateAsync({ row: opened, digest: view?.evidence_digest });
      if (option) {
        if ("action_id" in result && result.action_id) setSubmitted(true);
        if (result.status === "blocked") {
          setError(result.refusal ? refusalSentence(result.refusal) : "The exit needs your attention.");
        }
        void assessment.refetch();
        return;
      }
      if (result.status === "blocked") {
        setError(result.refusal ? refusalSentence(result.refusal) : "The exit needs your attention.");
        return;
      }
      toast.success(result.status === "complete" ? `${row.name} is flat.` : `Exit started for ${row.name}.`);
      onOpenChange(false);
    } catch (error) {
      setError(hostedErrorMessage(error));
      if (option) void assessment.refetch();
    } finally {
      submitting.current = false;
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!submitting.current) onOpenChange(open); }}>
      <DialogContent
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          cancel.current?.focus();
        }}
      >
        <DialogHeader>
          <DialogTitle className="leading-snug break-words">
            {tracking ? `Exit progress for ${row.name}` : `Exit ${row.name}`}{book ? ` (${book})` : ""}{tracking ? "" : " now?"}
          </DialogTitle>
          <DialogDescription>
            {option && hasShorts
              ? "The app buys back the shorts first and sells the hedges after the short fills are confirmed."
              : "The app checks and closes the positions held by this strategy."}
            {isLive(row) ? " This uses real money." : ""}
          </DialogDescription>
        </DialogHeader>
        {tracking ? (
          <OwnerExitProgress assessment={assessment.isError ? undefined : view} />
        ) : orders.length > 0 ? (
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b text-xs text-dim">
                <th className="py-1 text-left font-normal">Order</th>
                <th className="py-1 text-left font-normal">Instrument</th>
                <th className="py-1 text-right font-normal">Qty</th>
                <th className="py-1 text-right font-normal">Mark</th>
              </tr>
            </thead>
            <tbody>
              {orders.map((order) => (
                <tr key={`${order.action}-${order.symbol}`} className="border-b last:border-0">
                  <td className="py-1.5">{order.action}</td>
                  <td className="py-1.5 break-all">{order.symbol}</td>
                  <td className="py-1.5 text-right tabular-nums">{order.quantity}</td>
                  <td className="py-1.5 text-right whitespace-nowrap tabular-nums">{order.price == null ? "–" : price(order.price)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
        {!tracking && row.pnl.total != null ? (
          <p className="text-sm">
            Current P&amp;L <Pnl value={row.pnl.total} className="font-semibold" /> before charges.
          </p>
        ) : null}
        {moved ? (
          <p role="alert" className="text-sm text-loss">This strategy changed while the confirmation was open. Close it and try again.</p>
        ) : null}
        {option && !row.option_run_id ? <p role="alert" className="text-sm text-loss">No option run is linked.</p> : null}
        {assessment.isError ? (
          <p role="alert" className="text-sm text-loss">Could not check the exit.{" "}
            <Button size="xs" variant="outline" onClick={() => void assessment.refetch()}>Retry</Button>
          </p>
        ) : null}
        {!tracking && view && !ready && !assessment.isError ? (
          <p role="alert" className="text-sm text-loss">
            {view.reason_code ? refusalSentence(view.reason_code) : "The app cannot close this run right now."}
          </p>
        ) : null}
        {error ? <p role="alert" className="text-sm text-loss">{error}</p> : null}
        <DialogFooter>
          <Button ref={cancel} variant="outline" disabled={exit.isPending} onClick={() => onOpenChange(false)}>
            {tracking ? "Close" : "Cancel"}
          </Button>
          {!tracking ? (
            <Button variant="destructive" onClick={() => void confirm()} disabled={!ready || exit.isPending}>
              {exit.isPending ? "Starting exit" : "Exit now"}
            </Button>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

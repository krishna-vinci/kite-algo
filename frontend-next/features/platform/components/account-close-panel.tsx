"use client";

import { useMutation } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { Panel } from "@/components/operator/panel";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { NO_CONFIRMATION, previewAction, previewReplacement, safetyRequestError } from "@/features/platform/lib/safety";
import { fetchAccountClosePreview, startAccountClose } from "@/lib/platform/api";
import type { AccountCloseAccepted, AccountClosePreview } from "@/lib/platform/types";

import type { SafetyPost } from "@/features/platform/hooks/use-safety-queries";

function PreviewPositions({ preview }: { preview: AccountClosePreview }) {
  const rows = preview.rows.filter((row) => row.quantity_at_start !== 0)
    .sort((a, b) => (a.phase || 4) - (b.phase || 4));
  if (!rows.length) return null;

  return (
    <Table aria-label="Positions in this review" className="table-fixed text-xs sm:text-sm">
      <TableHeader>
        <TableRow>
          <TableHead className="w-[30%] whitespace-normal px-1">Symbol</TableHead>
          <TableHead className="w-[16%] px-1">Product</TableHead>
          <TableHead className="w-[17%] px-1" aria-label="Quantity">
            <span className="sm:hidden">Qty</span>
            <span className="hidden sm:inline">Quantity</span>
          </TableHead>
          <TableHead className="whitespace-normal px-1">What will happen</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((row) => (
          <TableRow key={`${row.exchange}:${row.tradingsymbol}:${row.product}`}>
            <TableCell className="break-all whitespace-normal px-1 align-top">
              <span className="font-medium">{row.tradingsymbol}</span>
              <span className="block text-muted-foreground">{row.exchange}</span>
            </TableCell>
            <TableCell className="px-1 align-top">{row.product}</TableCell>
            <TableCell className="px-1 align-top tabular-nums">{row.quantity_at_start}</TableCell>
            <TableCell className="whitespace-normal px-1 align-top">{previewAction(row)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

export function AccountClosePanel({
  unavailable, post, onAccepted, onUnconfirmed,
}: {
  unavailable: boolean;
  post: SafetyPost;
  onAccepted: (accepted: AccountCloseAccepted) => void;
  onUnconfirmed: () => void;
}) {
  const [review, setReview] = useState<{ preview: AccountClosePreview; expiresAt: number } | null>(null);
  const [now, setNow] = useState(0);
  const [reason, setReason] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const load = useMutation({ mutationFn: fetchAccountClosePreview });
  const close = useMutation({ mutationFn: startAccountClose });

  const expiresAt = review?.expiresAt;
  useEffect(() => {
    if (expiresAt === undefined || expiresAt <= Date.now()) return;
    const tick = () => setNow(Date.now());
    const intervalId = window.setInterval(tick, 1_000);
    const expiryId = window.setTimeout(() => {
      tick();
      window.clearInterval(intervalId);
    }, expiresAt - Date.now());
    return () => {
      window.clearTimeout(expiryId);
      window.clearInterval(intervalId);
    };
  }, [expiresAt]);

  function showPreview(preview: AccountClosePreview) {
    const receivedAt = Date.now();
    const [expiry, signature] = preview.confirm_token.split(".");
    // The server signs the Unix expiry into the first part of the token.
    const serverExpiry = signature && /^\d+$/.test(expiry) ? Number(expiry) * 1_000 : receivedAt;
    setNow(receivedAt);
    setReview({ preview, expiresAt: Math.min(serverExpiry, receivedAt + 120_000) });
  }

  async function loadPreview() {
    setReview(null);
    setNotice("");
    setError("");
    try {
      showPreview(await load.mutateAsync());
    } catch (error) {
      setError(safetyRequestError(error));
    }
  }

  const secondsLeft = review ? Math.max(0, Math.ceil((review.expiresAt - now) / 1_000)) : 0;
  const closeable = review?.preview.rows.filter((row) => row.state === "open" && row.quantity_at_start !== 0).length ?? 0;
  const cancellations = review?.preview.rows.flatMap((row) => (
    row.state !== "open" ? [] : row.orders
      .filter((order) => !(row.quantity_at_start === 0 && row.product === "CNC" && order.transaction_type === "SELL"))
      .map((order) => ({ ...order, symbol: row.tradingsymbol, product: row.product }))
  )) ?? [];

  const actionable = closeable > 0 || cancellations.length > 0;
  const submitLabel = closeable === 1 ? "Close this position"
    : closeable ? `Close these ${closeable} positions`
    : cancellations.length === 1 ? "Cancel this order" : `Cancel these ${cancellations.length} orders`;

  function submit() {
    if (!review || Date.now() >= review.expiresAt || unavailable || !reason.trim() || !actionable) return;
    void post.run(async () => {
      setNotice("");
      setError("");
      try {
        const accepted = await close.mutateAsync({
          confirm_token: review.preview.confirm_token,
          reason: reason.trim(),
        });
        setReview(null);
        setReason("");
        onAccepted(accepted);
      } catch (error) {
        const replacement = previewReplacement(error);
        if (replacement) {
          showPreview(replacement);
          setReason("");
          setNotice(`Something changed. Please review again. ${NO_CONFIRMATION}`);
        } else {
          setReview(null);
          setError(safetyRequestError(error));
          onUnconfirmed();
        }
      }
    });
  }

  return (
    <Panel aria-labelledby="close-account-heading" className="space-y-4 p-3 sm:p-5">
      <h2 id="close-account-heading" className="text-lg font-semibold">Close account</h2>
      <p className="text-sm text-muted-foreground">
        This affects eligible positions and orders across all strategies and manual trades in Kite. It also turns off new real-money trades.
      </p>
      <Button
        variant="outline"
        className="h-auto min-h-9 max-w-full whitespace-normal text-left"
        disabled={unavailable || load.isPending || post.pending}
        onClick={() => void loadPreview()}
      >
        {load.isPending ? "Loading review…" : "Review eligible positions and orders"}
      </Button>
      {notice && <p role="alert" className="text-sm font-medium">{notice}</p>}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {review && (
        <div className="space-y-4 text-sm">
          <PreviewPositions preview={review.preview} />
          <div>
            <h3 className="font-medium">Orders to cancel</h3>
            {cancellations.length ? (
              <ul className="mt-1 list-disc space-y-1 pl-5 text-muted-foreground">
                {cancellations.map((order) => (
                  <li className="break-words" key={order.order_id}>
                    {order.symbol} ({order.product}) · {order.transaction_type === "BUY" ? "Buy" : order.transaction_type === "SELL" ? "Sell" : "Order"}
                    {order.pending_quantity != null ? ` · ${order.pending_quantity} pending` : ""}
                    {order.order_type === "SL" || order.order_type === "SL-M" ? " · Stop-loss" : ""}
                  </li>
                ))}
              </ul>
            ) : <p className="text-muted-foreground">No orders are marked for cancellation.</p>}
          </div>
          <div>
            <h3 className="font-medium">What stays in Kite</h3>
            <p className="text-muted-foreground">Holdings, orders on holdings, commodities and currency positions stay as they are.</p>
          </div>
          <div>
            <h3 className="font-medium">Good Till Triggered orders (GTT)</h3>
            <p className="text-muted-foreground">{review.preview.gtt_warning}</p>
            {!!review.preview.gtts.length && (
              <ul className="mt-1 list-disc space-y-1 pl-5 text-muted-foreground">
                {review.preview.gtts.map((gtt) => (
                  <li className="break-words" key={gtt.id}>
                    {gtt.condition?.tradingsymbol || "Symbol unavailable"} · {gtt.status.replaceAll("_", " ")}
                  </li>
                ))}
              </ul>
            )}
          </div>
          {secondsLeft > 0
            ? <p id="close-preview-time" role="timer">Review expires in {secondsLeft} seconds.</p>
            : <p id="close-preview-time" role="status">This review expired. Load it again to continue.</p>}
          {actionable ? (
            <form className="space-y-3" onSubmit={(event) => { event.preventDefault(); submit(); }}>
              <div className="max-w-md space-y-2">
                <Label htmlFor="close-account-reason">Reason for closing the account</Label>
                <Textarea id="close-account-reason" value={reason} onChange={(event) => setReason(event.target.value)} required maxLength={1000} />
              </div>
              <Button
                type="submit"
                variant="destructive"
                className="text-background dark:bg-destructive dark:hover:bg-destructive/90"
                aria-describedby="close-preview-time"
                disabled={unavailable || post.pending || secondsLeft === 0 || !reason.trim()}
              >
                {close.isPending ? "Sending…" : submitLabel}
              </Button>
            </form>
          ) : <p>There is nothing to close.</p>}
        </div>
      )}
    </Panel>
  );
}

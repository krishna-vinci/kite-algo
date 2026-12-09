"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { hostedErrorMessage, newIdempotencyKey } from "@/features/strategies/lib/format";
import { refusalSentence } from "@/features/strategies/lib/request-text";
import { rupees, units } from "@/lib/format";
import { fetchUnknownKeeps, keepOvernight, previewKeepOvernight, resolveKeep } from "@/lib/owner/api";

/** Turns intraday shares into delivery, so they are not sold before the market closes. */
export function KeepOvernight({
  strategyId,
  exchange,
  symbol,
  held,
}: Readonly<{ strategyId: string; exchange: string; symbol: string; held: number }>) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [quantity, setQuantity] = useState(String(held));
  // One key per quantity: pressing twice, or again after a lost answer, cannot convert twice.
  const [attempt, setAttempt] = useState(() => ({ quantity: held, key: newIdempotencyKey("keep") }));
  const wanted = /^\d+$/.test(quantity.trim()) ? Number(quantity) : 0;
  const valid = wanted >= 1 && wanted <= held;
  const share = { exchange, symbol };
  const preview = useQuery({
    queryKey: ["owner", "keep", strategyId, exchange, symbol, wanted],
    queryFn: ({ signal }) => previewKeepOvernight(strategyId, share, wanted, signal),
    enabled: open && valid,
    retry: false,
    staleTime: 0,
  });
  const keep = useMutation({
    mutationFn: () => {
      const next = attempt.quantity === wanted ? attempt : { quantity: wanted, key: newIdempotencyKey("keep") };
      setAttempt(next);
      return keepOvernight(strategyId, share, wanted, next.key);
    },
    onSuccess: (result) => {
      void client.invalidateQueries({ queryKey: ["owner"] });
      if (result.status === "converted") {
        toast.success(`${units(result.quantity)} ${symbol} will be kept overnight.`);
        setOpen(false);
      } else if (result.status === "refused") {
        // Kite gave a final answer, so another try is a new request.
        setAttempt({ quantity: wanted, key: newIdempotencyKey("keep") });
      }
    },
  });
  const problem = keep.isError
    ? hostedErrorMessage(keep.error)
    : keep.data?.status === "refused"
      ? refusalSentence(keep.data.reason)
      : keep.data && keep.data.status !== "converted"
        ? "Kite did not answer. The app is checking what happened. Do not change this position in Kite."
        : preview.isError
          ? hostedErrorMessage(preview.error)
          : preview.data?.refusal_code
            ? refusalSentence(preview.data.refusal_code)
            : null;

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button size="xs" variant="outline">
          Keep overnight
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Keep {symbol} overnight</DialogTitle>
          <DialogDescription>
            These shares become delivery shares. They are not sold before the market closes today, and their intraday
            stop-loss ends.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-1.5">
          <Label htmlFor="keep-quantity">Shares to keep, up to {units(held)}</Label>
          <Input id="keep-quantity" inputMode="numeric" value={quantity} onChange={(event) => setQuantity(event.target.value)} />
        </div>
        {!valid ? <p className="text-loss">Enter a number from 1 to {units(held)}.</p> : null}
        {valid && preview.data ? <p>Extra money needed now: {rupees(preview.data.extra_cash_inr)}</p> : null}
        {valid && preview.isLoading ? <p className="text-muted-foreground">Checking with Kite</p> : null}
        {valid && problem ? (
          <p role="alert" className="text-loss">
            {problem}
          </p>
        ) : null}
        <Button
          disabled={!valid || !preview.data?.can_convert || keep.isPending || keep.data?.status === "unknown"}
          onClick={() => keep.mutate()}
        >
          {keep.isPending ? "Asking Kite" : "Keep overnight"}
        </Button>
      </DialogContent>
    </Dialog>
  );
}

/** Asks the owner what Kite shows when the app could not find out by itself. */
export function UnknownKeeps({ strategyId }: Readonly<{ strategyId: string }>) {
  const client = useQueryClient();
  const query = useQuery({
    queryKey: ["owner", "keep-unknown", strategyId],
    queryFn: ({ signal }) => fetchUnknownKeeps(strategyId, signal),
    refetchInterval: 30_000,
  });
  const answer = useMutation({
    mutationFn: ({ id, converted }: { id: string; converted: boolean }) => resolveKeep(strategyId, id, converted),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["owner"] }),
  });
  const rows = query.data?.conversions ?? [];
  if (rows.length === 0) return null;
  return (
    <Surface className="border-warn/35">
      <ul className="divide-y">
        {rows.map((row) => (
          <li key={row.id} className="flex flex-col gap-3 px-4 py-3">
            <p>
              Kite did not say whether {units(row.quantity)} {row.tradingsymbol} became delivery shares. Look at Positions
              in Kite. Nothing in {row.tradingsymbol} can be traded here until you answer, and its stop-loss is waiting too.
            </p>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="outline" disabled={answer.isPending} onClick={() => answer.mutate({ id: row.id, converted: true })}>
                Kite shows them as CNC
              </Button>
              <Button size="sm" variant="outline" disabled={answer.isPending} onClick={() => answer.mutate({ id: row.id, converted: false })}>
                Kite still shows MIS
              </Button>
            </div>
            {answer.isError ? (
              <p role="alert" className="text-loss">
                {hostedErrorMessage(answer.error)}
              </p>
            ) : null}
          </li>
        ))}
      </ul>
    </Surface>
  );
}

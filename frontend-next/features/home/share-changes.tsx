"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { price, units } from "@/lib/format";
import { confirmShareChange, dismissShareChange } from "@/lib/owner/api";
import type { ShareChange } from "@/lib/owner/types";

function ShareChangeRow({ change, strategy }: Readonly<{ change: ShareChange; strategy: string }>) {
  const client = useQueryClient();
  const [proposedNew, proposedOld] = change.proposed_ratio.split(":");
  const [newShares, setNewShares] = useState(proposedNew);
  const [oldShares, setOldShares] = useState(proposedOld);
  const answer = useMutation({
    mutationFn: (confirmed: boolean) =>
      confirmed ? confirmShareChange(change.id, `${newShares.trim()}:${oldShares.trim()}`) : dismissShareChange(change.id),
    onSuccess: (_, confirmed) => {
      toast.success(confirmed ? `${strategy} now has the right number of shares.` : "Closed without changing anything.");
      void client.invalidateQueries({ queryKey: ["owner"] });
    },
  });
  const share = change.tradingsymbol;
  return (
    <li className="flex flex-col gap-3 px-4 py-3">
      <div>
        <p className="font-medium">Did {share} have a split or bonus?</p>
        <p className="text-muted-foreground">
          Your Kite account went from {units(change.before.quantity)} shares at {price(change.before.average_price)} to{" "}
          {units(change.after.quantity)} at {price(change.after.average_price)} without a trade. {strategy} will not buy
          or sell {share} until you answer.
        </p>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <div className="grid gap-1">
          <Label htmlFor={`old-${change.id}`}>Every</Label>
          <Input id={`old-${change.id}`} inputMode="numeric" className="w-20" value={oldShares} onChange={(event) => setOldShares(event.target.value)} />
        </div>
        <div className="grid gap-1">
          <Label htmlFor={`new-${change.id}`}>became</Label>
          <Input id={`new-${change.id}`} inputMode="numeric" className="w-20" value={newShares} onChange={(event) => setNewShares(event.target.value)} />
        </div>
        <Button size="sm" disabled={answer.isPending} onClick={() => answer.mutate(true)}>
          Yes, correct it
        </Button>
        <Button size="sm" variant="outline" disabled={answer.isPending} onClick={() => answer.mutate(false)}>
          No, nothing happened
        </Button>
      </div>
      {answer.isError ? (
        <p role="alert" className="text-loss">
          {hostedErrorMessage(answer.error)}
        </p>
      ) : null}
    </li>
  );
}

export function ShareChanges({ changes, names }: Readonly<{ changes: ShareChange[]; names: Map<string, string> }>) {
  if (changes.length === 0) return null;
  return (
    <Surface className="border-warn/35">
      <ul className="divide-y">
        {changes.map((change) => (
          <ShareChangeRow key={change.id} change={change} strategy={names.get(change.strategy_id) ?? "The strategy"} />
        ))}
      </ul>
    </Surface>
  );
}

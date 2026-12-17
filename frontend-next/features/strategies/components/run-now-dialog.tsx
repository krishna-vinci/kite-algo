"use client";

import { Loader2Icon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useId, useRef, useState } from "react";
import { toast } from "sonner";

import { ModeChip } from "@/components/shared/mode-chip";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { HostedParamInputs, useHostedParamValues } from "@/features/strategies/components/hosted-params-editor";
import {
  useHostedOptions,
  useHostedSchedule,
  useRunHostedStrategy,
} from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { hostedErrorMessage, newIdempotencyKey } from "@/features/strategies/lib/format";
import { APPROVAL_BASED, DRY_RUN_MODE, LIVE_MODE, modeCapabilityState, runNowGate } from "@/features/strategies/lib/modes";
import type { HostedJobSummary, HostedStrategy, HostedVersion } from "@/lib/hosted-strategies/types";

type RunNowProps = Readonly<{
  strategy: HostedStrategy;
  versions: HostedVersion[];
  jobs: HostedJobSummary[];
  paperPractice?: boolean;
}>;

function RunNowForm({ strategy, versions, paperPractice, onClose }: RunNowProps & Readonly<{ onClose: () => void }>) {
  const router = useRouter();
  const mutation = useRunHostedStrategy(strategy.strategy_id);
  const schedule = useHostedSchedule(strategy.strategy_id).data;
  // Versions arrive oldest first. Default to what the schedule runs, else the newest.
  const newest = versions[versions.length - 1];
  const [versionId, setVersionId] = useState<string | null>(null);
  const selected =
    versions.find((version) => version.version_id === (versionId ?? schedule?.version_id)) ?? newest;
  const params = useHostedParamValues(selected?.parameters_schema, schedule?.params_snapshot);
  const live = strategy.default_execution_mode === LIVE_MODE;
  const asksFirst = (strategy.authorization_mode ?? APPROVAL_BASED) === APPROVAL_BASED;

  // The retry key changes only when the launch itself changes, so pressing the
  // button again after a lost answer returns the same run instead of a second.
  const launch = useRef({ fingerprint: "", key: "" });

  async function submit() {
    if (!selected) return;
    if (!params.valid) {
      toast.error(Object.values(params.errors)[0] ?? "Check the settings first.");
      return;
    }
    const fingerprint = `${selected.version_id}:${JSON.stringify(params.value)}`;
    if (launch.current.fingerprint !== fingerprint) {
      launch.current = { fingerprint, key: newIdempotencyKey() };
    }
    try {
      const response = await mutation.mutateAsync({
        version_id: selected.version_id,
        params: params.value,
        ...(paperPractice ? { execution_mode: "paper", job_kind: "finite" } : {}),
        idempotency_key: launch.current.key,
      });
      toast.success("Run requested. It starts in a few seconds.");
      onClose();
      router.push(`/strategies/${strategy.strategy_id}/jobs/${response.job.job_id}`);
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  return (
    <>
      <p className={live ? "rounded-md border border-live-border bg-live-soft px-3 py-2.5" : "text-muted-foreground"}>
        {live
          ? asksFirst
            ? "This uses real money. The strategy decides now, and every trade it wants waits for your approval."
            : "This uses real money. The strategy decides now and can place real orders at once, within the money you set."
          : strategy.default_execution_mode === DRY_RUN_MODE
            ? "This is a test run. It places no orders."
            : "This is practice. It uses real prices and places no real orders. Simulated fills may differ from live fills."}
      </p>
      {versions.length > 1 ? (
        <div className="grid gap-1.5">
          <Label htmlFor="run-version">Version</Label>
          <Select value={selected?.version_id ?? ""} onValueChange={setVersionId}>
            <SelectTrigger id="run-version" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {[...versions].reverse().map((version) => (
                <SelectItem key={version.version_id} value={version.version_id}>
                  Version {version.version}
                  {version === newest ? " (newest)" : ""}
                  {version.version_id === schedule?.version_id ? " (scheduled)" : ""}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      ) : null}
      <HostedParamInputs params={params} idPrefix="run" />
      <DialogFooter>
        <Button variant="outline" onClick={onClose}>
          Cancel
        </Button>
        <Button
          onClick={submit}
          disabled={mutation.isPending || !selected}
          className={live ? "bg-live text-primary-foreground hover:bg-live/90" : undefined}
          data-testid="run-now-confirm"
        >
          {mutation.isPending ? <Loader2Icon className="size-4 animate-spin" aria-hidden /> : null}
          {live ? "Run with real money" : "Run on practice"}
        </Button>
      </DialogFooter>
    </>
  );
}

/** Start the strategy once, now. Says what it will do before it can be pressed. */
export function RunNow({ strategy, versions, jobs, paperPractice }: RunNowProps) {
  const [open, setOpen] = useState(false);
  const reasonId = useId();
  const options = useHostedOptions();
  // Until the server says the strategy's own mode is offered, the launch is held.
  // The mode is never switched to one that happens to be available.
  const gate = runNowGate({
    mode: strategy.default_execution_mode,
    options: options.data,
    jobs,
    capability: modeCapabilityState(options.data, options.isError),
  });
  const off = strategy.status !== "active";
  const reason = paperPractice && strategy.default_execution_mode !== "paper"
    ? "Choose a paper setup before starting practice."
    : off
    ? "Switch the strategy on before running it."
    : versions.length === 0
      ? "Add the strategy code before running it."
      : gate.reason;

  return (
    <>
      <Button
        onClick={() => setOpen(true)}
        disabled={Boolean(reason)}
        aria-describedby={reason ? reasonId : undefined}
      >
        {paperPractice ? "Run paper practice" : "Run now"}
      </Button>
      {reason ? (
        <p
          id={reasonId}
          data-testid="run-now-blocked-reason"
          className="order-last w-full max-w-sm text-sm text-muted-foreground"
        >
          {reason}
        </p>
      ) : null}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[90dvh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex flex-wrap items-center gap-2">
              Run {strategy.name} once
              <ModeChip mode={strategy.default_execution_mode} />
            </DialogTitle>
            <DialogDescription>It starts now and does not change its schedule.</DialogDescription>
          </DialogHeader>
          {open ? <RunNowForm strategy={strategy} versions={versions} jobs={jobs} paperPractice={paperPractice} onClose={() => setOpen(false)} /> : null}
        </DialogContent>
      </Dialog>
    </>
  );
}

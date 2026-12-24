"use client";

import { useEffect, useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { hostedKeys } from "@/features/strategies/hooks/keys";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { ApiClientError } from "@/lib/api/client";
import { plainWord } from "@/lib/format";
import { fetchManualIntervention, fetchOptionRun, respondToManualIntervention } from "@/lib/hosted-strategies/api";
import type { ManualInterventionAction, ManualInterventionView, OptionRun } from "@/lib/hosted-strategies/types";

type Action = ManualInterventionAction["action"];
type ArmAction = Extract<ManualInterventionAction, { action: "arm" }>;
type Incident = NonNullable<ManualInterventionView["incident"]>;
type Sample = { data: ManualInterventionView; receivedAt: number; wallTime: number };

const IST = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "medium" });
const FRESH_MS = 6_000;
const STATUS: Record<Incident["state"], string> = {
  waiting: "Waiting for your response",
  takeover: "You are handling it in Kite",
  claimed: "Exit assigned to the server",
  flat: "Flat verified",
  review: "Needs review",
  resolved: "Resolved",
};
const COPY: Record<Action, { open: string; confirm: string; text: string }> = {
  arm: {
    open: "Arm manual intervention",
    confirm: "Confirm arm",
    text: "If the app verifies an unexpected leg close, it can attempt to exit the remaining positions after 60 seconds.",
  },
  exit_now: {
    open: "Exit now",
    confirm: "Confirm exit now",
    text: "Ask the app to start an exit for the verified remaining positions.",
  },
  takeover: {
    open: "I'll handle it in Kite",
    confirm: "Confirm takeover",
    text: "Take over the timed exit in Kite. Independent protection stays active.",
  },
  resolve: {
    open: "Resolve flat incident",
    confirm: "Confirm resolution",
    text: "Ask the server to verify reconciliation and close this incident record.",
  },
};

function deadlineOf(incident: Incident | null) {
  return typeof incident?.deadline === "string" ? Date.parse(incident.deadline) : NaN;
}

function timing(sample: Sample, monotonic = performance.now(), wall = Date.now()) {
  const observed = Date.parse(sample.data.observed_at ?? "");
  const elapsed = Math.max(0, Number.isFinite(observed) ? monotonic - sample.receivedAt : wall - sample.wallTime);
  return { elapsed, now: (Number.isFinite(observed) ? observed : sample.wallTime) + elapsed };
}

function eligibleActions(data: ManualInterventionView, canArm: boolean, now: number): Action[] {
  if (data.enabled !== true) return [];
  const incident = data.incident;
  if (!incident) return data.armed === false && canArm ? ["arm"] : [];
  const legs = incident.legs;
  if (!incident.incident_id) return [];
  const hasEvidence = !incident.needs_action && Array.isArray(legs) && legs.length > 0;
  if (incident.state === "flat" && hasEvidence && legs.every((leg) => leg.remaining === 0)) return ["resolve"];
  if (incident.state === "waiting" && deadlineOf(incident) > now) {
    // Takeover only stops the timed exit, so it stays available once disarmed; Exit now still needs the armed state.
    return hasEvidence && data.armed === true ? ["exit_now", "takeover"] : ["takeover"];
  }
  return [];
}

function versionOf(data: ManualInterventionView) {
  const incident = data.incident;
  return JSON.stringify([
    data.enabled,
    data.armed,
    data.rearm_required,
    incident?.incident_id,
    incident?.state,
    incident?.detected_at,
    incident?.deadline,
    incident?.needs_action ?? null,
    incident?.legs?.map((leg) => [
      leg.instrument_token, leg.exchange, leg.tradingsymbol, leg.product, leg.expected, leg.remaining,
    ]),
  ]);
}

function armActionOf(run: OptionRun | undefined): ArmAction | null {
  return run?.status === "entered" && run.structure_digest && !run.protective_exit_unresolved && run.coverage === "known"
    ? { action: "arm", expected_generation: run.structure_generation, expected_structure_digest: run.structure_digest }
    : null;
}

function InterventionView({
  sample, available, checking, armAction, pending, error, onAction,
}: Readonly<{
  sample: Sample;
  available: boolean;
  checking: boolean;
  armAction: ArmAction | null;
  pending: boolean;
  error?: string;
  onAction: (action: ManualInterventionAction) => void;
}>) {
  const headingId = useId();
  const [clock, setClock] = useState(() => ({ monotonic: performance.now(), wall: Date.now() }));
  const [open, setOpen] = useState<Action | null>(null);
  useEffect(() => {
    const timer = window.setInterval(() => setClock({ monotonic: performance.now(), wall: Date.now() }), 250);
    return () => window.clearInterval(timer);
  }, []);

  const { data } = sample;
  const incident = data.incident;
  const deadline = deadlineOf(incident);
  const { now: currentTime, elapsed } = timing(sample, clock.monotonic, clock.wall);
  const fresh = available && elapsed < FRESH_MS;
  const canArm = armAction !== null;
  const actions = eligibleActions(data, canArm, currentTime);
  const seconds = Math.max(0, Math.ceil((deadline - currentTime) / 1000));
  const canConfirm = open !== null && fresh && !checking && !pending && actions.includes(open);

  function confirm() {
    const current = timing(sample);
    if (!canConfirm || !open || current.elapsed >= FRESH_MS || !eligibleActions(data, canArm, current.now).includes(open)) return;
    setOpen(null);
    if (open === "arm") {
      if (armAction) onAction(armAction);
    } else if (incident) {
      onAction({ action: open, incident_id: incident.incident_id });
    }
  }

  return (
    <section aria-labelledby={headingId} className="rounded-lg border bg-card p-3 text-foreground sm:p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id={headingId} className="text-sm font-semibold">Manual intervention</h2>
        {!incident ? <span className="text-xs text-muted-foreground">{data.armed ? "Armed" : data.rearm_required ? "Review new generation" : "Not armed"}</span> : null}
      </div>
      {incident ? (
        <div className="mt-3 space-y-2 text-sm">
          <p><strong>{STATUS[incident.state] ?? "Status unavailable"}</strong></p>
          {incident.legs?.length ? (
            <ul className="divide-y rounded-md border">
              {incident.legs.map((leg) => (
                <li key={`${leg.exchange}-${leg.instrument_token}-${leg.product}`} className="flex flex-wrap justify-between gap-x-3 px-2 py-1.5">
                  <span>{leg.tradingsymbol} <span className="text-muted-foreground">{leg.exchange} {leg.product}</span></span>
                  <span>{leg.remaining} left · {leg.expected} expected</span>
                </li>
              ))}
            </ul>
          ) : null}
          {incident.needs_action ? <p role="status" className="text-warn">Exit blocked · {plainWord(incident.needs_action)}</p> : null}
          {incident.state === "waiting" && Number.isFinite(deadline) ? (
            <p className="text-xs text-muted-foreground">
              Deadline {IST.format(deadline)} IST{seconds > 0 ? ` · ${seconds}s remaining` : " · waiting for server update"}
            </p>
          ) : null}
          {incident.state === "waiting" && !Number.isFinite(deadline) ? (
            <p className="text-xs text-muted-foreground">Waiting for a verified deadline.</p>
          ) : null}
        </div>
      ) : data.armed ? (
        <p className="mt-1 text-xs text-muted-foreground">Monitoring for an unexpected leg close.</p>
      ) : data.rearm_required ? (
        <p className="mt-1 text-xs text-muted-foreground">
          The structure changed. Review the new generation before arming its 60-second response window.
        </p>
      ) : null}
      {actions.length ? (
        <div className="mt-3 flex flex-wrap gap-2">
          {actions.map((action) => (
            <Button key={action} size="sm" variant={action === "exit_now" ? "destructive" : "outline"}
              disabled={!fresh || checking || pending} aria-expanded={open === action} onClick={() => setOpen(action)}>
              {COPY[action].open}
            </Button>
          ))}
        </div>
      ) : null}
      {open ? (
        <div role="group" aria-label="Confirm action" className="mt-2 rounded-md border p-3 text-sm">
          <p>{COPY[open].text}</p>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button size="sm" variant={open === "exit_now" ? "destructive" : "outline"} disabled={!canConfirm} onClick={confirm}>
              {COPY[open].confirm}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setOpen(null)}>Cancel</Button>
          </div>
        </div>
      ) : null}
      {!fresh && (actions.length || incident?.state === "waiting") ? (
        <p role="status" className="mt-2 text-xs text-muted-foreground">Waiting for current intervention status.</p>
      ) : null}
      {pending ? <p role="status" className="mt-2 text-xs text-muted-foreground">Checking the latest state and waiting for the server.</p> : null}
      {error ? <p role="alert" className="mt-2 text-sm text-destructive">{error}</p> : null}
    </section>
  );
}

export function ManualInterventionPanel({
  strategyId, optionRunId, run, deepLink = false, environment,
}: Readonly<{ strategyId: string; optionRunId: string; run?: OptionRun; deepLink?: boolean;
  /** The book the listed run was read from. A deep-linked run is scoped by its id alone. */
  environment?: string }>) {
  const client = useQueryClient();
  const key = hostedKeys.manualIntervention(strategyId, optionRunId);
  const query = useQuery({
    queryKey: key,
    queryFn: async ({ signal }): Promise<Sample> => ({
      data: await fetchManualIntervention(strategyId, optionRunId, signal),
      receivedAt: performance.now(),
      wallTime: Date.now(),
    }),
    refetchInterval: ({ state }) => state.data?.data.enabled && state.data.data.incident?.state !== "resolved" ? 2_000 : false,
    refetchOnMount: "always",
    retry: false,
  });
  const sample = query.data;
  const armAction = deepLink || run?.option_run_id !== optionRunId ? null : armActionOf(run);
  const mutation = useMutation({
    mutationFn: async ({ action, version }: { action: ManualInterventionAction; version: string }) => {
      const latest = await query.refetch();
      if (latest.isError || !latest.data) throw new Error("Could not verify current intervention status. Try again after it refreshes.");
      if (versionOf(latest.data.data) !== version ||
          !eligibleActions(latest.data.data, armAction !== null, timing(latest.data).now).includes(action.action)) {
        throw new Error("The intervention changed. Review the current status before responding.");
      }
      if (action.action === "arm") {
        const latestRun = await fetchOptionRun(strategyId, optionRunId, "no-store", environment);
        const latestArm = armActionOf(latestRun.run);
        if (latestRun.run?.option_run_id !== optionRunId || latestArm?.expected_generation !== action.expected_generation ||
            latestArm.expected_structure_digest !== action.expected_structure_digest) {
          throw new Error("The option run changed. Review the current run before arming.");
        }
      }
      return respondToManualIntervention(strategyId, optionRunId, action);
    },
    onSettled: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey: key }),
        client.invalidateQueries({ queryKey: hostedKeys.optionRun(strategyId, optionRunId) }),
        client.invalidateQueries({ queryKey: hostedKeys.optionRuns(strategyId) }),
      ]);
    },
  });

  if (!sample) {
    if (!deepLink && (query.isPending || (query.error instanceof ApiClientError && query.error.status === 404))) return null;
    return (
      <section className="rounded-lg border bg-card p-3 text-sm">
        <h2 className="font-semibold">Manual intervention</h2>
        <p role="status">{query.isPending ? "Checking intervention status…" : "Could not load intervention status."}</p>
        {query.isError ? <Button size="sm" variant="outline" onClick={() => void query.refetch()}>Try again</Button> : null}
      </section>
    );
  }
  const { data } = sample;
  if (data.enabled !== true) {
    return deepLink ? <p role="status" className="text-sm text-muted-foreground">Manual intervention is unavailable for this run.</p> : null;
  }
  const error = mutation.error instanceof ApiClientError && mutation.error.status === 409
    ? "The server could not apply this response. Review the refreshed intervention status before trying again."
    : mutation.error ? hostedErrorMessage(mutation.error) : undefined;
  const version = versionOf(data);
  return (
    <InterventionView
      key={JSON.stringify([strategyId, optionRunId, version, armAction, query.isError])}
      sample={sample}
      armAction={armAction}
      available={!query.isError}
      checking={query.isFetching}
      pending={mutation.isPending}
      error={error}
      onAction={(action) => mutation.mutate({ action, version })}
    />
  );
}

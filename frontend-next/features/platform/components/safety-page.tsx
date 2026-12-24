"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { Panel } from "@/components/operator/panel";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { platformKeys } from "@/features/platform/hooks/use-platform-queries";
import {
  accountCloseRunning, killSwitchRunning, safetyKeys, useAccountCloseProgress, useKillSwitchProgress,
  useSafetyPost, useSafetyReadiness,
} from "@/features/platform/hooks/use-safety-queries";
import { readinessChecks } from "@/features/platform/lib/readiness";
import { NO_CONFIRMATION, safetyRequestError } from "@/features/platform/lib/safety";
import { startKillSwitch } from "@/lib/platform/api";
import type { AccountCloseAccepted } from "@/lib/platform/types";

import { AccountClosePanel } from "./account-close-panel";
import { SafetyProgress } from "./safety-progress";
import { WriteClaimsPanel } from "./write-claims-panel";

const CONFIRM_KILL = "FLATTEN ALL";

export function SafetyPage() {
  const client = useQueryClient();
  const post = useSafetyPost();
  const [acceptedClose, setAcceptedClose] = useState<AccountCloseAccepted>();
  const [confirm, setConfirm] = useState("");
  const [killReason, setKillReason] = useState("");
  const [killError, setKillError] = useState("");

  const readiness = useSafetyReadiness();
  // After a failed read the last list may be out of date, so it is not shown as current.
  const problems = readiness.isError ? [] : readinessChecks(readiness.data).filter((check) => check.state === "problem");
  const blocked = !readiness.isError && readiness.data?.entry_open === false;
  const close = useAccountCloseProgress(acceptedClose);
  const kill = useMutation({ mutationFn: startKillSwitch });
  const killStatus = useKillSwitchProgress(kill.isPending);

  const accountStatus = close.status;
  const accountRunning = accountCloseRunning(accountStatus?.state ?? acceptedClose?.state);
  const killRunning = killSwitchRunning(killStatus.data);
  const killIncludesClose = accountStatus && killStatus.data?.account_close?.operation_id === accountStatus.operation_id;
  const checking = (close.active.isPending && !acceptedClose) || killStatus.isPending;
  const discoveryFailed = (close.active.isError && !acceptedClose) || killStatus.isError;
  const closeUnavailable = checking || discoveryFailed || accountRunning || killRunning;
  // An unreadable status must not disable the kill switch. The server joins a repeated request to a running one.
  const killUnavailable = killRunning;

  function refreshLiveSettings() {
    void client.invalidateQueries({ queryKey: platformKeys.liveSettings() });
    void client.invalidateQueries({ queryKey: platformKeys.status() });
    void client.invalidateQueries({ queryKey: safetyKeys.readiness });
  }

  function submitKillSwitch() {
    if (confirm !== CONFIRM_KILL || !killReason.trim() || killUnavailable) return;
    void post.run(async () => {
      setKillError("");
      setConfirm("");
      try {
        const result = await kill.mutateAsync({ confirm: CONFIRM_KILL, reason: killReason.trim() });
        await client.cancelQueries({ queryKey: safetyKeys.killSwitch });
        client.setQueryData(safetyKeys.killSwitch, result);
        setKillReason("");
      } catch (error) {
        setKillError(safetyRequestError(error));
      } finally {
        void killStatus.refetch();
        refreshLiveSettings();
      }
    });
  }

  return (
    <div className="mx-auto w-full min-w-0 max-w-4xl space-y-4 pb-6">
      <h1 className="text-xl font-semibold tracking-tight">Safety</h1>
      <Panel aria-labelledby="safety-state-heading" className="space-y-3 p-3 sm:p-5">
        <h2 id="safety-state-heading" className="text-lg font-semibold">Current state</h2>
        <p role="status" className="text-sm">
          {readiness.isError ? `Real-money trading checks could not be loaded. ${NO_CONFIRMATION}`
            : readiness.isPending ? "Checking whether real-money trading is ready…"
            : readiness.data.entry_open ? "Entry checks passed." : "A check is failing, so new real-money trades are blocked."}
        </p>
        {readiness.isError && (
          <Button variant="outline" size="sm" disabled={readiness.isFetching} onClick={() => void readiness.refetch()}>
            {readiness.isFetching ? "Checking…" : "Check again"}
          </Button>
        )}
        {problems.length > 0 && (
          <ul aria-label="Problems found" className="divide-y border-y text-sm">
            {problems.map((check) => (
              <li key={check.key} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 py-2.5">
                <div className="min-w-0 break-words">
                  <p className="font-medium">{check.text}</p>
                  {!check.blocksBuying ? <p className="text-muted-foreground">Does not block new trades.</p>
                    : blocked ? <p className="text-loss">Blocks new real-money trades.</p> : null}
                </div>
                {check.key === "broker" && (
                  <Button asChild variant="outline" size="sm">
                    <Link href="/settings?tab=connection">Go to Kite login</Link>
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}
        {blocked && !problems.some((check) => check.blocksBuying) && (
          <p className="text-sm">The server did not say which check is blocking trades.</p>
        )}
        <p className="text-sm text-muted-foreground">
          Real money is allowed or turned off for the whole account. Practice setups stay Practice either way.{" "}
          <Link href="/settings?tab=live-trading" className="rounded-sm font-medium text-foreground underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring">
            Real-money settings
          </Link>
        </p>
        {checking && <p role="status" className="text-sm">Checking what is running…</p>}
        {(discoveryFailed || (close.progress.isError && accountRunning)) && (
          <div className="space-y-2">
            <p role="alert" className="text-sm text-destructive">Could not check what is running. {NO_CONFIRMATION}</p>
            <Button variant="outline" size="sm" onClick={() => {
              if (accountStatus || acceptedClose) void close.progress.refetch();
              else void close.active.refetch();
              void killStatus.refetch();
            }}>Refresh status</Button>
          </div>
        )}
        {!checking && !discoveryFailed && !accountRunning && !killRunning && (
          <p className="text-sm text-muted-foreground">No account close or kill switch is in progress.</p>
        )}
        {acceptedClose && !accountStatus && accountRunning && (
          <p role="status" className="text-sm">Close account is in progress. Loading positions…</p>
        )}
        {accountStatus && !killIncludesClose && <SafetyProgress operation={accountStatus} />}
        {killStatus.data && <SafetyProgress operation={killStatus.data.account_close} killSwitch={killStatus.data} />}
      </Panel>

      <AccountClosePanel
        unavailable={closeUnavailable}
        post={post}
        onAccepted={(accepted) => {
          setAcceptedClose(accepted);
          refreshLiveSettings();
        }}
        onUnconfirmed={() => {
          setAcceptedClose(undefined);
          void close.active.refetch();
          refreshLiveSettings();
        }}
      />

      <Panel aria-labelledby="kill-switch-heading" className="space-y-4 p-3 sm:p-5">
        <h2 id="kill-switch-heading" className="text-lg font-semibold">Kill switch</h2>
        <p className="text-sm text-muted-foreground">
          Turns off new real-money trades and stops all strategies. It tries to close every open position in Kite on supported exchanges,
          including positions you opened yourself. It also closes practice positions. Holdings, commodities and currency stay in Kite.
        </p>
        <p className="text-sm text-muted-foreground">
          Real-money trading stays off until you turn it back on in{" "}
          <Link href="/settings?tab=live-trading" className="rounded-sm font-medium text-primary underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring">
            Settings
          </Link>.
        </p>
        <form className="max-w-md space-y-3" onSubmit={(event) => { event.preventDefault(); submitKillSwitch(); }}>
          <div className="space-y-2">
            <Label htmlFor="kill-switch-confirm">Type FLATTEN ALL to confirm</Label>
            <Input id="kill-switch-confirm" required value={confirm} onChange={(event) => setConfirm(event.target.value)} autoComplete="off" spellCheck={false} />
          </div>
          <div className="space-y-2">
            <Label htmlFor="kill-switch-reason">Reason for using the kill switch</Label>
            <Textarea id="kill-switch-reason" value={killReason} onChange={(event) => setKillReason(event.target.value)} required maxLength={1000} />
          </div>
          <Button type="submit" variant="destructive" className="text-background dark:bg-destructive dark:hover:bg-destructive/90"
            disabled={killUnavailable || post.pending || confirm !== CONFIRM_KILL || !killReason.trim()}>
            {kill.isPending ? "Sending…" : "Activate kill switch"}
          </Button>
          {killError && <p role="alert" className="text-sm text-destructive">{killError}</p>}
        </form>
      </Panel>

      <WriteClaimsPanel post={post} />
    </div>
  );
}

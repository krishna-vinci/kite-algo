"use client";

/**
 * Who approves trades, and the exact authorization behind automatic trading.
 *
 * The panel never issues an authorization on its own: switching mode is one
 * owner click and issuing the grant is another, and the grant is only ever
 * created after the owner has read the account, version, environment and limits
 * it will be bound to. Revocation is described as what it is - it stops later
 * dispatch, it does not cancel an order a broker already holds.
 */

import { useMemo, useState } from "react";
import { KeyRoundIcon, Loader2Icon, ShieldCheckIcon, ShieldOffIcon } from "lucide-react";
import { toast } from "sonner";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  LIMIT_FIELDS,
  LimitsFields,
  type LimitDraft,
  limitsDraftFromPolicy,
  limitsPayload,
} from "@/features/strategies/components/hosted-limits-fields";
import {
  useAdmissionPolicy,
  useAuthorization,
  useExecutionGrants,
  useIssueExecutionGrant,
  useRevokeExecutionGrant,
  useSaveAdmissionPolicy,
  useSetAuthorizationMode,
} from "@/features/strategies/hooks/use-hosted-strategies-queries";
import {
  formatTimestamp,
  hostedErrorMessage,
  newIdempotencyKey,
} from "@/features/strategies/lib/format";
import {
  APPROVAL_BASED,
  AUTONOMOUS,
  authorizationModeExplanation,
  authorizationModeLabel,
  environmentLabel,
  supportedExecutionModes,
  versionCapabilities,
} from "@/features/strategies/lib/modes";
import { rupees } from "@/lib/format";
import type {
  ExecutionGrant,
  HostedStrategy,
  HostedStrategyOptions,
  HostedVersion,
  PolicySnapshot,
} from "@/lib/hosted-strategies/types";

function limitsList(snapshot: PolicySnapshot | null | undefined): { label: string; value: string }[] {
  const admission = snapshot?.admission;
  if (!admission) return [];
  return LIMIT_FIELDS.flatMap((field) => {
    const value = admission[field.key];
    if (value === null || value === undefined) return [];
    const money = field.key.endsWith("_inr");
    return [
      {
        label: field.label.replace(/ \(₹\)$/, ""),
        value: money ? rupees(value) : value.toLocaleString("en-IN"),
      },
    ];
  });
}

function GrantFacts({ grant }: Readonly<{ grant: ExecutionGrant }>) {
  const limits = limitsList(grant.policy_snapshot);
  return (
    <>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-3 lg:grid-cols-4">
        {limits.map((limit) => (
          <div key={limit.label}>
            <dt className="text-muted-foreground">{limit.label}</dt>
            <dd className="font-medium">{limit.value}</dd>
          </div>
        ))}
      </dl>
      <p className="text-muted-foreground">
        Version {grant.version_number}, {environmentLabel(grant.execution_environment)}. Approved{" "}
        {formatTimestamp(grant.issued_at)}
        {grant.expires_at ? `, until ${formatTimestamp(grant.expires_at)}` : ", until you stop it"}.
      </p>
    </>
  );
}

export function HostedAuthorizationPanel({
  strategy,
  versions,
  options,
}: Readonly<{
  strategy: HostedStrategy;
  versions: HostedVersion[];
  options: HostedStrategyOptions | undefined;
}>) {
  const strategyId = strategy.strategy_id;
  const authorizationQuery = useAuthorization(strategyId);
  const grantsQuery = useExecutionGrants(strategyId);
  const policyQuery = useAdmissionPolicy(strategyId);
  const setMode = useSetAuthorizationMode(strategyId);
  const issueGrant = useIssueExecutionGrant(strategyId);
  const revokeGrant = useRevokeExecutionGrant(strategyId);
  const savePolicy = useSaveAdmissionPolicy(strategyId);

  const status = authorizationQuery.data;
  const newestVersion = versions.length > 0 ? versions[versions.length - 1] : undefined;
  // Drafts are held separately from the server state they default from, so
  // nothing has to be copied into component state inside an effect.
  const [versionOverride, setVersionOverride] = useState<string | null>(null);
  const [environmentOverride, setEnvironmentOverride] = useState<string | null>(null);
  const [expiresAt, setExpiresAt] = useState("");
  const [limitsDraft, setLimitsDraft] = useState<LimitDraft | null>(null);
  const [revoking, setRevoking] = useState(false);
  const [changing, setChanging] = useState(false);
  const [revokeReason, setRevokeReason] = useState("");

  const versionId = versionOverride ?? newestVersion?.version_id ?? "";
  const environment = environmentOverride ?? strategy.default_execution_mode;
  const limits =
    limitsDraft ??
    limitsDraftFromPolicy(
      (policyQuery.data as unknown as Record<string, unknown> | null) ?? null,
    );
  const selectedVersion = versions.find((version) => version.version_id === versionId) ?? newestVersion;
  // The version's own snapshot says whether it can propose a trade at all. A
  // version that cannot trade has nothing for anyone to approve, and the panel
  // says so instead of presenting the two lanes as if it did.
  const hasTradeCapability = versionCapabilities(selectedVersion).trade;
  const mode = status?.authorization_mode ?? strategy.authorization_mode ?? APPROVAL_BASED;
  const grant = status?.active_grant ?? null;
  const grantUsable = Boolean(status?.grant_usable);
  const limitsEntered = Object.keys(limitsPayload(limits)).length > 0;

  const summary = useMemo(() => {
    const versionLabel = selectedVersion ? `version ${selectedVersion.version}` : "an unselected version";
    const entered = limitsPayload(limits);
    const limitText =
      Object.keys(entered).length > 0
        ? Object.entries(entered)
            .map(([key, value]) => {
              const label = LIMIT_FIELDS.find((field) => field.key === key)?.label ?? key;
              return `${label.replace(/ \(₹\)$/, "").toLowerCase()} ${
                key.endsWith("_inr") ? rupees(value) : value
              }`;
            })
            .join(", ")
        : "no limits yet";
    return `You allow ${versionLabel} of ${strategy.name} to trade without asking on ${environmentLabel(
      environment,
    )}, within: ${limitText}${expiresAt ? `, until ${expiresAt}` : ", until you stop it"}.`;
  }, [environment, expiresAt, limits, selectedVersion, strategy.name]);

  async function changeMode(next: string) {
    try {
      const result = await setMode.mutateAsync({
        mode: next === AUTONOMOUS ? AUTONOMOUS : APPROVAL_BASED,
        reason: "changed in the strategy page",
      });
      toast.success(
        result.changed
          ? next === AUTONOMOUS
            ? "Now set the limits and approve them. It cannot trade until you do."
            : "Every trade now waits for your approval."
          : "No change needed.",
      );
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  async function authorize() {
    if (!selectedVersion) {
      toast.error("Add the strategy code first.");
      return;
    }
    if (!limitsEntered) {
      toast.error("Set your limits first.");
      return;
    }
    try {
      if (mode !== AUTONOMOUS) {
        await setMode.mutateAsync({ mode: AUTONOMOUS, reason: "required by the authorization" });
      }
      await savePolicy.mutateAsync(limitsPayload(limits));
      const created = await issueGrant.mutateAsync({
        idempotency_key: newIdempotencyKey("grant"),
        version_id: selectedVersion.version_id,
        execution_environment: environment,
        expires_at: expiresAt ? new Date(expiresAt).toISOString() : null,
      });
      toast.success(
        created.idempotent
          ? "This was already approved."
          : "Approved. You can stop it here at any time.",
      );
      setChanging(false);
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  async function confirmRevoke() {
    try {
      await revokeGrant.mutateAsync({ grant_id: grant?.grant_id ?? null, reason: revokeReason || null });
      toast.success(
        "Stopped. It can no longer trade without asking. Orders already at Kite are not cancelled.",
      );
      setRevoking(false);
      setRevokeReason("");
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  if (authorizationQuery.isLoading) {
    return <Skeleton className="h-40 w-full rounded-lg" />;
  }
  if (authorizationQuery.isError) {
    return (
      <Alert variant="destructive">
        <AlertTitle>Could not load the approval</AlertTitle>
        <AlertDescription>{hostedErrorMessage(authorizationQuery.error)}</AlertDescription>
      </Alert>
    );
  }

  return (
    <div className="flex flex-col gap-5">
      <div className="grid gap-3 md:grid-cols-2">
        <button
          type="button"
          onClick={() => changeMode(APPROVAL_BASED)}
          aria-pressed={mode === APPROVAL_BASED}
          disabled={setMode.isPending}
          className={`flex flex-col justify-start rounded-lg border p-3 text-left text-sm transition ${
            mode === APPROVAL_BASED ? "border-primary/60 bg-primary/5" : "border-border/70 hover:bg-muted/40"
          }`}
        >
          <span className="font-semibold">{authorizationModeLabel(APPROVAL_BASED)}</span>
          <span className="mt-1 block text-xs text-muted-foreground">
            {authorizationModeExplanation(APPROVAL_BASED)}
          </span>
        </button>
        <button
          type="button"
          onClick={() => changeMode(AUTONOMOUS)}
          aria-pressed={mode === AUTONOMOUS}
          disabled={setMode.isPending}
          className={`flex flex-col justify-start rounded-lg border p-3 text-left text-sm transition ${
            mode === AUTONOMOUS ? "border-primary/60 bg-primary/5" : "border-border/70 hover:bg-muted/40"
          }`}
        >
          <span className="font-semibold">{authorizationModeLabel(AUTONOMOUS)}</span>
          <span className="mt-1 block text-xs text-muted-foreground">
            {authorizationModeExplanation(AUTONOMOUS)}
          </span>
        </button>
      </div>

      {!status?.policy_concrete ? (
        <Alert>
          <AlertTitle>No limits are set</AlertTitle>
          <AlertDescription>
            It cannot trade without asking until you set your own limits below.
          </AlertDescription>
        </Alert>
      ) : null}

      {selectedVersion && !hasTradeCapability ? (
        <p className="text-xs text-muted-foreground" data-testid="authorization-no-trade-capability">
          This version is not allowed to ask for trades, so it will never place an order.
        </p>
      ) : null}

      {grant ? (
        <div className="flex flex-col gap-3 rounded-lg border border-border/70 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex items-center gap-2 text-sm font-semibold">
              <ShieldCheckIcon className="size-4" aria-hidden />
              {grantUsable
                ? "Allowed to trade within these limits"
                : "The approval no longer works. Approve again to continue."}
            </span>
            {grantUsable ? (
              revoking ? (
                <div className="flex items-center gap-2">
                  <Button variant="ghost" size="sm" onClick={() => setRevoking(false)}>
                    Cancel
                  </Button>
                  <Button
                    variant="destructive"
                    size="sm"
                    onClick={confirmRevoke}
                    disabled={revokeGrant.isPending}
                  >
                    {revokeGrant.isPending ? (
                      <Loader2Icon className="size-4 animate-spin" aria-hidden />
                    ) : (
                      <ShieldOffIcon className="size-4" aria-hidden />
                    )}
                    Stop automatic trading
                  </Button>
                </div>
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  <Button variant="outline" size="sm" onClick={() => setChanging((value) => !value)}>
                    {changing ? "Keep these limits" : "Change limits"}
                  </Button>
                  <Button variant="outline" size="sm" onClick={() => setRevoking(true)}>
                    <ShieldOffIcon className="size-4" aria-hidden />
                    Stop automatic trading
                  </Button>
                </div>
              )
            ) : null}
          </div>
          <GrantFacts grant={grant} />
          {revoking ? (
            <Input
              aria-label="Reason for stopping"
              placeholder="Reason (optional)"
              value={revokeReason}
              onChange={(event) => setRevokeReason(event.target.value)}
            />
          ) : null}
          {(status?.blocking_reasons.length ?? 0) > 0 ? (
            <ul className="list-disc pl-4 text-xs text-muted-foreground">
              {status?.blocking_reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          ) : null}
          <p className="text-xs text-muted-foreground">
            Stopping blocks later trades. It does not cancel orders already at Kite.
          </p>
        </div>
      ) : null}

      {!grant || !grantUsable || changing ? (
        <div className="flex flex-col gap-4 rounded-lg border border-border/70 p-4">
          <p className="flex items-center gap-2 text-sm font-semibold">
            <KeyRoundIcon className="size-4" aria-hidden />
            {changing ? "New limits" : "Set limits and approve"}
          </p>
          <div className="grid gap-4 md:grid-cols-2">
            <div className="grid gap-1.5">
              <Label htmlFor="grant-version">Version</Label>
              <Select value={selectedVersion?.version_id ?? ""} onValueChange={setVersionOverride}>
                <SelectTrigger id="grant-version" className="w-full">
                  <SelectValue placeholder="Select a version" />
                </SelectTrigger>
                <SelectContent>
                  {versions.map((version) => (
                    <SelectItem key={version.version_id} value={version.version_id}>
                      Version {version.version}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="grant-environment">Trades with</Label>
              <Select value={environment} onValueChange={setEnvironmentOverride}>
                <SelectTrigger id="grant-environment" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {supportedExecutionModes(options).map((modeCode) => (
                    <SelectItem key={modeCode} value={modeCode}>
                      {environmentLabel(modeCode)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5 md:col-span-2">
              <Label htmlFor="grant-expiry">Until (optional)</Label>
              <Input
                id="grant-expiry"
                type="datetime-local"
                value={expiresAt}
                onChange={(event) => setExpiresAt(event.target.value)}
              />
              <p className="text-xs text-muted-foreground">
                Leave empty to allow it until you stop it or change the code or limits.
              </p>
            </div>
          </div>
          <LimitsFields limits={limits} onChange={setLimitsDraft} idPrefix="auth-limit" />
          <p className="text-sm" data-testid="grant-summary">
            {summary}
          </p>
          <div className="flex items-center gap-3">
            <Button
              onClick={authorize}
              className={environment === "live" ? "bg-live text-primary-foreground hover:bg-live/90" : undefined}
              disabled={issueGrant.isPending || savePolicy.isPending || setMode.isPending}
            >
              {issueGrant.isPending || savePolicy.isPending || setMode.isPending ? (
                <Loader2Icon className="size-4 animate-spin" aria-hidden />
              ) : (
                <ShieldCheckIcon className="size-4" aria-hidden />
              )}
              {environment === "live" ? "Approve for real money" : "Approve"}
            </Button>
            {!limitsEntered ? (
              <span className="text-xs text-muted-foreground">
                Set at least one limit. Nothing is assumed for you.
              </span>
            ) : null}
          </div>
        </div>
      ) : null}

      {(grantsQuery.data?.length ?? 0) > 0 ? (
        <div className="flex flex-col gap-2">
          <p className="text-sm font-medium">Earlier approvals</p>
          <ul className="flex flex-col gap-2" data-testid="grant-history">
            {grantsQuery.data?.slice(0, 5).map((row) => (
              <li
                key={row.grant_id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 px-3 py-2 text-xs text-muted-foreground"
              >
                <span>
                  Version {row.version_number}, {environmentLabel(row.execution_environment)}: {row.status}
                  {row.expires_at ? ` · expires ${formatTimestamp(row.expires_at)}` : ""}
                </span>
                <span>
                  {row.revoked_at
                    ? `stopped ${formatTimestamp(row.revoked_at)}`
                    : row.superseded_at
                      ? `replaced ${formatTimestamp(row.superseded_at)}`
                      : formatTimestamp(row.issued_at)}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

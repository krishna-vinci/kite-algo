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

import { useState } from "react";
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
import type { SetupRisk } from "@/lib/owner/strategies-v2";
import type {
  AdmissionPolicy,
  ExecutionGrant,
  HostedStrategy,
  HostedStrategyOptions,
  HostedVersion,
  PolicySnapshot,
  SharedOptionsFunding,
} from "@/lib/hosted-strategies/types";

const GRANT_STATUS: Record<string, string> = {
  active: "active",
  revoked: "stopped",
  superseded: "replaced",
  expired: "expired",
};

const POOL_FIELDS = [
  ["trading_budget_inr", "Shared options trading budget (₹)"],
  ["investing_reserve_inr", "Investing reserve (₹)"],
  ["cash_buffer_inr", "Cash buffer (₹)"],
] as const;
const EMPTY_POOL = { trading_budget_inr: "", investing_reserve_inr: "", cash_buffer_inr: "" };
// The account split reuses the pool amounts and validation; only the first label differs.
const ACCOUNT_FIELDS = [["trading_budget_inr", "Account trading budget (₹)"], POOL_FIELDS[1], POOL_FIELDS[2]] as const;

function poolAmounts(draft: typeof EMPTY_POOL): SharedOptionsFunding | null {
  const values = POOL_FIELDS.map(([key]) => {
    const value = draft[key].trim();
    return /^\d+(\.\d{1,2})?$/.test(value) ? Number(value) : NaN;
  });
  const [trading, reserve, buffer] = values;
  return values.every(Number.isFinite) && trading > 0
    ? { policy_version: 1, trading_budget_inr: trading, investing_reserve_inr: reserve, cash_buffer_inr: buffer }
    : null;
}

function savedLimitsKey(policy: AdmissionPolicy | null | undefined) {
  return JSON.stringify([policy?.account_id, policy?.allocation_inr, policy?.daily_loss_budget_inr, policy?.has_legacy_gross_limit]);
}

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
  const shared = grant.policy_snapshot?.shared_options_funding;
  const account = grant.policy_snapshot?.account_funding;
  if (shared) {
    limits.push(...POOL_FIELDS.map(([key, label]) => ({ label: label.replace(/ \(₹\)$/, ""), value: rupees(shared[key]) })));
  }
  if (account) {
    limits.push(...ACCOUNT_FIELDS.map(([key, label]) => ({ label: label.replace(/ \(₹\)$/, ""), value: rupees(account[key]) })));
  }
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
        Version {grant.version_number}, {environmentLabel(grant.execution_environment)}. Allowed{" "}
        {formatTimestamp(grant.issued_at)}
        {grant.expires_at ? `, until ${formatTimestamp(grant.expires_at)}` : ", until you stop it"}.
      </p>
      {account ? (
        <p className="text-sm text-muted-foreground" data-testid="grant-account-split">
          Its account funding split is pinned to this permission. Allowing it again without the split removes it.
        </p>
      ) : null}
      {grant.policy_snapshot?.setup_loss_stop ? (
        <p className="text-sm text-muted-foreground">Setup loss stop enabled for reconciled intraday share positions.</p>
      ) : null}
    </>
  );
}

export function HostedAuthorizationPanel({
  strategy,
  versions,
  options,
  risk,
}: Readonly<{
  strategy: HostedStrategy;
  risk?: SetupRisk;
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
  const [poolDraft, setPoolDraft] = useState<{ key: string; values: typeof EMPTY_POOL } | null>(null);
  const [setupStopOverride, setSetupStopOverride] = useState<{ key: string; enabled: boolean } | null>(null);
  const [reviewedClear, setReviewedClear] = useState<string | null>(null);
  const [clearingLimits, setClearingLimits] = useState(false);
  // `null` values is an explicit "no split"; no override follows the pinned split of the active permission.
  const [accountOverride, setAccountOverride] = useState<{ key: string; values: typeof EMPTY_POOL | null } | null>(null);
  const [droppedSplitAck, setDroppedSplitAck] = useState<string | null>(null);
  const [reviewedDaily, setReviewedDaily] = useState<string | null>(null);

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
  const activeSharedGrant = Boolean(grant?.policy_snapshot?.shared_options_funding);
  const entered = limitsPayload(limits);
  const limitsEntered = Boolean(entered.allocation_inr);
  const poolKey = JSON.stringify([strategyId, selectedVersion?.version_id, environment, strategy.default_account_scope]);
  const currentPool = poolDraft?.key === poolKey ? poolDraft.values : null;
  // An active permission's pinned split carries into a renewal on the same environment; dropping it is a visible choice.
  const pinnedAccount = grant?.policy_snapshot?.account_funding ?? null;
  const pinnedAccountDraft = pinnedAccount && grant?.execution_environment === environment ? {
    trading_budget_inr: String(pinnedAccount.trading_budget_inr),
    investing_reserve_inr: String(pinnedAccount.investing_reserve_inr),
    cash_buffer_inr: String(pinnedAccount.cash_buffer_inr),
  } : null;
  const accountSplit = currentPool ? null : accountOverride?.key === poolKey ? accountOverride.values : pinnedAccountDraft;
  const accountFunding = accountSplit ? poolAmounts(accountSplit) : null;
  const dropsPinnedSplit = Boolean(pinnedAccount) && accountSplit === null;
  const dropKey = JSON.stringify([poolKey, grant?.grant_id]);
  const dropBlocked = dropsPinnedSplit && droppedSplitAck !== dropKey;
  const splitBlocked = accountSplit !== null && accountFunding === null;
  const savedLimits = policyQuery.data;
  const sharedVersion = mode === AUTONOMOUS && hasTradeCapability && Boolean(selectedVersion &&
    status?.shared_options_version_ids?.includes(selectedVersion.version_id));
  const hasSavedLimits = savedLimits?.allocation_inr != null || savedLimits?.daily_loss_budget_inr != null;
  // A new bounded code-options permission cannot carry a daily loss limit; it has to be cleared first.
  const optionsBounded = hasTradeCapability && Boolean(selectedVersion &&
    status?.shared_options_version_ids?.includes(selectedVersion.version_id)) &&
    selectedVersion?.risk_policy?.naked_permitted !== true;
  const savedDailySet = savedLimits?.daily_loss_budget_inr != null;
  const dailyBlocked = !currentPool && optionsBounded && (entered.daily_loss_budget_inr !== undefined || savedDailySet);
  const dailyKey = JSON.stringify([poolKey, savedLimitsKey(savedLimits)]);
  const canShareFunds = sharedVersion && policyQuery.isSuccess && !hasSavedLimits &&
    (savedLimits === null || savedLimits?.has_legacy_gross_limit === false);
  const canClearLimits = sharedVersion && policyQuery.isSuccess && hasSavedLimits && !activeSharedGrant &&
    savedLimits?.has_legacy_gross_limit === false;
  const clearKey = JSON.stringify([poolKey, savedLimitsKey(savedLimits), status?.policy_hash, grant?.grant_id]);
  const confirmingClear = canClearLimits && reviewedClear === clearKey;
  const sharedFunding = currentPool ? poolAmounts(currentPool) : null;
  const canChooseSetupStop = status?.setup_loss_stop_supported === true && mode === AUTONOMOUS &&
    environment === "live" && hasTradeCapability && !selectedVersion?.risk_policy?.allowed_structure_families?.length;
  const pinnedSetupStop = grant?.version_id === selectedVersion?.version_id &&
    grant?.execution_environment === environment && Boolean(grant?.policy_snapshot?.setup_loss_stop);
  const setupStop = currentPool === null && (setupStopOverride?.key === poolKey ? setupStopOverride.enabled : pinnedSetupStop);
  const setupStopReady = canChooseSetupStop && entered.allocation_inr > 0 &&
    typeof entered.daily_loss_budget_inr === "number" && entered.daily_loss_budget_inr >= 0;
  const versionLabel = selectedVersion ? `version ${selectedVersion.version}` : "an unselected version";
  const limitText = currentPool
    ? sharedFunding
      ? POOL_FIELDS.map(([key, label]) => `${label.replace(/ \(₹\)$/, "").toLowerCase()} ${rupees(sharedFunding[key])}`).join(", ")
      : "shared funding amounts pending"
    : LIMIT_FIELDS.flatMap(({ key, label }) => {
        const value = entered[key];
        return value === undefined ? [] : [`${label.replace(/ \(₹\)$/, "").toLowerCase()} ${rupees(value)}`];
      }).join(", ") || "no money set yet";
  const summary = `You allow ${versionLabel} of ${strategy.name} to trade by itself on ${environmentLabel(
    environment,
  )}, within: ${limitText}${accountFunding ? `, with an account funding split (trading budget ${rupees(accountFunding.trading_budget_inr)}, investing reserve ${rupees(accountFunding.investing_reserve_inr)}, cash buffer ${rupees(accountFunding.cash_buffer_inr)})` : ""}${setupStop ? ", with a setup loss stop" : ""}${expiresAt ? `, until ${expiresAt}` : ", until you stop it"}.`;

  async function changeMode(next: string) {
    try {
      const result = await setMode.mutateAsync({
        mode: next === AUTONOMOUS ? AUTONOMOUS : APPROVAL_BASED,
        reason: "changed in the strategy page",
      });
      toast.success(
        result.changed
          ? next === AUTONOMOUS
            ? "Now set its money and allow it. It cannot trade by itself until you do."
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
    if (currentPool && (!canShareFunds || !sharedFunding)) {
      toast.error("Confirm all shared funding amounts for an eligible code options version.");
      return;
    }
    if (setupStop && !setupStopReady) {
      toast.error("Set the individual allocation and daily loss threshold for this live setup.");
      return;
    }
    if (!currentPool && !limitsEntered) {
      toast.error("Set the money for this strategy first.");
      return;
    }
    if (splitBlocked) {
      toast.error("Confirm all account funding amounts, or remove the split.");
      return;
    }
    if (dropBlocked) {
      toast.error("Confirm that its current account funding split is removed, or keep it.");
      return;
    }
    if (dailyBlocked) {
      toast.error("Clear the daily loss limit first. A bounded options permission does not use one.");
      return;
    }
    try {
      if (mode !== AUTONOMOUS) {
        await setMode.mutateAsync({ mode: AUTONOMOUS, reason: "needed to allow it" });
      }
      if (!currentPool) await savePolicy.mutateAsync(limitsPayload(limits));
      const created = await issueGrant.mutateAsync({
        idempotency_key: newIdempotencyKey("grant"),
        version_id: selectedVersion.version_id,
        execution_environment: environment,
        expires_at: expiresAt ? new Date(expiresAt).toISOString() : null,
        ...(currentPool && sharedFunding ? { shared_options_funding: sharedFunding } : {}),
        ...(accountFunding ? { account_funding: accountFunding } : {}),
        ...(setupStop ? { setup_loss_stop: true } : {}),
      });
      toast.success(
        created.idempotent
          ? "This was already allowed."
          : "Allowed. You can stop it here at any time.",
      );
      setChanging(false);
      setPoolDraft(null);
      setAccountOverride(null);
      setSetupStopOverride(null);
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  async function clearSavedDailyLimit() {
    if (reviewedDaily !== dailyKey || !savedDailySet) return;
    try {
      await savePolicy.mutateAsync({ daily_loss_budget_inr: null });
      setLimitsDraft({ ...limits, daily_loss_budget_inr: "" });
      toast.success("Daily loss limit cleared. Allow it again to use the new setting.");
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    } finally {
      setReviewedDaily(null);
    }
  }

  async function clearSavedLimits() {
    if (!confirmingClear || !savedLimits || !selectedVersion) return;
    setClearingLimits(true);
    try {
      const [latest, permission] = await Promise.all([policyQuery.refetch(), authorizationQuery.refetch()]);
      if (latest.isError || permission.isError || savedLimitsKey(latest.data) !== savedLimitsKey(savedLimits) ||
          permission.data?.policy_hash !== status?.policy_hash || permission.data?.authorization_mode !== AUTONOMOUS ||
          permission.data.active_grant?.grant_id !== grant?.grant_id ||
          permission.data.active_grant?.policy_snapshot?.shared_options_funding ||
          !permission.data.shared_options_version_ids?.includes(selectedVersion.version_id)) {
        throw new Error("The saved limits or permission changed. Review them before clearing.");
      }
      await savePolicy.mutateAsync({
        ...(savedLimits.allocation_inr != null ? { allocation_inr: null } : {}),
        ...(savedLimits.daily_loss_budget_inr != null ? { daily_loss_budget_inr: null } : {}),
      });
      setLimitsDraft(null);
      setSetupStopOverride(null);
      toast.success("Individual limits cleared. Review and allow a new permission before automatic trading can continue.");
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    } finally {
      setReviewedClear(null);
      setClearingLimits(false);
    }
  }

  async function confirmRevoke() {
    try {
      await revokeGrant.mutateAsync({ grant_id: grant?.grant_id ?? null, reason: revokeReason || null });
      toast.success(
        "Stopped. It can no longer trade by itself. Orders already at Kite are not cancelled.",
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
        <AlertTitle>Could not load the permission</AlertTitle>
        <AlertDescription>{hostedErrorMessage(authorizationQuery.error)}</AlertDescription>
      </Alert>
    );
  }

  return (
    <div className="flex flex-col gap-5">
      <section aria-label="Setup exposure" className="space-y-2 rounded-lg border p-3 text-sm tabular-nums">
        <h3 className="font-semibold">This setup · {environmentLabel(strategy.default_execution_mode)}</h3>
        <p>
          {policyQuery.isError || policyQuery.isLoading ? "Saved limits unavailable" : (
            <>Saved allocation {savedLimits?.allocation_inr == null ? "unset" : rupees(savedLimits.allocation_inr)}
              {" · "}Daily loss limit {savedLimits?.daily_loss_budget_inr == null ? "unset" : rupees(savedLimits.daily_loss_budget_inr)}</>
          )}
        </p>
        {risk ? (
          <>
            <p>Reserved for pending requests {rupees(risk.pending_inr)}
              {strategy.default_execution_mode === "live" && (
                <> · Available account margin at reservation · {risk.margin_as_of
                  ? `${rupees(risk.available_margin_inr)} (${formatTimestamp(risk.margin_as_of)})`
                  : "unavailable"}</>
              )}
            </p>
            <p className="text-muted-foreground">
              {risk.total ? `By underlying · ${risk.covered} of ${risk.total} open positions identified` : "No open positions reported"}
            </p>
            {risk.concentration.map((group) => (
              <p key={[group.underlying, group.exchange, group.product, group.unit].join("/")}>
                <strong>{group.underlying}</strong> {group.exchange} {group.product} · {group.unit} · {group.long_qty} long · {group.short_qty} short
              </p>
            ))}
          </>
        ) : <p className="text-muted-foreground">Reservations and exposure unavailable</p>}
      </section>
      <div className="grid gap-3 md:grid-cols-2">
        <button
          type="button"
          onClick={() => changeMode(APPROVAL_BASED)}
          aria-pressed={mode === APPROVAL_BASED}
          disabled={setMode.isPending || clearingLimits}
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
          disabled={setMode.isPending || clearingLimits}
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
          <AlertTitle>No money is set</AlertTitle>
          <AlertDescription>
            It cannot trade by itself until you set its money below.
          </AlertDescription>
        </Alert>
      ) : null}

      {selectedVersion && !hasTradeCapability ? (
        <p className="text-xs text-muted-foreground" data-testid="authorization-no-trade-capability">
          This version does not place trades, so it will never place an order.
        </p>
      ) : null}

      {grant ? (
        <div className="flex flex-col gap-3 rounded-lg border border-border/70 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex items-center gap-2 text-sm font-semibold">
              <ShieldCheckIcon className="size-4" aria-hidden />
              {grantUsable
                ? "Allowed to trade by itself within"
                : "The permission no longer works. Allow it again to continue."}
            </span>
            {grantUsable || activeSharedGrant ? (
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
                    Stop trading by itself
                  </Button>
                </div>
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  {grantUsable ? <Button variant="outline" size="sm" onClick={() => setChanging((value) => !value)}>
                    {changing ? "Keep this money" : "Change money"}
                  </Button> : null}
                  <Button variant="outline" size="sm" onClick={() => setRevoking(true)}>
                    <ShieldOffIcon className="size-4" aria-hidden />
                    Stop trading by itself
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
            {changing ? "New money" : "Set money and allow"}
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
                Leave empty to allow it until you stop it or change its code or money.
              </p>
            </div>
          </div>
          {canClearLimits ? (
            confirmingClear ? (
              <div className="grid justify-items-start gap-2 rounded-md border p-3">
                <p className="text-sm">This clears the saved {[
                  savedLimits?.allocation_inr == null ? null : `allocation of ${rupees(savedLimits.allocation_inr)}`,
                  savedLimits?.daily_loss_budget_inr == null ? null : `daily loss limit of ${rupees(savedLimits.daily_loss_budget_inr)}`,
                ].filter(Boolean).join(" and ")}. This invalidates any permission based on these limits.
                  Orders already at Kite are unaffected. Shared funding requires a separate permission.</p>
                <div className="flex flex-wrap gap-2">
                  <Button variant="destructive" size="sm" disabled={clearingLimits || savePolicy.isPending}
                    onClick={clearSavedLimits}>Confirm clear limits</Button>
                  <Button variant="ghost" size="sm" disabled={clearingLimits}
                    onClick={() => setReviewedClear(null)}>Cancel</Button>
                </div>
              </div>
            ) : (
              <Button variant="outline" size="sm" className="w-fit" disabled={clearingLimits || issueGrant.isPending || savePolicy.isPending}
                onClick={() => setReviewedClear(clearKey)}>Clear saved individual limits</Button>
            )
          ) : null}
          {sharedVersion && hasSavedLimits && activeSharedGrant ? (
            <p className="text-sm text-muted-foreground">Stop the current shared permission before clearing individual limits.</p>
          ) : null}
          {sharedVersion && savedLimits?.has_legacy_gross_limit === true ? (
            <p className="text-sm text-muted-foreground">A legacy gross limit prevents switching to shared funds here.</p>
          ) : null}
          {canShareFunds || currentPool ? (
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={currentPool !== null} disabled={issueGrant.isPending || accountSplit !== null}
                onChange={(event) => {
                  if (event.target.checked) {
                    setSetupStopOverride(null);
                    setAccountOverride({ key: poolKey, values: null });
                  }
                  setPoolDraft(event.target.checked ? { key: poolKey, values: EMPTY_POOL } : null);
                }} />
              Use shared options funds
            </label>
          ) : null}
          {currentPool ? (
            <fieldset disabled={issueGrant.isPending} className="grid gap-4 md:grid-cols-3">
              {POOL_FIELDS.map(([key, label]) => (
                <div key={key} className="grid gap-1.5">
                  <Label htmlFor={key}>{label}</Label>
                  <Input id={key} inputMode="decimal" value={currentPool[key]}
                    onChange={(event) => setPoolDraft({ key: poolKey, values: { ...currentPool, [key]: event.target.value } })} />
                </div>
              ))}
              <p className="text-sm text-muted-foreground md:col-span-3">
                Eligible options setups share available trading funds. Investing reserve and cash buffer stay reserved.
              </p>
            </fieldset>
          ) : <LimitsFields limits={limits} onChange={setLimitsDraft} idPrefix="auth-limit" />}
          {dailyBlocked ? (
            <div className="grid justify-items-start gap-2" data-testid="daily-limit-blocked">
              <p className="text-sm text-muted-foreground">
                A bounded options permission does not use a daily loss limit; its own option loss limits still apply.
                Clear the daily loss limit to continue.
              </p>
              {savedDailySet ? (
                reviewedDaily === dailyKey ? (
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm">This changes the saved limits and invalidates any permission based on them.</span>
                    <Button variant="destructive" size="sm" disabled={savePolicy.isPending} onClick={clearSavedDailyLimit}>
                      Confirm clear daily loss limit
                    </Button>
                    <Button variant="ghost" size="sm" onClick={() => setReviewedDaily(null)}>Cancel</Button>
                  </div>
                ) : (
                  <Button variant="outline" size="sm" onClick={() => setReviewedDaily(dailyKey)}>
                    Clear saved daily loss limit
                  </Button>
                )
              ) : null}
            </div>
          ) : null}
          {!currentPool && hasTradeCapability ? (
            <div className="grid gap-2">
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={accountSplit !== null} disabled={issueGrant.isPending}
                  onChange={(event) => setAccountOverride({
                    key: poolKey, values: event.target.checked ? (pinnedAccountDraft ?? EMPTY_POOL) : null,
                  })} />
                Add an account funding split
              </label>
              {accountSplit ? (
                <fieldset disabled={issueGrant.isPending} className="grid gap-4 md:grid-cols-3">
                  {ACCOUNT_FIELDS.map(([key, label]) => (
                    <div key={key} className="grid gap-1.5">
                      <Label htmlFor={`account-${key}`}>{label}</Label>
                      <Input id={`account-${key}`} inputMode="decimal" value={accountSplit[key]}
                        onChange={(event) => setAccountOverride({ key: poolKey, values: { ...accountSplit, [key]: event.target.value } })} />
                    </div>
                  ))}
                  <p className="text-sm text-muted-foreground md:col-span-3">
                    Used together with the money above. Every strategy using an account split on this account must have the same amounts.
                  </p>
                </fieldset>
              ) : null}
              {dropsPinnedSplit && pinnedAccount ? (
                <label className="flex items-center gap-2 text-sm" data-testid="drop-account-split">
                  <input type="checkbox" checked={droppedSplitAck === dropKey}
                    onChange={(event) => setDroppedSplitAck(event.target.checked ? dropKey : null)} />
                  Remove its current account funding split ({rupees(pinnedAccount.trading_budget_inr)} trading budget)
                </label>
              ) : null}
            </div>
          ) : null}
          {!currentPool && (canChooseSetupStop || setupStop) ? (
            <div className="grid gap-1">
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={setupStop} disabled={issueGrant.isPending}
                  onChange={(event) => setSetupStopOverride({ key: poolKey, enabled: event.target.checked })} />
                Enable automatic setup loss stop
              </label>
              <p className="text-sm text-muted-foreground">
                At the verified threshold, the app blocks new exposure and attempts to reduce reconciled intraday share
                positions. Delivery and derivatives keep their separate exit protection.
              </p>
              {!setupStopReady ? <p className="text-xs text-muted-foreground">Requires an individual allocation and a daily loss threshold.</p> : null}
            </div>
          ) : null}
          <p className="text-sm" data-testid="grant-summary">
            {summary}
          </p>
          <div className="flex items-center gap-3">
            <Button
              onClick={authorize}
              className={environment === "live" ? "bg-live text-primary-foreground hover:bg-live/90" : undefined}
              disabled={issueGrant.isPending || savePolicy.isPending || setMode.isPending || confirmingClear || clearingLimits ||
                (currentPool !== null && (!canShareFunds || sharedFunding === null)) || (setupStop && !setupStopReady) ||
                splitBlocked || dropBlocked || dailyBlocked}
            >
              {issueGrant.isPending || savePolicy.isPending || setMode.isPending ? (
                <Loader2Icon className="size-4 animate-spin" aria-hidden />
              ) : (
                <ShieldCheckIcon className="size-4" aria-hidden />
              )}
              {environment === "live" ? "Allow with real money" : "Allow"}
            </Button>
            {!currentPool && !limitsEntered ? (
              <span className="text-xs text-muted-foreground">
                Set the money for this strategy. Nothing is assumed for you.
              </span>
            ) : null}
          </div>
        </div>
      ) : null}

      {(grantsQuery.data?.length ?? 0) > 0 ? (
        <div className="flex flex-col gap-2">
          <p className="text-sm font-medium">Earlier permissions</p>
          <ul className="flex flex-col gap-2" data-testid="grant-history">
            {grantsQuery.data?.slice(0, 5).map((row) => (
              <li
                key={row.grant_id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 px-3 py-2 text-xs text-muted-foreground"
              >
                <span>
                  Version {row.version_number}, {environmentLabel(row.execution_environment)}: {GRANT_STATUS[row.status] ?? row.status}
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

import { apiFetch } from "@/lib/api/client";
import { OPTIONS_READY_MADE } from "@/features/strategies/lib/examples";
import { APPROVAL_BASED, AUTONOMOUS, LIVE_MODE } from "@/features/strategies/lib/modes";
import { newIdempotencyKey } from "@/features/strategies/lib/format";
import {
  createHostedStrategy,
  createHostedVersion,
  issueExecutionGrant,
  runHostedStrategy,
  saveAdmissionPolicy,
  saveHostedSchedule,
  setAuthorizationMode,
} from "@/lib/hosted-strategies/api";
import type { ReadyMadeParams, ReadyMadePreview } from "@/lib/options/types";

export const STRUCTURES = [
  { id: "iron_condor", name: "Iron condor", view: "Price stays in a range. Loss is limited." },
  { id: "bull_call_spread", name: "Bull call spread", view: "Price rises. Loss is limited." },
  { id: "bear_put_spread", name: "Bear put spread", view: "Price falls. Loss is limited." },
  { id: "buy_call", name: "Buy a call", view: "Price rises a lot. You can lose what you pay." },
  { id: "buy_put", name: "Buy a put", view: "Price falls a lot. You can lose what you pay." },
  { id: "long_straddle", name: "Long straddle", view: "A big move either way. You can lose what you pay." },
  { id: "long_strangle", name: "Long strangle", view: "A very big move either way. You can lose what you pay." },
  { id: "short_straddle", name: "Short straddle", view: "Price hardly moves. Loss is not limited." },
  { id: "short_strangle", name: "Short strangle", view: "Price stays in a wide range. Loss is not limited." },
] as const;

/** The hedged starting choice; the unhedged shorts below it are never the default. */
export const DEFAULT_STRUCTURE = "iron_condor";
export const isNakedShort = (structure: string) => structure.startsWith("short_");

export const usesDistance = (structure: string) => !structure.endsWith("straddle");
export const usesWings = (structure: string) => structure === "iron_condor" || structure.endsWith("_spread");

export const PRACTICE = "paper";
export const REAL_MONEY = LIVE_MODE;
export type Money = typeof PRACTICE | typeof REAL_MONEY;

/** The one account real-money options may use. The server must also allow it. */
export const LIVE_SCOPE = "kite:XJJ446";
/** Real money takes hedged trades only: the most you can lose is known before you start. */
export const LIVE_STRUCTURES = ["iron_condor", "bull_call_spread", "bear_put_spread"] as const;
/** Real money waits for the owner's approval and for fills, so a run needs longer than a practice one. */
const LIVE_MAX_DURATION_S = 900;
const LIVE_PROGRESS_DEADLINE_S = 300;
export const isLiveStructure = (structure: string) => (LIVE_STRUCTURES as readonly string[]).includes(structure);

type Offer = { execution_modes?: string[]; live_lanes?: string[]; account_scopes?: string[] } | undefined;

/** Why real money cannot be used here, or null when the server offers it. */
export function realMoneyUnavailable(options: Offer): string | null {
  if (!options) return "Checking whether real money is available.";
  if (!options.execution_modes?.includes(REAL_MONEY)) return "Real money is switched off on this server.";
  if (!options.live_lanes?.includes("options")) return "Real-money options are not open yet.";
  if (!options.account_scopes?.includes(LIVE_SCOPE)) return "The real-money account is not allowed for strategies yet.";
  return null;
}

export type PracticeFunds = { available_funds: number; blocked_funds: number };

/** What the practice account holds right now. */
export function fetchPracticeFunds(scope: string, signal?: AbortSignal): Promise<PracticeFunds> {
  return apiFetch<PracticeFunds>(`/api/system/paper/accounts/${encodeURIComponent(scope)}`, { signal });
}

/** Sets the practice cash. The server leaves it alone when the account has open positions or orders. */
export function setPracticeMoney(scope: string, amount: number): Promise<{ changed: boolean } & PracticeFunds> {
  return apiFetch(`/api/system/paper/accounts/${encodeURIComponent(scope)}/practice-money`, {
    method: "POST",
    json: { amount },
  });
}

/** Steps already saved, so pressing Start again after a failure continues instead of creating a second one. */
export type Started = { key: string; /** The name the strategy was created with, kept so a retry reuses it. */ name: string; strategyId: string; versionId?: string; grantKey: string; runKey: string };

type StartInput = {
  name: string;
  params: ReadyMadeParams;
  preview: ReadyMadePreview;
  moneyInr: number;
  accountScope: string;
  marketOpen: boolean;
  started: Started | null;
  onStep: (started: Started) => void;
};

export function startOnPractice(input: StartInput): Promise<string> {
  return startReadyMade(input, PRACTICE);
}

/** Real money: a new approval-based live strategy on the live account. It never trades by itself: each entry waits for the owner. */
export function startOnRealMoney(input: StartInput): Promise<string> {
  return startReadyMade({ ...input, accountScope: LIVE_SCOPE }, REAL_MONEY);
}

async function startReadyMade(input: StartInput, money: Money): Promise<string> {
  const { params, accountScope } = input;
  const live = money === REAL_MONEY;
  if (live && (params.lots !== 1 || !isLiveStructure(params.structure))) {
    throw new Error("Real money takes one lot of a hedged trade.");
  }
  // The name (which carries the launch time) is chosen once per press; a retry of the same trade keeps the first one.
  const key = JSON.stringify(live ? [money, params, input.moneyInr] : [params, input.moneyInr]);
  let started = input.started?.key === key ? input.started : null;
  if (!started) {
    // The paper engine checks the paper account's own cash, so the number the user typed has to land there.
    if (!live) await setPracticeMoney(accountScope, input.moneyInr);
    const strategy = await createHostedStrategy({
      name: input.name,
      description: null,
      execution_mode: money,
      job_kind: OPTIONS_READY_MADE.jobKind,
      account_scope: accountScope,
      max_duration_s: live ? LIVE_MAX_DURATION_S : Number(OPTIONS_READY_MADE.maxDuration),
      progress_deadline_s: live ? LIVE_PROGRESS_DEADLINE_S : Number(OPTIONS_READY_MADE.progressDeadline),
      stale_exit_policy: "none",
    });
    started = {
      key,
      name: input.name,
      strategyId: strategy.strategy_id,
      grantKey: newIdempotencyKey("grant"),
      runKey: newIdempotencyKey("launch"),
    };
    input.onStep(started);
  }
  const { strategyId } = started;
  if (!started.versionId) {
    const version = await createHostedVersion(strategyId, {
      source: OPTIONS_READY_MADE.source,
      parameters_schema: OPTIONS_READY_MADE.schema,
      capabilities: { data: true, trade: true, notify: false },
      risk_policy: input.preview.risk_policy,
    });
    started = { ...started, versionId: version.version_id };
    input.onStep(started);
  }
  const version_id = started.versionId as string;
  await saveAdmissionPolicy(strategyId, { allocation_inr: input.moneyInr });
  if (live) {
    // The owner approves each entry. No standing grant is issued, so nothing here can trade by itself.
    await setAuthorizationMode(strategyId, { mode: APPROVAL_BASED, reason: "ready-made options on real money" });
  } else {
    await setAuthorizationMode(strategyId, { mode: AUTONOMOUS, reason: "ready-made options on practice" });
    await issueExecutionGrant(strategyId, {
      idempotency_key: started.grantKey,
      version_id,
      execution_environment: PRACTICE,
    });
  }
  // Keep daily expiry management. The hosted example stops entering once an explicit basket has a run.
  await saveHostedSchedule(strategyId, {
    version_id,
    execution_mode: money,
    job_kind: OPTIONS_READY_MADE.jobKind,
    params,
    schedule_kind: "daily",
    at_time: OPTIONS_READY_MADE.atTime,
    weekday: null,
    day_of_month: null,
    calendar_dates: null,
    timezone: "Asia/Kolkata",
    start_offset_min: null,
    stop_offset_min: null,
    enabled: true,
  });
  if (input.marketOpen) {
    await runHostedStrategy(strategyId, {
      version_id,
      params,
      execution_mode: money,
      job_kind: OPTIONS_READY_MADE.jobKind,
      idempotency_key: started.runKey,
    });
    // The schedule stays on: its daily run is what closes the trade near expiry, and the hosted example refuses a second
    // entry for an explicit basket. For real money the server still asks the owner to approve this entry.
  }
  return strategyId;
}

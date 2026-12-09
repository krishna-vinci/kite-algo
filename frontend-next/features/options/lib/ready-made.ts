import { OPTIONS_READY_MADE } from "@/features/strategies/lib/examples";
import { AUTONOMOUS } from "@/features/strategies/lib/modes";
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

/** Steps already saved, so pressing Start again after a failure continues instead of creating a second one. */
export type Started = { key: string; strategyId: string; versionId?: string; grantKey: string; runKey: string };

export async function startOnPractice(input: {
  name: string;
  params: ReadyMadeParams;
  preview: ReadyMadePreview;
  moneyInr: number;
  accountScope: string;
  marketOpen: boolean;
  started: Started | null;
  onStep: (started: Started) => void;
}): Promise<string> {
  const { params, accountScope } = input;
  const key = JSON.stringify([input.name, params, input.moneyInr]);
  let started = input.started?.key === key ? input.started : null;
  if (!started) {
    const strategy = await createHostedStrategy({
      name: input.name,
      description: null,
      execution_mode: PRACTICE,
      job_kind: OPTIONS_READY_MADE.jobKind,
      account_scope: accountScope,
      max_duration_s: Number(OPTIONS_READY_MADE.maxDuration),
      progress_deadline_s: Number(OPTIONS_READY_MADE.progressDeadline),
      stale_exit_policy: "none",
    });
    started = {
      key,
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
  await setAuthorizationMode(strategyId, { mode: AUTONOMOUS, reason: "ready-made options on practice" });
  await issueExecutionGrant(strategyId, {
    idempotency_key: started.grantKey,
    version_id,
    execution_environment: PRACTICE,
  });
  // The daily run is what enters the next expiry and closes the trade before its own.
  await saveHostedSchedule(strategyId, {
    version_id,
    execution_mode: PRACTICE,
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
      execution_mode: PRACTICE,
      job_kind: OPTIONS_READY_MADE.jobKind,
      idempotency_key: started.runKey,
    });
  }
  return strategyId;
}

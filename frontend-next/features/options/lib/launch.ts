/** The bodies for the builder's Strategy → Setup → Run flow: setup-match and launch (documents/plans/api/strategy-ideas.md). */

import { ENTRY_ONE_OFF, entryDescription, exitsDescription } from "@/features/options/lib/launch-text";
import { PRACTICE, REAL_MONEY, type Money } from "@/features/options/lib/ready-made";
import type { ReadyMadeParams } from "@/lib/options/types";
import type { LaunchBody, SetupMatchBody } from "@/lib/strategy-ideas/types";

export type LaunchChoice = {
  /** An existing strategy, or null to make a new one named `newName`. */
  ideaId: string | null;
  newName: string;
  /** An existing setup to reuse, or null to make a new one named `setupLabel`. */
  setupId: string | null;
  setupLabel: string;
};

export type LaunchContext = { money: Money; accountScope: string; params: ReadyMadeParams };

export const executionMode = (money: Money) => (money === REAL_MONEY ? "live" : PRACTICE);

/** What the setup is matched on: the account and mode, the entry and the trade as it will run. */
export function matchBody(context: LaunchContext): SetupMatchBody {
  return {
    execution_mode: executionMode(context.money),
    account_scope: context.accountScope,
    entry: ENTRY_ONE_OFF,
    params: context.params as unknown as Record<string, unknown>,
  };
}

/** The launch body for the current choice. A blank label is left out so the server writes one from the differences. */
export function launchBody(context: LaunchContext, choice: LaunchChoice, allocationInr: number, idempotencyKey: string): LaunchBody {
  const label = choice.setupLabel.trim();
  return {
    ...matchBody(context),
    ...(choice.ideaId ? { idea_id: choice.ideaId } : { new_idea_name: choice.newName.trim() }),
    ...(choice.setupId ? { setup_id: choice.setupId } : label ? { setup_label: label } : {}),
    allocation_inr: allocationInr,
    idempotency_key: idempotencyKey,
  };
}

/** Why Start run cannot be pressed, or null. */
export function launchProblem(choice: LaunchChoice): string | null {
  if (!choice.ideaId && !choice.newName.trim()) return "Name the strategy.";
  return null;
}

export { entryDescription, exitsDescription };

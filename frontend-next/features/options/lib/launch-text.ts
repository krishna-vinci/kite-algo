import { exitsText } from "@/features/ideas/lib/model";
import type { ReadyMadeParams } from "@/lib/options/types";
import type { SetupEntry } from "@/lib/strategy-ideas/types";

/** The builder starts one run now. A scheduled builder setup is not offered here yet. */
export const ENTRY_ONE_OFF: SetupEntry = { kind: "one_off" };

export const entryDescription = () => "One-off";

/** "Time 15:10 · Stop 100%" from the exits on the trade, or the server's defaults when none were edited. */
export function exitsDescription(params: ReadyMadeParams): string {
  const exits = (params as { exits?: Record<string, unknown> }).exits;
  return exits ? exitsText(exits) : "Ready-made defaults";
}

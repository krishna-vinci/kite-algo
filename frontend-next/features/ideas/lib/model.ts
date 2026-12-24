/** Few words for the Strategy → Setup → Run pages. The API sends facts; these turn them into the short labels on screen. */

import type { EquityPoint } from "@/lib/journal/v3";
import { rupees } from "@/lib/format";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";
import type { IdeaState, SetupEntry, SetupRow } from "@/lib/strategy-ideas/types";
import { needsYou, type Tone } from "@/features/strategies/lib/v2-model";

export const STATE_WORD: Record<string, string> = {
  open: "Open",
  waiting: "Needs approval",
  running: "Running",
  paused: "Paused",
  idle: "Idle",
  archived: "Archived",
};

export function stateWord(state: IdeaState | string | null | undefined): string {
  return STATE_WORD[String(state)] ?? "Idle";
}

export function stateTone(state: IdeaState | string | null | undefined): Tone {
  return state === "open" || state === "running" ? "ok" : state === "waiting" ? "wait" : "off";
}

const ATTENTION_WORD: Record<string, string> = {
  ORDER_OUTCOME_UNKNOWN: "Order unknown",
  EXIT_STUCK: "Exit stuck",
  POSITION_UNACCOUNTED: "Position unclear",
  FAILED_WITH_OPEN_POSITION: "Run failed",
  RUN_FAILED: "Run failed",
  RUN_MISSED: "Missed run",
  APPROVAL_STALE: "Approval stale",
};

export const attentionWord = (code: string) => ATTENTION_WORD[code] ?? "Needs you";

/** The live row also sees stuck exits and unclear positions. It counts only for the same setup in the same book. */
export function withLiveAttention(setup: SetupRow, rows: StrategyRowV2[]): SetupRow {
  const row = rows.find((item) => item.strategy_id === setup.id && item.mode === setup.mode);
  return row && needsYou(row) ? { ...setup, attention: row.needs_action } : setup;
}

export const modeWord = (mode: string | null | undefined) => (mode === "live" ? "Real" : "Practice");

/** "One-off", "09:20" or the schedule description of a code setup. */
export function entryText(entry: SetupEntry | null | undefined): string {
  if (!entry) return "–";
  if (entry.kind === "one_off") return "One-off";
  if (entry.kind === "time" && "at" in entry && entry.at) return entry.at;
  const description = "description" in entry ? entry.description : null;
  return description ?? ("at" in entry && entry.at ? entry.at : "Scheduled");
}

const num = (value: unknown): number | null => (typeof value === "number" && Number.isFinite(value) ? value : null);

/** "Time 15:10 · Stop 100% · Target 80%" from the builder's exit fields. */
export function exitsText(exits: Record<string, unknown> | null | undefined): string {
  if (!exits) return "–";
  const parts: string[] = [];
  const lower = num(exits.index_lower);
  const upper = num(exits.index_upper);
  if (lower != null && upper != null) parts.push(`Range ${lower.toLocaleString("en-IN")}–${upper.toLocaleString("en-IN")}`);
  else if (lower != null) parts.push(`Below ${lower.toLocaleString("en-IN")}`);
  else if (upper != null) parts.push(`Above ${upper.toLocaleString("en-IN")}`);
  const stop = num(exits.premium_stop_pct);
  if (stop != null) parts.push(`Stop ${stop}%`);
  const target = num(exits.premium_target_pct);
  if (target != null) parts.push(`Target ${target}%`);
  const trailing = exits.trailing_pct;
  if (trailing && typeof trailing === "object") {
    const give = num((trailing as Record<string, unknown>).giveback_pct);
    parts.push(give != null ? `Trail ${give}%` : "Trail");
  }
  if (typeof exits.time_exit === "string" && exits.time_exit) parts.push(`Time ${exits.time_exit}`);
  const cap = num(exits.max_loss_inr);
  if (cap != null) parts.push(`Cap ${rupees(cap, 0)}`);
  return parts.length ? parts.join(" · ") : "–";
}

/** What sits in the last column of a setup row: the open run, or when it runs next. */
export function nextText(setup: SetupRow): { kind: "open" | "text"; text: string } {
  if (setup.open_run) return { kind: "open", text: "Open" };
  if (setup.entry?.kind === "one_off") return { kind: "text", text: "One-off" };
  if (setup.state === "archived") return { kind: "text", text: "Archived" };
  if (setup.state === "waiting") return { kind: "text", text: "Approval" };
  if (setup.state === "running") return { kind: "text", text: "Running" };
  if (setup.state === "paused") return { kind: "text", text: "Paused" };
  if (setup.next_run_at) return { kind: "text", text: `Next ${nextWhen(setup.next_run_at)}` };
  return { kind: "text", text: "–" };
}

/** "Tmrw 09:20", "Thu 09:20" or "09:20" for today, in IST. */
export function nextWhen(iso: string, now: Date = new Date()): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  const fmt = (options: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", ...options });
  const clock = fmt({ hour: "2-digit", minute: "2-digit", hour12: false }).format(at);
  const day = (date: Date) => fmt({ year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
  if (day(at) === day(now)) return clock;
  if (day(at) === day(new Date(now.getTime() + 86_400_000))) return `Tmrw ${clock}`;
  return `${fmt({ weekday: "short" }).format(at)} ${clock}`;
}

/** Cumulative equity values for a sparkline, from the per-trade curve (or per-day when there are no trades). */
export function curveValues(curve: { per_trade: EquityPoint[]; per_day: EquityPoint[] } | null | undefined): number[] {
  const points = curve && curve.per_trade.length > 0 ? curve.per_trade : (curve?.per_day ?? []);
  return points.length > 0 ? [0, ...points.map((point) => point.equity)] : [];
}

/** The index of the best value in a comparison row, or null when nothing can be ranked. */
export function bestIndex(values: (number | null)[], higher = true): number | null {
  let best: number | null = null;
  values.forEach((value, index) => {
    if (value == null) return;
    if (best == null || (higher ? value > (values[best] as number) : value < (values[best] as number))) best = index;
  });
  return best;
}

/** "1 lot" or "3 lots". */
export const lotsText = (lots: number | null | undefined) => (lots ? `${lots} ${lots === 1 ? "lot" : "lots"}` : "");

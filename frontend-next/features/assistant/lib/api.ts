import type { AlertSeed } from "@/features/alerts/lib/authoring";
import type { Analysis } from "@/features/assistant/components/analysis-fields";

export type Skill = "breadth" | "events" | "news" | "nifty";

export type Card = {
  table?: { columns: string[]; rows: (string | number | null)[][] };
  title: string;
  as_of: string;
  source: string;
  warnings: string[];
  rows: { label: string; value: string; url?: string | null }[];
};

export type Watch = { skill: Skill; scope: string; below?: number | null; results_only: boolean };
export type WatchRow = Omit<Watch, "skill"> & { skill: Skill | "strategy"; label?: string; id: string; paused: boolean; last_check: string | null; next_check: string; status: string };
export type WatchNotice = { id: string; summary: string; created_at: string; card: Card };

/** Every field may be null: the UI says "Unknown" rather than guessing. */
export type Member = {
  symbol: string; sector: string | null; weight_pct: number | null; close: number | null; net_profit: number | null;
  profit_yoy_pct: number | null; profitable: boolean | null; ema20: number | null; ema50: number | null;
  ema20_rising: boolean | null; rsi14: number | null; relative_20d_pct: number | null;
  above_low_40d_pct: number | null; above_low_60d_pct: number | null; strong: boolean | null; qualified: boolean | null;
  near_miss: boolean | null;
  /** Weights are estimates. Net profit preserves source units. Dates are ISO days, the observation an ISO datetime. */
  earnings_source?: string | null; weight_as_of?: string | null; earnings_as_of?: string | null; earnings_observed_at?: string | null;
  ema20_5d_ago?: number | null; change_pct?: number | null;
  checks?: Record<string, boolean | null> | null;
  points?: Record<string, number | null> | null;
};
type Coverage = { count: number | null; known: number | null; weight_pct: number | null; covered_weight_pct: number | null };
type Mover = { symbol: string; points: number | null };
export type Report = {
  /** The session the prices closed on. Earnings are as recorded by `observed_at`, when the report was calculated. */
  as_of: string; observed_at?: string | null; pending_close?: boolean | null;
  members?: Member[] | null;
  breadth?: Partial<Record<"advancing" | "profitable" | "strong" | "qualified", Coverage | null>> | null;
  /** `status` is complete, partial or unavailable. `points` covers every stock that was a member in the window. Older reports may lack it. */
  attribution?: Record<string, { status: string | null; covered_sessions: number | null; index_move: number | null; residual: number | null; leaders: Mover[] | null; laggards: Mover[] | null; points?: Record<string, number | null> | null } | null> | null;
  /** `compared` counts the stocks whose checklist was known on both days. */
  changes?: Record<string, { added: string[] | null; removed: string[] | null; compared?: number | null; newly_qualified: string[] | null; dropped: string[] | null } | null> | null;
  sectors?: { sector: string; count: number | null; weight_pct: number | null; qualified: number | null; known?: number | null }[] | null;
};

/** `request` is the user's canonical wording including the schedule; prefer it over `title` when editing or cloning. */
export type Recipe = { kind?: string; placement?: "mine" | "draft"; title: string; request?: string; schedule: "morning" | "close" | "interval" | "weekly" | "manual"; minutes?: number | null; consecutive?: number | null };
export type WorkflowResult = { summary: string; report?: Report | null; card?: Card | null; matched?: unknown };
export type Workflow = { history?: WorkflowNotice[]; id: string; version: number; recipe: Recipe; paused: boolean; next_run: string | null; last_run: string | null; last_status: string | null };
export type WorkflowNotice = { id: string; workflow_id: string; version: number; logical_at: string; summary: string };
export type WorkflowRun = { id: string; workflow_id: string; version: number; logical_at: string; summary: string; result: WorkflowResult; recipe: Recipe };
export type WorkflowPreview = {
  recipe: Recipe; sample: WorkflowResult; description: string; historical_matches: number | null;
  /** Complete sessions among the saved closes that were checked: the denominator for historical_matches. */
  historical_sessions?: number | null;
  preview_id: string; next_run: string | null; expires_at: string;
};

/** A page the server may point an answer to. The page maps each name to its own fixed link. */
export type Place = "alerts" | "screeners" | "updates" | "rankings" | "tools" | "strategies";

/** A private question the browser answers from existing private endpoints. The result never joins the turn or the general chat. */
export type LocalTool = {
  agent: "strategy" | "journal" | "portfolio" | "automation" | "alert";
  /** Absent when unclear: the user picks. */
  mode?: "paper" | "live" | "dry_run" | null;
  strategy_id?: string | null;
  journal?: { date?: string | null; period?: "day" | "week" | "range" | null; from_date?: string | null; as_of?: string | null } | null;
  action?: "list" | "draft" | "find" | null;
  /** Fields for the alert editor. Without `op` the user picks the direction. Checked by `parseAlertSeed` before use. */
  alert?: AlertSeed | null;
  /** What to search for in Alerts, with action "find". */
  query?: string | null;
  /** The question asks for something no tool covers, so nothing is read until it is refined. */
  clarify?: boolean | null;
};

export type Turn = {
  local_tool?: LocalTool | null;
  local_origin?: string | null;
  /** The chat model that wrote or routed this answer, and the specialists that helped. */
  model?: string | null;
  agents?: string[] | null;
  open?: Place | null;
  /** How the displayed facts were selected. Absent when nothing was summarised. */
  explained_by?: "deepseek" | "model" | "local" | null;
  analysis_gap?: boolean;
  recipe?: Analysis;
  strategy_id?: string;
  message_id: string;
  thread_id: string;
  text: string;
  scope: string;
  answer: string;
  created_at: string;
  skill: string;
  card?: Card | null;
  watch?: Watch | null;
  report?: Report | null;
  /** A workflow the answer suggests; shown as a prefill, previewed only on request. */
  workflow_request?: string | null;
};

export type Status = {
  delivery?: boolean; enabled: boolean; chat: boolean; jev: boolean; watches: boolean; memory?: boolean;
  /** Chat models the user may choose. Absent on older servers, which take no model. */
  models?: string[]; default_model?: string | null; unavailable_models?: string[];
};

const WRITE = { "Content-Type": "application/json", "X-Kite-Assistant": "1" };

export async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api/assistant/${path}`, { credentials: "same-origin", ...init });
  if (!response.ok) {
    const detail = await response.json().then((b: { detail?: unknown }) => b?.detail, () => undefined);
    throw new Error(typeof detail === "string" ? detail : `Assistant request failed (${response.status})`);
  }
  const text = await response.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

export const getStatus = () => call<Status>("status");
export const getHistory = () => call<{ turns: Turn[] }>("history").then((r) => r.turns);
export const clearHistory = () => call<void>("history", { method: "DELETE", headers: WRITE });

export const sendTurn = (
  body: { message_id: string; thread_id: string; text: string; scope: string; skill?: Skill; model?: string },
  signal?: AbortSignal,
) => call<Turn>("turn", { method: "POST", headers: WRITE, body: JSON.stringify(body), signal });

export const getPreferences = () => call<{ scopes: string[] }>("preferences");
export const savePreference = (scope: string) =>
  call<{ scopes: string[] }>("preferences", { method: "POST", headers: WRITE, body: JSON.stringify({ scope }) });
export const forgetPreference = (scope: string) =>
  call<{ scopes: string[] }>(`preferences/${encodeURIComponent(scope)}`, { method: "DELETE", headers: WRITE });

const enc = encodeURIComponent;
export const post = (body: unknown) => ({ method: "POST", headers: WRITE, body: JSON.stringify(body) });

export const getWorkflows = () => call<{ workflows: Workflow[]; notices: WorkflowNotice[] }>("workflows");
export const getWorkflowRun = (id: string) => call<WorkflowRun>(`workflows/runs/${enc(id)}`);
export const previewWorkflow = (text: string, edit?: { workflow_id: string; version: number }) =>
  call<WorkflowPreview>("workflows/preview", post({ text, ...edit }));
export const previewAnalysis = (recipe: Analysis & { title?: string; consecutive?: number }, edit?: { workflow_id: string; version: number }) =>
  call<WorkflowPreview>("workflows/preview", post({ recipe, ...edit }));
export const confirmWorkflow = (preview_id: string) => call<Workflow>("workflows/confirm", post({ preview_id }));
export const workflowAction = <T = unknown>(id: string, action: "pause" | "resume" | "archive" | "clone" | "run" | "promote", version: number) =>
  call<T>(`workflows/${enc(id)}/${action}`, post({ version }));

export const getWatches = () => call<{ watches: WatchRow[]; notifications: WatchNotice[] }>("watches");
export const saveWatch = (watch: Watch) => call<unknown>("watches", { method: "POST", headers: WRITE, body: JSON.stringify(watch) });
export const pauseWatch = (id: string, paused: boolean) =>
  call<unknown>(`watches/${encodeURIComponent(id)}`, { method: "PATCH", headers: WRITE, body: JSON.stringify({ paused }) });
export const removeWatch = (id: string) => call<unknown>(`watches/${encodeURIComponent(id)}`, { method: "DELETE", headers: WRITE });

// Threads, today, research, journal and memory. The journal and research tools never reach /turn or a model.
export type Thread = { id: string; title: string; scope: string; updated_at: string };
export const getThreads = () => call<{ threads: Thread[] }>("threads").then((r) => r?.threads ?? []);
export const getThread = (id: string) => call<{ turns: Turn[] }>(`threads/${enc(id)}`).then((r) => r?.turns ?? []);
export const renameThread = (id: string, title: string) => call<unknown>(`threads/${enc(id)}`, { method: "PATCH", headers: WRITE, body: JSON.stringify({ title }) });
export const deleteThread = (id: string) => call<unknown>(`threads/${enc(id)}`, { method: "DELETE", headers: WRITE });

export type TodayNotice = { id: string; kind: "watch" | "workflow"; card?: Card | null; summary: string; logical_at: string };
export type Today = {
  summary: string; report?: Report | null; card?: Card | null; as_of: string; previous_visit: string | null;
  changes: string[]; warnings: string[]; notices: TodayNotice[]; next_runs: { id: string; title: string; next_run: string | null }[];
};
export const getToday = () => call<Today>("today");
/** India events for today and tomorrow, plus recent broker notices (IST). Takes no parameters, so nothing private is ever sent. */
export type MarketContextRow = Card["rows"][number] & { kind: "event" | "bulletin"; day: string };
export type MarketContextCard = Omit<Card, "rows" | "as_of"> & { as_of: string | null; rows: MarketContextRow[] };
export const getMarketContext = () => call<MarketContextCard>("market-context");
export const markSeen = (as_of: string) => call<unknown>("today/seen", post({ as_of }));

export type ResearchRequest =
  | { kind: "company"; symbol: string }
  | { kind: "exposure" }
  | { kind: "derivatives"; expiry?: string; strike?: number; stop?: number; invalidation?: number };
export type ResearchResult = WorkflowResult & { warnings?: string[]; expiry?: string | null; strike?: number | null };
export const research = (req: ResearchRequest, signal?: AbortSignal) => call<ResearchResult>("research", { ...post(req), signal });

export type JournalAsk = {
  mode: "live" | "paper"; date?: string; period?: "day" | "week" | "range"; from_date?: string;
  strategy?: string; trade_id?: string; as_of?: string; question?: string;
};
export type JournalEvidence = {
  settled: number; wins: number; losses: number; flat: number;
  excluded: Record<string, number>; // open | unreconciled | cancelled | unpriced
  small_sample: boolean;
  counter_basis: string;
  counterexamples: { id: string; label: string; date: string; url: string; net: number }[] | null; // null = nothing to test against
  comparison: { label: string; settled: number; wins: number; net: number | null; excluded: number } | null;
};

/** One analysed setup or option shape. Null means unknown, never zero. */
export type StrategyResult = {
  label: string; settled: number; wins: number; losses: number; flat: number; win_rate: number | null;
  net: number | null; gross: number | null; charges: number | null; average: number | null;
  avg_win: number | null; avg_loss: number | null; max_drawdown: number | null; worst: number | null;
  excluded: Record<string, number>; uncosted: number;
};

export type JournalAnswer = {
  /** The window the answer really used: IST days, and the instant it stops. Absent for one trade and on older servers. */
  period_scope?: { mode: "paper" | "live"; from_date: string; to_date: string; through: string; partial: boolean } | null;
  analysis?: StrategyResult[] | null;
  evidence?: JournalEvidence | null;
  summary: string; card: Card; trades: { id: string; label: string; date: string; url: string; chart_url?: string | null }[];
  metrics?: Record<string, unknown> | null; previous?: Record<string, unknown> | null; watch_request?: string | null;
};
export const askJournal = (req: JournalAsk, signal?: AbortSignal) => call<JournalAnswer>("journal", { ...post(req), signal });

export type StrategyChoice = { id: string; name: string };
export const getStrategyChoices = () => call<{ strategies: StrategyChoice[] }>("strategy-choices").then((r) => r?.strategies ?? []);

export type MemoryItem = {
  revoked?: boolean;
  id: string; kind: "lesson" | "principle"; text: string; scope: string; source_id: string; created_at: string;
  status: "saved" | "suggested"; citations: string[]; synced: boolean;
};
export type Memory = { items: MemoryItem[]; pending_cleanup: number; remote_enabled: boolean; warning: string | null };
export const getMemory = () => call<Memory>("memory");
export const saveMemory = (m: { kind: "lesson" | "principle"; text: string; scope?: string; source_id?: string }) =>
  call<Memory>("memory", post({ ...m, approved: true }));
export const memoryAction = (id: string, action: "edit" | "approve" | "reject" | "revoke" | "forget", text?: string) =>
  call<Memory>(`memory/${enc(id)}/${action}`, post(action === "edit" ? { text, approved: true } : {}));
export const reflectMemory = () => call<Memory>("memory/reflect", post({}));

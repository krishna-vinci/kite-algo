"use client";

/**
 * "Ask about this strategy": fixed questions answered from the strategy's own records
 * (backend/assistant/strategy-contract.md). No model is called and nothing here can trade.
 */

import Link from "next/link";
import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";

import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { Evidence, istTime } from "@/features/assistant/components/evidence";
import type { Card } from "@/features/assistant/lib/api";
import { jobStatusLabel } from "@/features/strategies/lib/format";
import { executionModeLabel, type HostedScope } from "@/features/strategies/lib/modes";
import { plainWord } from "@/lib/format";
import type { HostedJobSummary } from "@/lib/hosted-strategies/types";

type Mode = "paper" | "live" | "dry_run";
type Duty = "explain_decisions" | "missing_evidence" | "daily_exceptions" | "since_entry";

type Decision = {
  evaluation_id: string;
  outcome: "hold" | "proposed" | "refused" | "undecided";
  explanation: string;
  reason_code: string | null;
  decided_at: string | null;
  request: null | { status: string; refusal_code: string | null; decided_at: string | null };
};

type Duties = {
  available: boolean;
  version_id: string | null;
  selected: Duty[];
  saved_for_other_version: boolean;
  updated_at: string | null;
};

type Context = {
  as_of: string;
  scope: {
    strategy_name: string;
    mode: Mode;
    job_id: string | null;
    version_number: number | null;
    day: string;
  };
  job: null | { status: string; attempt: number; created_at: string };
  decision: Decision | null;
  decisions: Decision[];
  notes: { at: string; kind: string; text: string; linked: boolean }[];
  execution: {
    status: string;
    message: string;
    steps: {
      symbol: string | null;
      side: "BUY" | "SELL" | null;
      requested_quantity: number | null;
      filled_quantity: number | null;
      pending_quantity: number | null;
      status: string;
    }[];
    truncated: boolean;
  };
  missing: { code: string; message: string }[];
  daily: {
    day: string;
    status: "hold" | "acted" | "refused" | "undecided" | "missing" | "not_recorded";
    message: string;
    exceptions: { code: string; message: string; at: string | null; job_id: string | null; evaluation_id: string | null }[];
    truncated?: boolean;
  };
  /** Filled only when asked with include_entry=true: it reads the fill history. */
  since_entry: object | null;
  duties: Duties;
};

type Side = {
  strategy_name: string;
  version_number: number;
  first_decision_at: string | null;
  last_decision_at: string | null;
  sample: { decisions: number; hold: number; proposed: number; refused: number; undecided: number };
};

type Comparison = {
  as_of: string;
  comparable: boolean;
  message: string;
  mismatches: { kind: string; field: string; paper: string | number | boolean | null; live: string | number | boolean | null; message: string }[];
  mismatches_truncated: boolean;
  paper: Side | null;
  live: Side | null;
  pairs: { trigger_key: string; same_outcome: boolean; paper: Decision; live: Decision }[];
};

type DutiesPreview = { preview_id: string; expires_at: string; current: Duty[]; duties: Duty[]; message: string };

class RequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

async function call<T>(strategyId: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`/api/assistant/strategies/${encodeURIComponent(strategyId)}/${path}`, {
    credentials: "same-origin",
    signal,
    ...(body === undefined
      ? {}
      : { method: "POST", headers: { "Content-Type": "application/json", "X-Kite-Assistant": "1" }, body: JSON.stringify(body) }),
  });
  if (!response.ok) {
    const detail = await response.json().then((b: { detail?: unknown }) => b?.detail, () => undefined);
    throw new RequestError(typeof detail === "string" ? detail : `Request failed (${response.status})`, response.status);
  }
  return (await response.json()) as T;
}

const MODES: Mode[] = ["paper", "live", "dry_run"];
const DUTIES: Record<Duty, { name: string; question: string }> = {
  explain_decisions: { name: "Explain decisions", question: "Why did it decide this?" },
  missing_evidence: { name: "Missing records", question: "What is not recorded?" },
  daily_exceptions: { name: "Daily exceptions", question: "Anything unusual that day?" },
  since_entry: { name: "Since entry", question: "What changed since entry?" },
};
const ALL_DUTIES = Object.keys(DUTIES) as Duty[];
const OUTCOMES: Record<Decision["outcome"], string> = {
  hold: "No change",
  proposed: "Trade proposed",
  refused: "Refused",
  undecided: "Not finished",
};
/** Hold, missing and not recorded mean different things, so each looks different. */
const DAY_STATUS: Record<Context["daily"]["status"], { label: string; tone: string }> = {
  hold: { label: "No change", tone: "" },
  acted: { label: "Acted", tone: "bg-secondary" },
  refused: { label: "Refused", tone: "text-warn" },
  undecided: { label: "Not finished", tone: "text-warn" },
  missing: { label: "Decision missing", tone: "border-warn bg-warn/10 text-warn" },
  not_recorded: { label: "Nothing recorded", tone: "border-dashed text-muted-foreground" },
};

const btn = "inline-flex min-h-8 items-center justify-center gap-1.5 rounded-md border px-2.5 py-1 text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const field = "flex min-w-0 flex-col gap-1 text-xs text-muted-foreground";
const control = "h-8 w-full min-w-0 rounded-md border bg-background px-2 text-[13px] text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring";

const when = (value: string | null | undefined) => (value ? istTime(value) : "Time not recorded");
const known = (value: string | number | boolean | null) => (value === null ? "Not recorded" : String(value));
const names = (duties: Duty[]) => duties.map((d) => DUTIES[d].name).join(", ") || "No preference";

type EntryCard = Card & { summary?: string };

function asCard(value: object | null | undefined): EntryCard | null {
  const card = value as Partial<EntryCard> | null | undefined;
  return card && typeof card.title === "string" && typeof card.as_of === "string" && Array.isArray(card.rows) && Array.isArray(card.warnings)
    ? (card as EntryCard)
    : null;
}

function Notes({ notes, hasDecision }: Readonly<{ notes: Context["notes"]; hasDecision: boolean }>) {
  if (!notes.length) return null;
  return (
    <section aria-label="Strategy notes">
      <h4 className="text-xs font-medium text-dim">Written by the strategy itself</h4>
      <ul className="flex flex-col gap-1">
        {notes.map((note, i) => (
          <li key={i} className="wrap-anywhere">
            {note.text}
            <span className="block text-xs text-muted-foreground">
              {when(note.at)} · {note.linked ? "About this decision" : hasDecision ? "Not tied to this decision" : "Not tied to a decision"}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Explain({ data }: Readonly<{ data: Context }>) {
  const { decision, execution, notes } = data;
  if (!decision) {
    return (
      <>
        <p>{data.job ? "No decision is recorded for this run." : "No run is recorded for this choice."}</p>
        <Notes notes={notes} hasDecision={false} />
      </>
    );
  }
  return (
    <>
      <p className="wrap-anywhere">{decision.explanation}</p>
      <p className="text-xs text-muted-foreground">
        {OUTCOMES[decision.outcome]} · {when(decision.decided_at)}
        {decision.reason_code ? ` · ${plainWord(decision.reason_code)}` : ""}
      </p>
      {decision.request ? (
        <p>
          Trade request: {plainWord(decision.request.status)}
          {decision.request.refusal_code ? ` (${plainWord(decision.request.refusal_code)})` : ""} · {when(decision.request.decided_at)}
        </p>
      ) : null}
      <p>{execution.message}</p>
      {execution.steps.length ? (
        <ul aria-label="Orders" className="divide-y border-y">
          {execution.steps.map((step, i) => (
            <li key={i} className="py-1.5">
              <span className="font-medium">
                {step.side ?? "Side not recorded"} {step.symbol ?? "Symbol not recorded"}
              </span>
              <span className="block text-xs text-muted-foreground tabular-nums">
                {plainWord(step.status)} · asked {known(step.requested_quantity)} · filled {known(step.filled_quantity)} · pending {known(step.pending_quantity)}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {execution.truncated ? <p className="text-xs text-muted-foreground">Only some orders are shown.</p> : null}
      <Notes notes={notes} hasDecision />
    </>
  );
}

function Daily({ strategyId, data }: Readonly<{ strategyId: string; data: Context }>) {
  const { daily } = data;
  return (
    <>
      <p className="text-xs text-muted-foreground">For {daily.day} (IST). The day changes only this answer, not the run or decision.</p>
      <p>{daily.message}</p>
      {daily.exceptions.length ? (
        <ul className="divide-y border-y">
          {daily.exceptions.map((item, i) => (
            <li key={i} className="py-1.5">
              <span className="wrap-anywhere">{item.message}</span>
              <span className="block text-xs text-muted-foreground">
                {when(item.at)}
                {item.job_id ? (
                  <>
                    {" · "}
                    <Link href={`/strategies/${strategyId}/jobs/${item.job_id}`} className="underline underline-offset-2">
                      Open run
                    </Link>
                  </>
                ) : null}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-muted-foreground">No exceptions are listed.</p>
      )}
      {daily.truncated ? <p className="text-xs text-warn">The list is incomplete. There may be more exceptions.</p> : null}
    </>
  );
}

type Entry = { asked: boolean; result: UseQueryResult<Context>; ask: () => void };

function SinceEntry({ hasRun, entry }: Readonly<{ hasRun: boolean; entry: Entry }>) {
  const { asked, result, ask } = entry;
  if (!hasRun) return <p>No run is recorded for this choice.</p>;
  if (!asked) {
    return (
      <button type="button" className={`${btn} self-start`} onClick={ask}>
        Show changes since entry
      </button>
    );
  }
  const reading = <p role="status">Reading fills…</p>;
  if (result.isFetching) return reading;
  if (result.isError || result.data?.missing.some((item) => item.code === "since_entry_unavailable")) {
    return (
      <div role="alert" className="flex flex-wrap items-center gap-2 text-warn">
        <span>The Since entry view could not be read.</span>
        <button type="button" className={btn} onClick={() => void result.refetch()}>
          Try again
        </button>
      </div>
    );
  }
  if (!result.data) return reading;
  const card = asCard(result.data.since_entry);
  if (!card) {
    return <p>{result.data.since_entry ? "The Since entry record could not be shown." : "Changes since entry are not recorded."}</p>;
  }
  return (
    <>
      {card.summary ? <p className="wrap-anywhere">{card.summary}</p> : null}
      <Evidence card={card} />
    </>
  );
}

function Questions({ strategyId, data, entry }: Readonly<{ strategyId: string; data: Context; entry: Entry }>) {
  const chosen = data.duties.selected.filter((d) => d in DUTIES);
  const order = [...chosen, ...ALL_DUTIES.filter((d) => !chosen.includes(d))];
  const status = DAY_STATUS[data.daily.status];
  const answers: Record<Duty, ReactNode> = {
    explain_decisions: <Explain data={data} />,
    missing_evidence: data.missing.length ? (
      <ul className="list-disc pl-4">
        {data.missing.map((item) => (
          <li key={item.code}>{item.message}</li>
        ))}
      </ul>
    ) : (
      <p>No gaps are listed for this choice.</p>
    ),
    daily_exceptions: <Daily strategyId={strategyId} data={data} />,
    since_entry: <SinceEntry hasRun={data.scope.job_id !== null} entry={entry} />,
  };
  return (
    <div className="divide-y rounded-md border">
      {order.map((duty, i) => (
        <details key={duty} open={i === 0} data-testid={`question-${duty}`}>
          <summary className="cursor-pointer px-3 py-2 font-medium">
            {DUTIES[duty].question}
            {duty === "daily_exceptions" ? (
              <span className={`ml-2 inline-block rounded-sm border px-1.5 text-xs ${status.tone}`}>{status.label}</span>
            ) : null}
          </summary>
          <div className="flex flex-col gap-2 px-3 pb-3">{answers[duty]}</div>
        </details>
      ))}
    </div>
  );
}

function SideSummary({ label, side }: Readonly<{ label: string; side: Side | null }>) {
  return (
    <section aria-label={`${label} side`} className="rounded-md border p-2">
      <h4 className="font-medium">{label}</h4>
      {side ? (
        <>
          <p className="wrap-anywhere">
            {side.strategy_name} · version {side.version_number}
          </p>
          <p className="text-xs text-muted-foreground">
            {side.sample.decisions} decisions: {side.sample.hold} no change, {side.sample.proposed} proposed, {side.sample.refused} refused, {side.sample.undecided} not finished
          </p>
          <p className="text-xs text-muted-foreground">
            {when(side.first_decision_at)} to {when(side.last_decision_at)}
          </p>
        </>
      ) : (
        <p className="text-muted-foreground">No run recorded.</p>
      )}
    </section>
  );
}

function Compare({ strategyId, mode, jobId }: Readonly<{ strategyId: string; mode: Mode; jobId: string }>) {
  const compare = useMutation({
    gcTime: 0,
    mutationFn: () => call<Comparison>(strategyId, "compare", jobId && mode !== "dry_run" ? { [mode]: { job_id: jobId } } : {}),
  });
  const result = compare.data;
  return (
    <section aria-label="Practice and real money" className="flex flex-col gap-2">
      <button type="button" className={`${btn} self-start`} disabled={compare.isPending} onClick={() => compare.mutate()}>
        {compare.isPending ? "Comparing…" : "Compare Practice and real money"}
      </button>
      <p className="text-xs text-muted-foreground">
        This compares two runs of this setup. They happen at different times, so they may not be like for like.
      </p>
      {compare.isError ? <p role="alert" className="text-warn">{compare.error.message}</p> : null}
      {result ? (
        <>
          <p className={result.comparable ? "" : "text-warn"}>{result.message}</p>
          <p className="text-xs text-muted-foreground">This compares decisions, not profit. As of {istTime(result.as_of)}.</p>
          {result.mismatches.length ? (
            <ul aria-label="Differences in setup" className="divide-y border-y">
              {result.mismatches.map((item, i) => (
                <li key={i} className="py-1.5 wrap-anywhere">
                  {item.message}
                  <span className="block text-xs text-muted-foreground">
                    {item.field}: Practice {known(item.paper)} · Real money {known(item.live)}
                  </span>
                </li>
              ))}
            </ul>
          ) : null}
          {result.mismatches_truncated ? <p className="text-xs text-warn">There are more differences than shown.</p> : null}
          <div className="grid gap-2 sm:grid-cols-2">
            <SideSummary label="Practice" side={result.paper} />
            <SideSummary label="Real money" side={result.live} />
          </div>
          {result.pairs.length ? (
            <ul aria-label="Same triggers" className="divide-y border-y">
              {result.pairs.map((pair) => (
                <li key={pair.trigger_key} className="py-1.5 wrap-anywhere">
                  <span className="font-medium">{pair.same_outcome ? "Same outcome" : "Different outcome"}</span>
                  <span className="ml-2 text-xs text-muted-foreground">{pair.trigger_key}</span>
                  <p>Practice: {pair.paper.explanation}</p>
                  <p>Real money: {pair.live.explanation}</p>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-muted-foreground">No shared trigger is recorded, so no decisions are paired.</p>
          )}
        </>
      ) : null}
    </section>
  );
}

function DutiesEditor({ strategyId, mode, duties }: Readonly<{ strategyId: string; mode: Mode; duties: Duties & { version_id: string } }>) {
  const client = useQueryClient();
  // null = follow what is saved; a list = the owner's unsaved choice, in the order ticked.
  const [draft, setDraft] = useState<Duty[] | null>(null);
  const chosen = draft ?? duties.selected;
  const reload = () => client.invalidateQueries({ queryKey: ["strategy-assistant", strategyId] });
  const preview = useMutation({
    gcTime: 0,
    mutationFn: (next: Duty[]) =>
      call<DutiesPreview>(strategyId, "duties/preview", { mode, version_id: duties.version_id, duties: next }),
  });
  const confirm = useMutation({
    gcTime: 0,
    mutationFn: (preview_id: string) => call<Duties>(strategyId, "duties/confirm", { preview_id }),
    onSuccess: async () => {
      await reload();
      setDraft(null);
      preview.reset();
    },
    onError: (error) => {
      if (!(error instanceof RequestError) || error.status !== 409) return;
      preview.reset();
      void reload();
    },
  });
  const busy = preview.isPending || confirm.isPending;
  const error = confirm.error ?? preview.error;

  function toggle(duty: Duty) {
    preview.reset();
    confirm.reset();
    setDraft(chosen.includes(duty) ? chosen.filter((d) => d !== duty) : [...chosen, duty]);
  }

  return (
    <details className="rounded-md border">
      <summary className="cursor-pointer px-3 py-2 font-medium">What should come first?</summary>
      <div className="flex flex-col gap-2 px-3 pb-3">
        <p className="text-xs text-muted-foreground">
          This only orders the questions above for this version. It gives no trading permission, starts nothing and sends no alert.
        </p>
        {duties.saved_for_other_version ? <p className="text-warn">Your earlier choice was for another version. Choose again.</p> : null}
        <fieldset disabled={busy} className="flex flex-col gap-1">
          <legend className="sr-only">Show first, in the order you tick</legend>
          {ALL_DUTIES.map((duty) => (
            <label key={duty} className="flex items-center gap-2">
              <input type="checkbox" checked={chosen.includes(duty)} onChange={() => toggle(duty)} />
              {DUTIES[duty].name}
              {chosen.includes(duty) ? <span aria-hidden className="text-xs text-dim">#{chosen.indexOf(duty) + 1}</span> : null}
            </label>
          ))}
        </fieldset>
        {preview.data ? (
          <div role="group" aria-label="Confirm order" className="flex flex-col gap-1 rounded-md border p-2">
            <p>{preview.data.message}</p>
            <p>Now: {names(preview.data.current)}</p>
            <p>After: {names(preview.data.duties)}</p>
            <p className="text-xs text-muted-foreground">Not saved yet. Confirm before {istTime(preview.data.expires_at)}.</p>
            <div className="flex gap-2">
              <button type="button" className={btn} disabled={busy} onClick={() => confirm.mutate(preview.data.preview_id)}>
                Confirm
              </button>
              <button type="button" className={btn} disabled={busy} onClick={() => preview.reset()}>
                Cancel
              </button>
            </div>
          </div>
        ) : (
          <button
            type="button"
            className={`${btn} self-start`}
            disabled={busy || chosen.join() === duties.selected.join()}
            onClick={() => {
              confirm.reset();
              preview.mutate(chosen);
            }}
          >
            Preview change
          </button>
        )}
        {error ? <p role="alert" className="text-warn">{error.message}</p> : null}
        {confirm.isSuccess ? <p role="status">Saved.</p> : null}
      </div>
    </details>
  );
}

/** Keyed by strategy and the page's book, so a change there drops every choice and pending answer. */
function Panel({ strategyId, pageMode, jobs }: Readonly<{ strategyId: string; pageMode: Mode; jobs: HostedJobSummary[] }>) {
  const [mode, setMode] = useState<Mode>(pageMode);
  const [pick, setPick] = useState({ jobId: "", evaluationId: "", date: "" });
  const context = useQuery({
    queryKey: ["strategy-assistant", strategyId, mode, pick.jobId, pick.evaluationId, pick.date],
    queryFn: ({ signal }) => {
      const query = new URLSearchParams({ mode });
      if (pick.jobId) query.set("job_id", pick.jobId);
      if (pick.evaluationId) query.set("evaluation_id", pick.evaluationId);
      if (pick.date) query.set("date", pick.date);
      return call<Context>(strategyId, `context?${query}`, undefined, signal);
    },
    retry: false,
    gcTime: 0, // private records are not kept once out of view
  });
  const data = context.isError ? undefined : context.data;
  // The run the owner asked about. Held here so another decision or day does not read the fills again.
  const [asked, setAsked] = useState<{ mode: Mode; jobId: string } | null>(null);
  const sinceEntry = useQuery({
    queryKey: ["strategy-assistant-entry", strategyId, asked?.mode, asked?.jobId],
    queryFn: ({ signal }) => {
      const query = new URLSearchParams({ mode: asked!.mode, job_id: asked!.jobId, include_entry: "true" });
      return call<Context>(strategyId, `context?${query}`, undefined, signal);
    },
    enabled: asked !== null,
    retry: false,
    staleTime: Infinity,
    gcTime: 0,
  });
  const entry: Entry = {
    asked: asked !== null && asked.mode === data?.scope.mode && asked.jobId === data.scope.job_id,
    result: sinceEntry,
    ask: () => data?.scope.job_id && setAsked({ mode: data.scope.mode, jobId: data.scope.job_id }),
  };
  const runs = jobs.filter((job) => job.execution_mode === mode);
  const duties = data?.duties;

  return (
    <div className="flex flex-col gap-3 text-[13px]">
      <p className="text-xs text-muted-foreground">
        Answers come from this strategy&apos;s saved records. No model is used and nothing here can trade.
      </p>
      <div className="grid gap-2 sm:grid-cols-4">
        <label className={field}>
          Mode
          <select
            className={control}
            value={mode}
            onChange={(event) => {
              setMode(event.target.value as Mode);
              setPick({ jobId: "", evaluationId: "", date: "" });
              setAsked(null);
            }}
          >
            {MODES.map((item) => (
              <option key={item} value={item}>
                {executionModeLabel(item)}
              </option>
            ))}
          </select>
        </label>
        <label className={field}>
          Run
          <select className={control} value={pick.jobId} onChange={(event) => setPick({ jobId: event.target.value, evaluationId: "", date: "" })}>
            <option value="">Latest run</option>
            {pick.jobId && !runs.some((job) => job.job_id === pick.jobId) ? <option value={pick.jobId}>Selected run</option> : null}
            {runs.map((job) => (
              <option key={job.job_id} value={job.job_id}>
                {when(job.created_at)} · #{job.attempt}
              </option>
            ))}
          </select>
        </label>
        <label className={field}>
          Decision
          <select
            className={control}
            disabled={!data?.decisions.length}
            value={data?.decision?.evaluation_id ?? ""}
            // Pin the run and day too, so a newer run cannot move the chosen decision.
            onChange={(event) =>
              data && setPick({ jobId: data.scope.job_id ?? "", evaluationId: event.target.value, date: data.scope.day })
            }
          >
            {data?.decision ? null : <option value="">None recorded</option>}
            {data?.decision && !data.decisions.some((d) => d.evaluation_id === data.decision?.evaluation_id) ? (
              <option value={data.decision.evaluation_id}>
                {when(data.decision.decided_at)} · {OUTCOMES[data.decision.outcome]}
              </option>
            ) : null}
            {data?.decisions.map((decision) => (
              <option key={decision.evaluation_id} value={decision.evaluation_id}>
                {when(decision.decided_at)} · {OUTCOMES[decision.outcome]}
              </option>
            ))}
          </select>
        </label>
        <label className={field}>
          Day for exceptions (IST)
          <input
            type="date"
            className={control}
            value={pick.date || data?.scope.day || ""}
            onChange={(event) => setPick({ ...pick, date: event.target.value })}
          />
        </label>
      </div>
      {context.isLoading ? <p role="status">Reading records…</p> : null}
      {context.isError ? (
        <div role="alert" className="flex flex-wrap items-center gap-2 text-warn">
          <span>
            {context.error instanceof RequestError && context.error.status === 404
              ? "No record was found for this choice."
              : context.error.message}
          </span>
          <button type="button" className={btn} onClick={() => void context.refetch()}>
            Try again
          </button>
        </div>
      ) : null}
      {data ? (
        <>
          <p data-testid="assistant-scope" className="text-xs wrap-anywhere text-muted-foreground">
            <span className="font-medium text-foreground">{executionModeLabel(data.scope.mode)}</span>
            {" · "}
            {data.scope.strategy_name}
            {" · "}
            {data.job ? `Run #${data.job.attempt}, ${jobStatusLabel(data.job.status)}, started ${when(data.job.created_at)}` : "No run"}
            {" · "}
            {data.scope.version_number === null ? "Version not recorded" : `Version ${data.scope.version_number}`}
            {" · "}as of {istTime(data.as_of)}{" "}
            <button
              type="button"
              className="underline underline-offset-2"
              disabled={context.isFetching}
              onClick={() => {
                setAsked(null);
                void context.refetch();
              }}
            >
              Refresh
            </button>
          </p>
          <Questions strategyId={strategyId} data={data} entry={entry} />
          {duties?.available && duties.version_id ? (
            <DutiesEditor
              key={`${mode}:${duties.version_id}`}
              strategyId={strategyId}
              mode={mode}
              duties={{ ...duties, version_id: duties.version_id }}
            />
          ) : null}
        </>
      ) : null}
      <Compare key={`${mode}:${pick.jobId}`} strategyId={strategyId} mode={mode} jobId={pick.jobId} />
    </div>
  );
}

/** Absent when the assistant is off; reads nothing until opened. */
export function StrategyAssistant({ strategyId, mode, jobs, initiallyOpen = false }: Readonly<{ strategyId: string; mode: HostedScope; jobs: HostedJobSummary[]; initiallyOpen?: boolean }>) {
  const assistant = useAssistant();
  const [open, setOpen] = useState(initiallyOpen);
  if (!assistant?.status) return null;
  return (
    <section id="ask-strategy" aria-label="Strategy assistant" className="flex flex-col gap-3">
      <button type="button" className={`${btn} self-start`} aria-expanded={open} onClick={() => setOpen(!open)}>
        <Sparkles className="size-3.5" aria-hidden />
        Ask about this strategy
      </button>
      {open ? <Panel key={`${strategyId}:${mode}`} strategyId={strategyId} pageMode={mode} jobs={jobs} /> : null}
    </section>
  );
}

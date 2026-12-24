"use client";

/**
 * "Ask about this strategy": a chat first, then fixed questions answered from the strategy's own records
 * (backend/assistant/strategy-contract.md). Nothing here can trade.
 */

import Link from "next/link";
import { useMemo, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";

import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { Evidence, istTime } from "@/features/assistant/components/evidence";
import { MarketContext } from "@/features/assistant/components/market-context";
import type { Card } from "@/features/assistant/lib/api";
import { StrategyChat, type ChatScope } from "@/features/strategies/components/strategy-chat";
import { jobStatusLabel } from "@/features/strategies/lib/format";
import { executionModeLabel, type HostedScope } from "@/features/strategies/lib/modes";
import { call, RequestError } from "@/features/strategies/lib/strategy-assistant-api";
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
    version_id?: string | null;
    version_number: number | null;
    evaluation_id?: string | null;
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
  /** Filled only when the request names one held or refused decision. */
  nifty_after?: NiftyMove | null;
  duties: Duties;
};

type NiftyMove = {
  benchmark: string;
  message: string | null;
  start: { at: string; level: number } | null;
  points: { minutes: number; status: "ready" | "pending" | "after_close" | "missing"; at: string; level: number | null; change_pct: number | null }[];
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

/** Symbols in the orders of the decision on screen, each once. None without a decision. */
function decisionSymbols(data: Context | undefined): string[] {
  if (!data?.decision) return [];
  return [...new Set(data.execution.steps.map((step) => step.symbol?.trim() ?? "").filter(Boolean))];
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

type Kind = "refused" | "undecided" | "proposed" | "hold";
/** In the order shown: what stopped a trade first, the strategy's own choice last. */
const KINDS: Record<Kind, { label: string; note: string }> = {
  refused: { label: "Refused", note: "" },
  undecided: { label: "Not finished", note: "No final decision is recorded. That does not mean a trade was missed." },
  proposed: { label: "Trade proposed", note: "This list does not show fills. Open a decision to check its orders." },
  hold: { label: "Chose not to trade", note: "The strategy’s own choice. It does not show a missed profit." },
};

function kindOf({ outcome, request }: Decision): Kind {
  return request && (request.refusal_code || request.status === "refused" || request.status === "rejected") ? "refused" : outcome;
}

function reasonOf(decision: Decision, kind: Kind): { text: string; coded: boolean } {
  const { request, reason_code: own } = decision;
  if (kind === "proposed") return { text: request ? `Request ${plainWord(request.status).toLowerCase()}` : "No trade request recorded", coded: false };
  const code = (kind === "refused" && request?.refusal_code) || own || (request?.status === "rejected" ? "rejected" : null);
  return { text: code ? plainWord(code) : "No reason code recorded", coded: Boolean(code) };
}

/** What an order lacks, from its own quantities, or null when it filled in full. A request alone is never a fill. */
function shortfall({ requested_quantity: asked, filled_quantity: filled, pending_quantity: pending, status }: Context["execution"]["steps"][number]): string | null {
  if (asked === null || filled === null || status === "unknown") return "fill not confirmed";
  if (filled >= asked) return null;
  return `${filled} of ${asked} filled, ${pending === null ? "pending quantity not recorded" : pending > 0 ? `${pending} still pending` : "none pending"}`;
}

/** Why listed decisions have no confirmed trade. Uses only the records already read for this mode and run. */
function NotTraded({ strategyId, data, onOpen }: Readonly<{ strategyId: string; data: Context; onOpen: (evaluationId: string) => void }>) {
  const { decision: shown, execution, daily } = data;
  const listed = shown && !data.decisions.some((d) => d.evaluation_id === shown.evaluation_id) ? [...data.decisions, shown] : data.decisions;
  const short = execution.steps.flatMap((step) => {
    const gap = shortfall(step);
    return gap ? [{ step, gap }] : [];
  });
  const filled = execution.steps.length > 0 && !short.length && !execution.truncated;

  const groups = new Map<string, { kind: Kind; reason: string; coded: boolean; decisions: Decision[] }>();
  for (const decision of listed) {
    const kind = kindOf(decision);
    if (kind === "proposed" && filled && decision.evaluation_id === shown?.evaluation_id) continue;
    const { text, coded } = reasonOf(decision, kind);
    const group = groups.get(`${kind}|${text}`) ?? { kind, reason: text, coded, decisions: [] };
    group.decisions.push(decision);
    groups.set(`${kind}|${text}`, group);
  }
  const order = Object.keys(KINDS);
  const sorted = [...groups.values()].sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind) || b.decisions.length - a.decisions.length);
  const blockers = sorted.filter((group) => group.kind === "refused" && group.coded);
  const most = blockers[0]?.decisions.length;
  const top = blockers.filter((group) => group.decisions.length === most).map((group) => group.reason);

  const times = listed.flatMap((d) => (d.decided_at ? [d.decided_at] : [])).sort((a, b) => Date.parse(a) - Date.parse(b));
  const ids = new Set(listed.map((d) => d.evaluation_id));
  const runs = daily.exceptions.filter((item) => !item.evaluation_id || !ids.has(item.evaluation_id));
  const heading = "text-xs font-medium text-dim";
  return (
    <>
      <p className="text-xs text-muted-foreground">
        {listed.length
          ? `${listed.length} ${listed.length === 1 ? "decision" : "decisions"} listed for this run${times.length ? `, ${when(times[0])} to ${when(times.at(-1))}` : ""}. Others may not be listed.`
          : "No decision is listed for this run."}
      </p>
      {top.length ? <p>Most common blocker: {top.join(", ")} ({most} of {listed.length} listed{top.length > 1 ? " each" : ""}).</p> : null}
      {sorted.length ? (
        <ul aria-label="Decisions without a confirmed trade" className="divide-y border-y">
          {sorted.map(({ kind, reason, decisions }) => (
            <li key={`${kind}|${reason}`}>
              <details>
                <summary className="cursor-pointer py-1.5 wrap-anywhere">
                  <span className="font-medium">{KINDS[kind].label}</span> · {reason} ({decisions.length})
                </summary>
                {KINDS[kind].note ? <p className="text-xs text-muted-foreground">{KINDS[kind].note}</p> : null}
                <div className="flex max-h-48 flex-wrap items-center gap-1.5 overflow-y-auto py-1.5">
                  {decisions.map((d) => d.evaluation_id === shown?.evaluation_id ? (
                    <span key={d.evaluation_id} className="text-xs text-muted-foreground">{when(d.decided_at)} · Shown now</span>
                  ) : (
                    <button key={d.evaluation_id} type="button" className={btn} aria-label={`Open decision, ${when(d.decided_at)}`} onClick={() => onOpen(d.evaluation_id)}>
                      {when(d.decided_at)}
                    </button>
                  ))}
                </div>
              </details>
            </li>
          ))}
        </ul>
      ) : null}
      {shown && execution.steps.length ? (
        <section aria-label="Orders of the decision shown">
          <h4 className={heading}>Orders of the decision shown</h4>
          {short.length ? (
            <ul>
              {short.map(({ step, gap }, i) => (
                <li key={i} className="tabular-nums wrap-anywhere">
                  {step.side ?? "Side not recorded"} {step.symbol ?? "Symbol not recorded"} · {plainWord(step.status)} · {gap}
                </li>
              ))}
            </ul>
          ) : <p>The listed orders filled in full.</p>}
          {execution.truncated ? <p className="text-xs text-warn">Only some orders are listed.</p> : null}
        </section>
      ) : null}
      <section aria-label="Missed or unusual runs">
        <h4 className={heading}>Missed or unusual runs</h4>
        <p>{daily.day} (IST): {daily.message}</p>
        {runs.length ? (
          <ul>
            {runs.map((item, i) => (
              <li key={i} className="wrap-anywhere">
                {item.message} <span className="text-xs text-muted-foreground">{when(item.at)}</span>{" "}
                {item.job_id ? <Link href={`/strategies/${strategyId}/jobs/${item.job_id}`} className="text-xs underline underline-offset-2">Open run</Link> : null}
              </li>
            ))}
          </ul>
        ) : null}
        {daily.truncated ? <p className="text-xs text-warn">This day’s list is incomplete.</p> : null}
      </section>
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

const NO_LEVEL: Record<string, string> = { pending: "Not reached yet", after_close: "After market close" };
const indexLevel = (value: number) => value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** The index's own move after a decision without a trade. Never a stock move or a strategy result. */
function NiftyAfter({ move, onShow }: Readonly<{ move: NiftyMove | null | undefined; onShow: () => void }>) {
  if (!move) return <button type="button" className={`${btn} self-start`} onClick={onShow}>Show NIFTY 50 after this decision</button>;
  if (!move.start) return <p>{move.message ?? "No NIFTY 50 price is recorded."}</p>;
  const rows = [{ minutes: 0, status: "ready", change_pct: null, ...move.start }, ...move.points];
  return (
    <>
      <p className="text-xs text-muted-foreground">Index only. This is not what a stock or this strategy would have made.</p>
      <table className="w-full max-w-md tabular-nums">
        <caption className="sr-only">{move.benchmark} after this decision</caption>
        <thead className="text-xs text-muted-foreground">
          <tr>
            <th scope="col" className="py-1 text-left font-normal">Minute close (IST)</th>
            <th scope="col" className="py-1 text-right font-normal">{move.benchmark}</th>
            <th scope="col" className="py-1 text-right font-normal">Change</th>
          </tr>
        </thead>
        <tbody className="divide-y border-y">
          {rows.map(({ minutes, status, at, level, change_pct: change }) => (
            <tr key={minutes}>
              <th scope="row" className="py-1.5 text-left font-normal">
                {minutes ? `${minutes} min later` : "First close"}
                <span className="block text-xs text-muted-foreground">{when(at)}</span>
              </th>
              {level === null ? (
                <td colSpan={2} className="text-right text-muted-foreground">{NO_LEVEL[status] ?? "Price not recorded"}</td>
              ) : (
                <>
                  <td className="text-right">{indexLevel(level)}</td>
                  <td className="text-right">{change === null ? "" : `${change > 0 ? "+" : ""}${change.toFixed(2)}%`}</td>
                </>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

type Opened = "decision" | "nifty";

/** One function for every render, so React calls it only when the element appears. */
const focusOnMount = (element: HTMLElement | null) => element?.focus();

/** `opened`: a button below chose this decision, so the answer it asked for opens and takes focus. */
function Questions({ strategyId, data, entry, opened, onOpen }: Readonly<{ strategyId: string; data: Context; entry: Entry; opened?: Opened; onOpen: (evaluationId: string, opened: Opened) => void }>) {
  const { decision } = data;
  const drilled = opened === "decision";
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
        <details key={duty} open={i === 0 || (drilled && duty === "explain_decisions")} data-testid={`question-${duty}`}>
          <summary tabIndex={0} ref={drilled && duty === "explain_decisions" ? focusOnMount : undefined} className="cursor-pointer px-3 py-2 font-medium">
            {DUTIES[duty].question}
            {duty === "daily_exceptions" ? (
              <span className={`ml-2 inline-block rounded-sm border px-1.5 text-xs ${status.tone}`}>{status.label}</span>
            ) : null}
          </summary>
          <div className="flex flex-col gap-2 px-3 pb-3">{answers[duty]}</div>
        </details>
      ))}
      <details data-testid="question-not_traded">
        <summary className="cursor-pointer px-3 py-2 font-medium">What didn’t trade, and why?</summary>
        <div className="flex flex-col gap-2 px-3 pb-3"><NotTraded strategyId={strategyId} data={data} onOpen={(id) => onOpen(id, "decision")} /></div>
      </details>
      {decision?.outcome === "hold" || decision?.outcome === "refused" ? (
        <details open={opened === "nifty"} data-testid="question-nifty_after">
          <summary tabIndex={0} ref={opened === "nifty" ? focusOnMount : undefined} className="cursor-pointer px-3 py-2 font-medium">What did NIFTY 50 do next?</summary>
          <div className="flex flex-col gap-2 px-3 pb-3"><NiftyAfter move={data.nifty_after} onShow={() => onOpen(decision.evaluation_id, "nifty")} /></div>
        </details>
      ) : null}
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

/** The scope the server resolved, with unknown ids left out. */
function chatScope({ mode, version_id, job_id, evaluation_id, day }: Context["scope"]): ChatScope {
  return {
    mode,
    ...(version_id ? { version_id } : {}),
    ...(job_id ? { job_id } : {}),
    ...(evaluation_id ? { evaluation_id } : {}),
    ...(day ? { date: day } : {}),
  };
}

const fold = "cursor-pointer rounded-sm py-1 text-xs text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring";

/** Keyed by strategy and the page's book, so a change there drops every choice and pending answer. */
function Panel({ strategyId, pageMode, jobs }: Readonly<{ strategyId: string; pageMode: Mode; jobs: HostedJobSummary[] }>) {
  const [mode, setMode] = useState<Mode>(pageMode);
  const [pick, setPick] = useState<{ jobId: string; evaluationId: string; date: string; opened?: Opened }>({ jobId: "", evaluationId: "", date: "" });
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
  const symbols = useMemo(() => decisionSymbols(data), [data]);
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
      {data ? (
        <p data-testid="assistant-scope" className="text-xs wrap-anywhere text-muted-foreground">
          <span className="font-medium text-foreground">{executionModeLabel(data.scope.mode)}</span>
          {" · "}
          {data.scope.strategy_name}
          {" · "}
          {data.job ? `Run #${data.job.attempt}, ${jobStatusLabel(data.job.status)}, started ${when(data.job.created_at)}` : "No run"}
          {data.decision ? ` · Decision ${when(data.decision.decided_at)}` : ""}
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
      ) : null}
      <details>
      <summary className={fold}>Change mode, run or decision</summary>
      <div className="grid gap-2 pt-1 sm:grid-cols-4">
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
            onChange={(event) => setPick({ ...pick, date: event.target.value, opened: undefined })}
          />
        </label>
      </div>
      </details>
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
      {/* A new choice starts with an empty box, so words meant for one book are never sent to another. */}
      <StrategyChat
        key={[mode, pick.jobId, pick.evaluationId, pick.date].join("|")}
        strategyId={strategyId}
        scope={data ? chatScope(data.scope) : null}
      />
      <details data-testid="strategy-records">
      <summary className={fold}>Records and settings</summary>
      <div className="flex flex-col gap-3 pt-1">
      <p className="text-xs text-muted-foreground">Read directly from saved records, without AI. Nothing here can trade.</p>
      {data ? (
        <>
          <Questions
            strategyId={strategyId}
            data={data}
            entry={entry}
            opened={pick.opened}
            onOpen={(evaluationId, opened) => setPick({ jobId: data.scope.job_id ?? "", evaluationId, date: data.scope.day, opened })}
          />
          {/* Public information as of now. Kept outside the answers, so it does not read as a reason for the decision. */}
          <MarketContext
            key={[strategyId, data.scope.mode, data.scope.job_id, data.decision?.evaluation_id, data.scope.day].join("|")}
            symbols={symbols}
          />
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
      </details>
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

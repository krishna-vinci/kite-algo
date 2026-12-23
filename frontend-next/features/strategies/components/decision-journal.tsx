"use client";

import { LoadError, LoadingRows, Section, Surface } from "@/components/shared/page";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import {
  useDecisionJournal,
  type Decision,
  type DecisionChange,
  type DecisionJournalData,
  type TargetRow,
} from "@/features/strategies/hooks/use-decision-journal";
import { executionModeLabel } from "@/features/strategies/lib/modes";
import { dayAndTime, plainWord, sentenceCase } from "@/lib/format";
import { useNow } from "@/lib/owner/queries";

const SHOWN = 5;

const EXECUTION_LABEL: Record<Decision["execution"]["status"], string> = {
  filled: "Filled",
  partial: "Partly filled",
  pending: "Orders not finished",
  failed: "Not filled",
  unknown: "Outcome not confirmed",
  not_started: "Not sent",
  not_applicable: "No order needed",
};

function outcomeLabel(decision: Decision) {
  if (decision.outcome === "hold") return "No change";
  if (decision.outcome === "refused") return "Refused";
  if (decision.outcome === "undecided") return "No answer recorded";
  return EXECUTION_LABEL[decision.execution.status] ?? "Outcome not confirmed";
}

const count = (value: number | null) => (value == null ? "Not known" : value.toLocaleString("en-IN"));

function ChangeList({ changes }: Readonly<{ changes: DecisionChange[] }>) {
  return (
    <ul className="mt-1 flex flex-wrap gap-x-4 gap-y-1 tabular-nums">
      {changes.map((change) => (
        <li key={change.instrument}>
          <span className="font-medium">{change.instrument}</span>{" "}
          {change.previous == null ? `target ${count(change.target)}` : `${count(change.previous)} → ${count(change.target)}`}
        </li>
      ))}
    </ul>
  );
}

function Changes({ decision }: Readonly<{ decision: Decision }>) {
  const { changes, changes_total: total } = decision;
  if (decision.outcome !== "proposed" && decision.outcome !== "refused") return null;
  if (!changes) return <p className="text-muted-foreground">Target quantities were not recorded in a form the app can compare.</p>;
  if (changes.length === 0) return <p className="text-muted-foreground">The target quantities did not change.</p>;
  const rest = changes.slice(SHOWN);
  return (
    <div>
      <p className="text-muted-foreground">Planned target changes. These are not fills.</p>
      <ChangeList changes={changes.slice(0, SHOWN)} />
      {rest.length ? (
        <details className="mt-1">
          <summary className="w-fit cursor-pointer text-muted-foreground hover:text-foreground">
            {(total ?? changes.length) - SHOWN} more changes
          </summary>
          <ChangeList changes={rest} />
          {total != null && total > changes.length ? <p>Showing the first {changes.length}.</p> : null}
        </details>
      ) : null}
    </div>
  );
}

function Orders({ decision }: Readonly<{ decision: Decision }>) {
  const { steps, truncated } = decision.execution;
  if (!steps.length) return null;
  return (
    <details>
      <summary className="w-fit cursor-pointer text-muted-foreground hover:text-foreground">Orders from this decision</summary>
      <ul className="mt-1 space-y-1 tabular-nums">
        {steps.map((step, index) => (
          <li key={index}>
            {step.side === "BUY" ? "Buy" : step.side === "SELL" ? "Sell" : "Order"} {step.symbol ?? "unknown instrument"}
            {" · "}requested {count(step.requested_quantity)}, filled {count(step.filled_quantity)} · {plainWord(step.status)}
          </li>
        ))}
      </ul>
      {truncated ? <p className="text-muted-foreground">Showing the first {steps.length} orders.</p> : null}
    </details>
  );
}

function DecisionEntry({ decision, now }: Readonly<{ decision: Decision; now: Date }>) {
  return (
    <div className="flex flex-col gap-2 px-4 py-3.5">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <p className="font-medium">{outcomeLabel(decision)}</p>
        <p className="text-sm text-muted-foreground">
          <time dateTime={decision.at}>{sentenceCase(dayAndTime(decision.at, now)) || "Time not known"}</time>
          {decision.version == null ? " · Version not recorded" : ` · Version ${decision.version}`}
        </p>
      </div>
      <p>
        {decision.explanation}
        {decision.outcome === "proposed" ? ` ${decision.execution.message}` : null}
      </p>
      {decision.strategy_summary ? <p className="text-muted-foreground">Strategy note · {decision.strategy_summary}</p> : null}
      <Changes decision={decision} />
      <Orders decision={decision} />
    </div>
  );
}

const ROW_NOTE: Record<TargetRow["status"], string> = {
  matched: "Matches",
  different: "Different",
  unknown: "Cannot compare",
  not_in_target: "Not in the target",
};

function TargetComparison({ comparison, now }: Readonly<{ comparison: DecisionJournalData["comparison"]; now: Date }>) {
  if (!comparison) {
    return (
      <p className="px-4 py-3.5 text-muted-foreground">
        The latest decision has no recorded target quantities to compare with holdings.
      </p>
    );
  }
  const { rows, total, matched, holdings_known: known, holdings_as_of: asOf } = comparison;
  const open = rows.filter((row) => row.status !== "matched");
  const hidden = total - matched - open.length;
  return (
    <div className="px-4 py-3.5">
      <p className="font-medium">Latest target and current holdings</p>
      <p className="text-muted-foreground">
        {!known
          ? "This strategy's holdings are not confirmed yet, so they cannot be compared."
          : total === 0
            ? "The target is empty and the strategy holds nothing."
            : matched === total
              ? `All ${total} match.`
              : `${matched} of ${total} match.`}
        {known && asOf ? ` Holdings updated ${dayAndTime(asOf, now)}.` : null}
      </p>
      {open.length ? (
        <div className="mt-2 max-h-72 overflow-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Instrument</TableHead>
                <TableHead className="text-right">Target</TableHead>
                <TableHead className="text-right">Holds now</TableHead>
                <TableHead>Result</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {open.map((row) => (
                <TableRow key={`${row.instrument}:${row.product}`}>
                  <TableCell className="font-medium">{row.instrument}</TableCell>
                  <TableCell className="text-right">{row.target == null ? "Not recorded" : count(row.target)}</TableCell>
                  <TableCell className="text-right">{count(row.held)}</TableCell>
                  <TableCell>{ROW_NOTE[row.status]}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          {hidden > 0 ? <p className="mt-1 text-muted-foreground">{hidden} more are not shown.</p> : null}
        </div>
      ) : null}
    </div>
  );
}

/** What the strategy decided, what it aimed for, and what it holds now. Read-only. */
export function DecisionJournal({
  strategyId,
  mode,
  revision,
}: Readonly<{ strategyId: string; mode: string | null | undefined; revision?: string }>) {
  const now = useNow();
  const book = mode === "live" || mode === "paper" ? mode : null;
  const journal = useDecisionJournal(strategyId, book, revision);
  if (!book) return null;
  const data = journal.data;
  const [latest, ...earlier] = data?.decisions ?? [];

  return (
    <Section title="Latest decision" note={executionModeLabel(book)}>
      {journal.isLoading ? (
        <Surface>
          <LoadingRows rows={1} />
        </Surface>
      ) : !data ? (
        <Surface>
          <LoadError what="recent decisions" onRetry={() => void journal.refetch()} />
        </Surface>
      ) : !latest ? (
        <p className="text-muted-foreground">No recent decision is recorded. This does not mean the strategy chose to hold.</p>
      ) : (
        <Surface className="divide-y">
          <DecisionEntry decision={latest} now={now} />
          {latest.version != null && data.newest_version != null && latest.version !== data.newest_version ? (
            <p className="px-4 py-2.5 text-muted-foreground">
              Version {latest.version} made this decision. The newest version is {data.newest_version}.
            </p>
          ) : null}
          <TargetComparison comparison={data.comparison} now={now} />
          {earlier.length ? (
            <details>
              <summary className="cursor-pointer px-4 py-2.5 text-muted-foreground hover:text-foreground">
                Earlier decisions ({earlier.length})
              </summary>
              <p className="px-4 pb-2 text-sm text-muted-foreground">Some older “No change” decisions may be left out.</p>
              <div className="divide-y border-t">
                {earlier.map((decision) => <DecisionEntry key={decision.id} decision={decision} now={now} />)}
              </div>
            </details>
          ) : null}
        </Surface>
      )}
    </Section>
  );
}

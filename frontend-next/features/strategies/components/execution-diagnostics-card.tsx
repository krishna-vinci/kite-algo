"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { hostedKeys } from "@/features/strategies/hooks/keys";
import { plainWord } from "@/lib/format";
import { fetchExecutionDiagnostics } from "@/lib/hosted-strategies/api";
import type { ExecutionDiagnosticLeg } from "@/lib/hosted-strategies/types";

const CLOCK = new Intl.DateTimeFormat("en-IN", {
  timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit",
  fractionalSecondDigits: 3, hourCycle: "h23",
});
const PRICE = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 4 });

function timeLabel(value: string | null) {
  const time = value && Date.parse(value);
  return typeof time === "number" && Number.isFinite(time) ? CLOCK.format(time) : "Unknown";
}

function elapsed(value: number | null) {
  if (value === null) return "Unknown";
  return value < 1000 ? `${value} ms` : `${(value / 1000).toFixed(3)} s`;
}

function facts(rows: [string, string | number][]) {
  return (
    <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5 text-xs tabular-nums sm:grid-cols-3">
      {rows.map(([label, value]) => (
        <div key={label} className="min-w-0">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="text-[13px] break-words">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function LegTiming({ leg, live }: Readonly<{ leg: ExecutionDiagnosticLeg; live: boolean }>) {
  const requested = leg.requested_quantity ?? leg.target_quantity;
  const quantity = leg.filled_quantity === null ? "Unknown" : requested === null
    ? String(leg.filled_quantity) : `${leg.filled_quantity} of ${requested}`;
  const adverse = leg.slippage_per_unit === null ? "Unknown"
    : `${leg.slippage_per_unit > 0 ? "+" : ""}${PRICE.format(leg.slippage_per_unit)}`;
  return (
    <div className="space-y-2 border-t py-3">
      <p className="break-words text-sm font-medium">
        {leg.symbol ? [leg.side, leg.exchange, leg.symbol, leg.product].filter(Boolean).join(" ") : `Leg ${leg.step_no}`}
        {leg.state ? <span className="ml-2 text-xs font-normal text-muted-foreground">{plainWord(leg.state)}</span> : null}
      </p>
      {leg.fill_coverage === "ambiguous" ? <p className="text-xs font-medium text-warn">Fill attribution is ambiguous for this leg.</p> : null}
      {facts([
        ["Filled quantity observed", quantity],
        ["Unfilled quantity", leg.outstanding_quantity ?? "Unknown"],
        ["Requested quantity", requested ?? "Unknown"],
        ["Average fill price (₹)", leg.average_fill_price === null ? "Unknown" : PRICE.format(leg.average_fill_price)],
        ["Charges (₹)", leg.charges_inr == null ? "Unknown" : `${PRICE.format(leg.charges_inr)} (${leg.charges_status})`],
        ["Adverse slippage per unit (₹)", adverse],
        ["Decision price (₹)", leg.decision_price === null ? "Unknown" : PRICE.format(leg.decision_price)],
        ...(live ? [
          ["Release quote", timeLabel(leg.quote_as_of)],
          ["Release bid / ask (₹)", [leg.bid, leg.ask].map(value => value == null ? "Unknown" : PRICE.format(value)).join(" / ")],
        ] as [string, string][] : []),
      ])}
      <p className="pt-1 text-xs font-medium">Order and fill timing</p>
      {facts([
        ...(live ? [
          ["Writer claim", timeLabel(leg.writer_claimed_at)],
          ["Broker send", timeLabel(leg.broker_sent_at)],
          ["Kite order time", timeLabel(leg.broker_placed_at)],
          ["Broker ACK recorded", timeLabel(leg.ack_recorded_at)],
          ["Claim to recorded ACK", elapsed(leg.claim_to_ack_ms)],
        ] as [string, string][] : [["Paper order accepted", timeLabel(leg.ack_recorded_at)]] as [string, string][]),
        ["First fill", timeLabel(leg.first_fill_at)],
        ["Last fill", timeLabel(leg.last_fill_at)],
        ["Recorded ACK to first fill", elapsed(leg.ack_to_first_fill_ms)],
        ["First to last fill", elapsed(leg.fill_span_ms)],
        ["Decision to last fill", elapsed(leg.decision_to_last_fill_ms ?? null)],
      ])}
    </div>
  );
}

export function ExecutionDiagnosticsCard({ strategyId, jobId, running }: Readonly<{
  strategyId: string;
  jobId: string;
  running: boolean;
}>) {
  const [open, setOpen] = useState(false);
  const query = useQuery({
    queryKey: hostedKeys.executionDiagnostics(strategyId, jobId),
    queryFn: ({ signal }) => fetchExecutionDiagnostics(strategyId, jobId, signal),
    enabled: open,
    refetchInterval: open && running ? 5_000 : false,
    retry: false,
  });
  const report = query.data;
  return (
    <Card>
      <details className="px-3 sm:px-4" onToggle={(event) => setOpen(event.currentTarget.open)}>
        <summary className="w-fit cursor-pointer py-1 font-semibold">Execution diagnostics</summary>
        {open ? (
          <div className="mt-3 space-y-3">
            {query.isPending ? <p role="status" className="text-sm text-muted-foreground">Reading execution evidence…</p>
              : query.isError ? (
                <div className="flex flex-wrap items-center gap-3">
                  <p role="alert" className="text-sm">Could not load execution diagnostics.</p>
                  <Button size="sm" variant="outline" onClick={() => void query.refetch()}>Try again</Button>
                </div>
              ) : report?.evaluations.length ? (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-xs text-muted-foreground">Times in IST. ACK means the order was accepted. Check filled quantity for execution.</p>
                    <Button size="sm" variant="outline" disabled={query.isFetching} onClick={() => void query.refetch()}>Refresh evidence</Button>
                  </div>
                  {report.truncated ? <p className="text-xs text-muted-foreground">Showing the latest 20 evaluations.</p> : null}
                  {report.evaluations.map((entry, index) => (
                    <details key={entry.evaluation_id} open={index === 0} className="rounded-md border px-2.5 py-2 sm:px-3">
                      <summary className="cursor-pointer break-words text-sm font-medium tabular-nums">
                        {timeLabel(entry.decision_at ?? entry.proposal_at)} · {plainWord(entry.status) || "Evaluation"}
                      </summary>
                      <div className="mt-2 space-y-3">
                        {facts([
                          ["Input observed", timeLabel(entry.input_at)],
                          ["Decision committed", timeLabel(entry.decision_at)],
                          ["Proposal recorded", timeLabel(entry.proposal_at)],
                          ["Execution queued", timeLabel(entry.queued_at)],
                          ["Dispatch started", timeLabel(entry.dispatch_started_at)],
                          ["Input to decision", elapsed(entry.input_to_decision_ms)],
                          ["Dispatch queue wait", elapsed(entry.dispatch_queue_ms)],
                        ])}
                        {entry.legs.map((leg) => <LegTiming key={leg.step_no} leg={leg} live={report.environment === "live"} />)}
                      </div>
                    </details>
                  ))}
                </>
              ) : <p className="text-sm text-muted-foreground">No execution evidence has been recorded for this run.</p>}
          </div>
        ) : null}
      </details>
    </Card>
  );
}

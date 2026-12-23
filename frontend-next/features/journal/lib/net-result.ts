/**
 * Facts behind "gross, minus charges, equals net", for display only. Gross and net are the server's figures:
 * nothing here works out a rate, splits a combined charge or changes accounting. Missing charges stay unknown.
 */

import type { EpisodeOutcome, JournalV2ExecutionFillView } from "@/lib/journal/types-v2";
import type { JournalDay, JournalEnvironment, JournalTrade } from "@/lib/journal/v3";

/** `recorded`: there is an amount, but the source does not say whether it is an estimate or the final charge. */
export type ChargesBasis = "actual" | "estimated" | "mixed" | "recorded" | "unknown";

export type ChargeItem = { label: string; amount: number };

export type NetResultFacts = {
  gross: number | null;
  /** When `incomplete`, only the known part. Null when nothing is known. */
  charges: number | null;
  /** Null whenever any charge is missing. */
  net: number | null;
  basis: ChargesBasis;
  source: string;
  incomplete?: boolean;
  /** With `incomplete`: the server's result after only the known charges. */
  netOfKnown?: number | null;
  open?: boolean;
  /** Date of the fee schedule behind an estimate. No current API sends one. */
  scheduleDate?: string | null;
  /** Shown only when they add up to `charges`. */
  items?: ChargeItem[];
  warning?: string;
};

type Value = number | string | null | undefined;

function num(value: Value): number | null {
  if (value == null || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

const SOURCES = {
  practice: "The app's practice estimate. No broker charged this money.",
  journal: "Recorded by the journal, which does not say whether this is a broker quote, an estimate or the final charge.",
  unknown: "No charges were recorded.",
  actual: "Reconciled with the broker.",
  quoted: "Kite's quote, taken before the order. The final contract note can differ.",
  estimated: "The app's estimate. The final contract note can differ.",
  mixed: "Some charges are reconciled with the broker and some are estimates.",
};

type Coverage = "all" | "some" | "none";

function build({
  gross,
  charges,
  net,
  basis,
  source,
  coverage,
  open,
}: {
  gross: number | null;
  charges: number | null;
  net: number | null;
  basis: ChargesBasis;
  source: string;
  coverage: Coverage;
  open?: boolean;
}): NetResultFacts {
  if (coverage === "none" || charges == null) {
    return { gross, charges: null, net: null, basis: "unknown", source: SOURCES.unknown, open };
  }
  const incomplete = coverage === "some";
  return { gross, charges, net: incomplete ? null : net, basis, source, incomplete, netOfKnown: incomplete ? net : undefined, open };
}

/**
 * Totals with no fill detail (a strategy, a comparison, an overview). Zero charges on real trades means none
 * were recorded. Totals cannot reveal that only some trades are missing charges unless `incomplete` says so.
 */
export function fromTotals(input: {
  environment: JournalEnvironment;
  gross: Value;
  charges: Value;
  net: Value;
  trades?: number;
  incomplete?: boolean;
  open?: boolean;
}): NetResultFacts {
  const charges = num(input.charges);
  const none = charges == null || charges < 0 || (charges === 0 && input.trades !== 0);
  const paper = input.environment === "paper";
  return build({
    gross: num(input.gross),
    charges,
    net: num(input.net),
    basis: paper ? "estimated" : "recorded",
    source: paper ? SOURCES.practice : SOURCES.journal,
    coverage: none ? "none" : input.incomplete ? "some" : "all",
    open: input.open,
  });
}

/**
 * Charges are checked per order, not per fill: a practice order filled in parts records them on its first part only.
 * A fill at price zero has no turnover, so it needs none.
 */
function coverageOf(fills: { order: string; price: number; charges: number | null }[]): Coverage {
  const orders = new Map<string, boolean>();
  for (const fill of fills) {
    const known = (fill.charges != null && fill.charges > 0) || fill.price === 0;
    orders.set(fill.order, known || (orders.get(fill.order) ?? false));
  }
  const known = [...orders.values()].filter(Boolean).length;
  if (known === 0) return "none";
  return known === orders.size ? "all" : "some";
}

/** One journal v3 trade. */
export function fromJournalTrade(trade: Pick<JournalTrade, "environment" | "status" | "pnl" | "legs">): NetResultFacts {
  const { gross, charges, net } = trade.pnl;
  const fills = trade.legs.flatMap((leg) => leg.fills).map((fill) => ({ order: fill.order_id, price: fill.price, charges: fill.charges }));
  const paper = trade.environment === "paper";
  return build({
    gross,
    charges,
    net,
    basis: paper ? "estimated" : "recorded",
    source: paper ? SOURCES.practice : SOURCES.journal,
    coverage: fills.length > 0 ? coverageOf(fills) : charges != null && charges > 0 ? "all" : "none",
    open: trade.status === "open" || trade.status === "unreconciled",
  });
}

/** The day's totals, which the server takes over closed trades only. */
export function fromDay(environment: JournalEnvironment, day: Pick<JournalDay, "summary" | "trades">): NetResultFacts {
  const closed = day.trades.filter((trade) => trade.status === "closed" && trade.pnl.net != null);
  const facts = closed.map(fromJournalTrade);
  const totals = { environment, gross: day.summary.gross, charges: day.summary.charges, net: day.summary.net, trades: day.summary.closed };
  if (facts.length > 0 && facts.every((item) => item.basis === "unknown")) return fromTotals({ ...totals, charges: null });
  return fromTotals({ ...totals, incomplete: facts.some((item) => item.basis === "unknown" || item.incomplete) });
}

const ITEMS = [
  ["brokerage", "Brokerage"],
  ["exchange_txn_charge", "Exchange charges"],
  ["stt", "STT"],
  ["stamp_duty", "Stamp duty"],
  ["sebi_charge", "SEBI"],
  ["gst", "GST"],
] as const;

/** A closed journal v2 trade, whose fills say where each charge came from. */
export function fromEpisode(
  environment: string,
  outcome: Pick<EpisodeOutcome, "gross_pnl" | "net_pnl" | "total_charges">,
  fills: JournalV2ExecutionFillView[],
): NetResultFacts {
  const paper = environment === "paper";
  const rows = fills.map((fill, index) => ({
    fill,
    order: fill.order_id ?? `fill-${index}`,
    price: Number(fill.price),
    charges: (num(fill.fees_amount) ?? 0) + (num(fill.taxes_amount) ?? 0),
  }));
  const charged = rows.filter((row) => row.charges > 0);
  const statuses = new Set(charged.map((row) => row.fill.charges_status));
  const kinds = new Set<ChargesBasis>(
    [...statuses].map((status) => (status === "reconciled" ? "actual" : status === "estimated" || status === "broker_quoted" ? "estimated" : "recorded")),
  );

  let basis: ChargesBasis = "recorded";
  let source = SOURCES.journal;
  if (paper) {
    basis = "estimated";
    source = SOURCES.practice;
  } else if (kinds.size === 1 && kinds.has("actual")) {
    basis = "actual";
    source = SOURCES.actual;
  } else if (kinds.size === 1 && kinds.has("estimated")) {
    basis = "estimated";
    source = statuses.size === 1 && statuses.has("broker_quoted") ? SOURCES.quoted : SOURCES.estimated;
  } else if (kinds.size === 2 && kinds.has("actual") && kinds.has("estimated")) {
    basis = "mixed";
    source = SOURCES.mixed;
  }

  const total = num(outcome.total_charges);
  const facts = build({
    gross: num(outcome.gross_pnl),
    charges: total,
    net: num(outcome.net_pnl),
    basis,
    source,
    coverage: rows.length > 0 ? coverageOf(rows) : total != null && total > 0 ? "all" : "none",
  });
  if (paper || facts.basis === "unknown") return facts; // A practice estimate is one combined amount.

  const items = ITEMS.map(([key, label]) => ({ label, amount: rows.reduce((sum, row) => sum + (num(row.fill[key]) ?? 0), 0) })).filter(
    (item) => item.amount > 0,
  );
  // The live projector stores the whole order's estimate on every part of it.
  const repeated = charged.some(
    (row) =>
      row.fill.charges_status !== "reconciled" &&
      charged.some((other) => other !== row && other.order === row.order && other.charges === row.charges),
  );
  return {
    ...facts,
    items,
    warning: repeated ? "An order filled in parts may repeat the whole order's estimate on each part, so charges may be too high." : undefined,
  };
}

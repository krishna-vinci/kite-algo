"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import { RealMoneyConfirm } from "@/features/options/components/real-money-confirm";
import { Segmented } from "@/features/market/components/segmented";
import type { PayoffLeg } from "@/features/options/lib/payoff";
import { PRACTICE, REAL_MONEY, type Money } from "@/features/options/lib/ready-made";
import { rupees } from "@/lib/format";
import type { TradeTag } from "@/lib/options/types";

type Props = Readonly<{
  legs: PayoffLeg[];
  maxLoss: number | null;
  maxLossKnown: boolean;
  tag: TradeTag | null;
  onTag: (tag: TradeTag) => void;
  money: Money;
  onMoney: (money: Money) => void;
  amount: string;
  onAmount: (value: string) => void;
  /** Why Trade is off, or null. */
  problem: string | null;
  realUnavailable: string | null;
  confirming: boolean;
  onTrade: () => void;
  onConfirm: () => void;
  onBack: () => void;
  busy: boolean;
  failure: string | null;
  /** The premium of every leg: the least the trade must be given. */
  need: number | null;
  sent: { strategyId: string; real: boolean; startedNow: boolean } | null;
  practiceFunds: string | null;
  /** Strategy and setup pickers, shown above the money. */
  launch?: ReactNode;
}>;

/** Practice or real money, the plan or intuition tag, the most that can be lost in big type, and the button. */
export function TradePanel(p: Props) {
  const real = p.money === REAL_MONEY;
  if (p.sent) {
    return (
      <div role="status" className="flex flex-col gap-1.5 rounded-lg border p-3">
        <p className="text-[15px] font-semibold">
          {p.sent.real ? (p.sent.startedNow ? "Sent. Approve it in Approvals." : "Queued. Approve it in Approvals.") : p.sent.startedNow ? "Started on practice" : "Queued for practice"}
        </p>
        <p className="text-[13px] text-muted-foreground">
          {p.sent.real
            ? p.sent.startedNow
              ? "It enters only after you approve it. It also shows in the deck below."
              : "It enters when the market opens, after you approve."
            : p.sent.startedNow
              ? "It runs on practice money and shows in the deck below."
              : "It enters when the market opens."}
        </p>
        <div className="flex gap-4 text-[13px]">
          {p.sent.real ? (
            <Link href="/strategies/approvals" className="underline underline-offset-4">
              Open Approvals
            </Link>
          ) : null}
          <Link href={`/strategies/${encodeURIComponent(p.sent.strategyId)}`} className="underline underline-offset-4">
            Open the setup
          </Link>
        </div>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-2 lg:sticky lg:bottom-0 lg:z-10 lg:-mx-4 lg:border-t lg:bg-background lg:px-4 lg:py-2.5">
      {p.launch}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Segmented
          label="Money"
          value={p.money}
          onChange={(value) => p.onMoney(value as Money)}
          options={[
            { value: PRACTICE, label: "Practice" },
            { value: REAL_MONEY, label: "Real money" },
          ]}
        />
        <Segmented
          label="Why this trade"
          value={p.tag ?? ("" as TradeTag)}
          onChange={p.onTag}
          options={[
            { value: "plan", label: "Plan" },
            { value: "intuition", label: "Intuition" },
          ]}
        />
        <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
          {real ? "Real money ₹" : "Practice money ₹"}
          <input
            aria-label={real ? "Real money for it" : "Practice money for it"}
            inputMode="decimal"
            value={p.amount}
            onChange={(event) => p.onAmount(event.target.value)}
            className="h-7 w-24 rounded-md border bg-transparent px-2 text-[13px] text-foreground tabular-nums"
          />
        </label>
      </div>
      {p.need != null ? (
        <p className="text-xs text-muted-foreground" data-testid="money-need">
          Needs at least {rupees(Math.ceil(p.need), 0)} (the premium of every leg).
        </p>
      ) : null}
      {p.realUnavailable ? <p className="text-xs text-muted-foreground">{p.realUnavailable}</p> : null}
      {!real && p.practiceFunds ? <p className="text-xs text-muted-foreground">{p.practiceFunds}</p> : null}
      <div className="flex flex-wrap items-end justify-between gap-x-4 gap-y-2">
        <div>
          <p className="text-[11px] text-muted-foreground">Most you can lose</p>
          <p className="text-2xl leading-tight font-semibold text-loss tabular-nums" data-testid="trade-max-loss">
            {!p.maxLossKnown ? "–" : p.maxLoss === null ? "No limit" : rupees(Math.abs(p.maxLoss), 0)}
          </p>
        </div>
        {real && p.confirming ? null : (
          <button
            type="button"
            onClick={p.onTrade}
            disabled={p.problem !== null || p.busy}
            className="h-9 rounded-md bg-primary px-4 text-[14px] font-semibold text-primary-foreground disabled:opacity-40"
          >
            {p.busy ? "Starting" : real ? "Review and trade with real money" : "Trade on practice"}
          </button>
        )}
      </div>
      {real && p.confirming ? <RealMoneyConfirm legs={p.legs} maxLoss={p.maxLoss} busy={p.busy} onBack={p.onBack} onConfirm={p.onConfirm} /> : null}
      <p className="text-xs text-muted-foreground">One trade, closes by its exit rules.</p>
      {p.problem ? <p className="text-xs text-muted-foreground">{p.problem}</p> : null}
      {p.failure ? (
        <p role="alert" className="text-xs text-loss">
          {p.failure}
        </p>
      ) : null}
    </div>
  );
}

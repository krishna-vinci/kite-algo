"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Empty, LoadingRows, PageHeader, Section, Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  DEFAULT_STRUCTURE,
  PRACTICE,
  REAL_MONEY,
  STRUCTURES,
  fetchPracticeFunds,
  isLiveStructure,
  isNakedShort,
  realMoneyUnavailable,
  startOnPractice,
  startOnRealMoney,
  usesDistance,
  usesWings,
  type Money,
  type Started,
} from "@/features/options/lib/ready-made";
import { useHostedOptions } from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { OPTIONS_READY_MADE } from "@/features/strategies/lib/examples";
import { price, rupees, units } from "@/lib/format";
import { previewReadyMade } from "@/lib/options/api";
import { OPTION_UNDERLYINGS, type OptionUnderlying, type ReadyMadeParams, type ReadyMadePreview } from "@/lib/options/types";
import { inMarketHours, pollEvery } from "@/lib/owner/market";
import { cn } from "@/lib/utils";

const EXPIRIES = [
  { id: "nearest", name: "Nearest" },
  { id: "next_week", name: "Next week" },
  { id: "current_month", name: "This month" },
  { id: "next_month", name: "Next month" },
];

type Draft = {
  structure: string;
  underlying: OptionUnderlying;
  expiry: string;
  distance: string;
  wings: string;
  lots: string;
  stop: string;
  target: string;
};

const FIRST: Draft = {
  structure: DEFAULT_STRUCTURE,
  underlying: "NIFTY",
  expiry: "nearest",
  distance: "4",
  wings: "2",
  lots: "1",
  stop: "",
  target: "",
};

const whole = (value: string, least: number) => /^\d+$/.test(value.trim()) && Number(value) >= least;
const money = (value: string) => value.trim() === "" || Number(value) > 0;

/** The values to send, or the first thing to correct. */
export function readDraft(draft: Draft, mode: Money = PRACTICE): { params: ReadyMadeParams } | { problem: string } {
  if (mode === REAL_MONEY) {
    if (!isLiveStructure(draft.structure)) return { problem: "Real money takes hedged trades only." };
    if (draft.lots.trim() !== "1") return { problem: "Real money starts with exactly 1 lot." };
  }
  const distance = usesDistance(draft.structure);
  const least = draft.structure.endsWith("strangle") || draft.structure === "iron_condor" ? 1 : 0;
  if (!whole(draft.lots, 1)) return { problem: "Lots must be 1 or more." };
  if (distance && !whole(draft.distance, least)) return { problem: `Strikes away must be ${least} or more.` };
  if (usesWings(draft.structure) && !whole(draft.wings, 1)) return { problem: "The gap must be 1 strike or more." };
  if (!money(draft.stop)) return { problem: "The stop-loss must be more than zero." };
  if (!money(draft.target)) return { problem: "The target must be more than zero." };
  return {
    params: {
      structure: draft.structure,
      underlying: draft.underlying,
      expiry: draft.expiry,
      lots: Number(draft.lots),
      ...(distance ? { distance_strikes: Number(draft.distance) } : {}),
      ...(usesWings(draft.structure) ? { wing_width: Number(draft.wings) } : {}),
      ...(draft.stop.trim() ? { stop_inr: Number(draft.stop) } : {}),
      ...(draft.target.trim() ? { target_inr: Number(draft.target) } : {}),
    },
  };
}

function useSettled<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(value), ms);
    return () => window.clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

function Fact({ label, children, className }: Readonly<{ label: string; children: React.ReactNode; className?: string }>) {
  return (
    <div>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className={cn("font-medium", className)}>{children}</dd>
    </div>
  );
}

function day(value: string): string {
  return new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }).format(
    new Date(value),
  );
}

function Preview({ preview, target }: Readonly<{ preview: ReadyMadePreview; target: boolean }>) {
  const stop = preview.rules.find((rule) => rule.key === "stop_loss");
  const goal = preview.rules.find((rule) => rule.key === "profit_target");
  const { net_premium: premium, net_greeks: greeks } = preview;
  return (
    <div className="flex flex-col gap-5">
      <Surface>
        <ul className="divide-y">
          {preview.legs.map((leg) => (
            <li key={`${leg.symbol}:${leg.side}`} className="flex justify-between gap-4 px-4 py-2.5">
              <span>
                <span className={cn("font-medium", leg.side === "BUY" ? "text-gain" : "text-loss")}>
                  {leg.side === "BUY" ? "Buy" : "Sell"}
                </span>{" "}
                {units(leg.quantity)} {leg.strike.toLocaleString("en-IN")} {leg.option_type === "CE" ? "call" : "put"}
              </span>
              <span>{price(leg.price)}</span>
            </li>
          ))}
        </ul>
      </Surface>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-3">
        <Fact label="Expiry">{day(preview.expiry)}</Fact>
        <Fact label={premium.type === "credit" ? "You receive" : "You pay"}>{rupees(premium.amount_inr, 0)}</Fact>
        <Fact label="Most you can make" className="text-gain">
          {preview.max_profit_inr === null ? "No limit" : rupees(preview.max_profit_inr, 0)}
        </Fact>
        <Fact label="Most you can lose" className="text-loss">
          {preview.max_loss_inr === null ? "No limit" : rupees(preview.max_loss_inr, 0)}
        </Fact>
        <Fact label="Closes at a loss of">{stop ? rupees(Math.abs(stop.threshold), 0) : "Not set"}</Fact>
        <Fact label="Closes at a profit of">{goal && target ? rupees(goal.threshold, 0) : "Not set"}</Fact>
        <Fact label="No profit, no loss at">
          {preview.breakevens.map((value) => Math.round(value).toLocaleString("en-IN")).join(", ") || "Never"}
        </Fact>
        <Fact label="Delta, gamma, theta, vega">
          {[greeks.delta, greeks.gamma, greeks.theta, greeks.vega].map((value) => value.toFixed(1)).join(", ")}
        </Fact>
      </dl>
      <ul className="flex flex-col gap-1 text-muted-foreground">
        {preview.warnings.map((warning) => (
          <li key={warning}>{warning}</li>
        ))}
      </ul>
    </div>
  );
}

function Confirm({
  preview,
  busy,
  onBack,
  onConfirm,
}: Readonly<{ preview: ReadyMadePreview; busy: boolean; onBack: () => void; onConfirm: () => void }>) {
  return (
    <div role="alertdialog" aria-label="Confirm real money" className="flex flex-col gap-4 rounded-lg border border-loss/50 p-4">
      <p className="font-medium text-loss">Real money. Each entry waits for your approval.</p>
      <ul className="divide-y">
        {preview.legs.map((leg) => (
          <li key={`${leg.symbol}:${leg.side}`} className="flex justify-between gap-4 py-2">
            <span>
              {leg.side === "BUY" ? "Buy" : "Sell"} {units(leg.quantity)} {leg.strike.toLocaleString("en-IN")}{" "}
              {leg.option_type === "CE" ? "call" : "put"}
            </span>
            <span>{price(leg.price)}</span>
          </li>
        ))}
      </ul>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-3">
        <Fact label="Most you can lose" className="text-loss">
          {preview.max_loss_inr === null ? "No limit" : rupees(preview.max_loss_inr, 0)}
        </Fact>
        <Fact label="Margin">Kite works it out when the entry is ready. With real money you see it on the approval before you approve.</Fact>
      </dl>
      <div className="flex flex-col gap-2 sm:flex-row">
        <Button onClick={onConfirm} disabled={busy} className="sm:flex-1">
          {busy ? "Starting" : "Confirm, real money"}
        </Button>
        <Button variant="outline" onClick={onBack} disabled={busy} className="sm:flex-1">
          Back
        </Button>
      </div>
    </div>
  );
}

export function ReadyMadePage() {
  const router = useRouter();
  const options = useHostedOptions();
  const [draft, setDraft] = useState<Draft>(FIRST);
  const [practiceMoney, setPracticeMoney] = useState("200000");
  const [mode, setMode] = useState<Money>(PRACTICE);
  const [realMoney, setRealMoney] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [started, setStarted] = useState<Started | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const settled = useSettled(draft, 400);
  const real = mode === REAL_MONEY;
  const read = readDraft(settled, mode);
  const params = "params" in read ? read.params : null;
  const preview = useQuery({
    queryKey: ["options", "ready-made", params],
    queryFn: ({ signal }) => previewReadyMade(params as ReadyMadeParams, signal),
    enabled: params !== null,
    refetchInterval: pollEvery(5_000, 60_000),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const current = settled === draft && preview.data && !preview.isPlaceholderData && !preview.isError;
  const scope = options.data?.account_scopes.find((item) => item.toLowerCase().includes("paper"));
  const funds = useQuery({
    queryKey: ["options", "practice-funds", scope],
    queryFn: ({ signal }) => fetchPracticeFunds(scope as string, signal),
    enabled: !real && Boolean(scope),
    retry: false,
  });
  const realUnavailable = realMoneyUnavailable(options.data);
  const amount = real ? realMoney : practiceMoney;
  const structure = STRUCTURES.find((item) => item.id === draft.structure) ?? STRUCTURES[0];
  const open = inMarketHours(new Date());

  const set = (key: keyof Draft) => (value: string) => {
    setConfirming(false);
    setDraft((now) => ({ ...now, [key]: value }));
  };

  function pick(next: Money) {
    if (next === mode) return;
    setConfirming(false);
    setMode(next);
    // Real money: one lot of a hedged trade.
    if (next === REAL_MONEY) {
      setDraft((now) => ({
        ...now,
        lots: "1",
        structure: isLiveStructure(now.structure) ? now.structure : DEFAULT_STRUCTURE,
      }));
    }
  }

  async function start() {
    if (!params || !preview.data || (real ? realUnavailable !== null : !scope)) return;
    setBusy(true);
    setFailure(null);
    try {
      const begin = real ? startOnRealMoney : startOnPractice;
      const id = await begin({
        name: `${params.underlying} ${structure.name.toLowerCase()}, ${day(preview.data.expiry)}`,
        params,
        preview: preview.data,
        moneyInr: Number(amount),
        accountScope: scope ?? "",
        marketOpen: open,
        started,
        onStep: setStarted,
      });
      toast.success(
        real
          ? `Saved. It checks at ${OPTIONS_READY_MADE.atTime} each market day. Each entry waits for your approval.`
          : open
            ? "Started on practice."
            : `Saved. It starts at ${OPTIONS_READY_MADE.atTime} on the next market day.`,
      );
      router.push(`/strategies/${id}`);
    } catch (error) {
      setFailure(hostedErrorMessage(error));
    } finally {
      setBusy(false);
      setConfirming(false);
    }
  }

  const field = (key: "distance" | "wings" | "lots" | "stop" | "target", label: string, hint?: string) => (
    <div className="grid gap-1.5">
      <Label htmlFor={`ready-${key}`}>{label}</Label>
      <Input
        id={`ready-${key}`}
        inputMode="decimal"
        value={draft[key]}
        disabled={real && key === "lots"}
        placeholder={hint}
        onChange={(event) => set(key)(event.target.value)}
      />
    </div>
  );

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Ready-made options"
        description={`Choose a trade. The app picks the strikes and closes it at your stop-loss. ${
          real ? "Real money." : "Practice money only."
        }`}
      />
      <div className="grid items-start gap-8 xl:grid-cols-2">
        <div className="flex flex-col gap-5">
          <div className="grid gap-2">
            <div role="radiogroup" aria-label="Money" className="grid grid-cols-2 gap-2">
              {(
                [
                  [PRACTICE, "Practice money"],
                  [REAL_MONEY, "Real money"],
                ] as const
              ).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  role="radio"
                  aria-checked={mode === id}
                  disabled={id === REAL_MONEY && realUnavailable !== null}
                  onClick={() => pick(id)}
                  className={cn(
                    "rounded-lg border px-4 py-3 text-left font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50",
                    mode === id ? "border-primary/60 bg-secondary" : "bg-card hover:bg-secondary/60",
                  )}
                >
                  {label}
                </button>
              ))}
            </div>
            {realUnavailable ? <p className="text-muted-foreground">{realUnavailable}</p> : null}
          </div>
          <div role="radiogroup" aria-label="Trade" className="grid gap-2 sm:grid-cols-2">
            {STRUCTURES.filter((item) => !real || isLiveStructure(item.id)).map((item) => (
              <button
                key={item.id}
                type="button"
                role="radio"
                aria-checked={item.id === draft.structure}
                onClick={() => set("structure")(item.id)}
                className={cn(
                  "rounded-lg border px-4 py-3 text-left transition-colors",
                  item.id === draft.structure ? "border-primary/60 bg-secondary" : "bg-card hover:bg-secondary/60",
                )}
              >
                <span className="block font-medium">{item.name}</span>
                <span className="block text-muted-foreground">{item.view}</span>
              </button>
            ))}
          </div>
          {isNakedShort(draft.structure) ? (
            <p role="alert" className="rounded-lg border border-loss/50 px-4 py-3 text-loss">
              Nothing caps the loss on this trade. A sharp move can lose far more than you receive. Pick a hedged trade
              such as the iron condor unless you want that risk.
            </p>
          ) : null}
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="grid gap-1.5">
              <Label htmlFor="ready-underlying">Index</Label>
              <Select value={draft.underlying} onValueChange={set("underlying")}>
                <SelectTrigger id="ready-underlying" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {OPTION_UNDERLYINGS.map((item) => (
                    <SelectItem key={item} value={item}>
                      {item}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="ready-expiry">Expiry</Label>
              <Select value={draft.expiry} onValueChange={set("expiry")}>
                <SelectTrigger id="ready-expiry" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {EXPIRIES.map((item) => (
                    <SelectItem key={item.id} value={item.id}>
                      {item.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            {usesDistance(draft.structure) ? field("distance", "Strikes away from today's price") : null}
            {usesWings(draft.structure) ? field("wings", "Gap to the second option, in strikes") : null}
            {field("lots", real ? "Lots (real money starts with 1)" : "Lots")}
            {field("stop", "Stop-loss (₹)", "The app suggests one")}
            {field("target", "Target (₹, optional)")}
            <div className="grid gap-1.5">
              <Label htmlFor="ready-money">{real ? "Real money for it (₹)" : "Practice money for it (₹)"}</Label>
              <Input
                id="ready-money"
                inputMode="decimal"
                value={amount}
                onChange={(event) => (real ? setRealMoney : setPracticeMoney)(event.target.value)}
              />
              {!real && funds.data ? (
                <p className="text-muted-foreground">
                  Practice account: {rupees(funds.data.available_funds, 0)} available, {rupees(funds.data.blocked_funds, 0)} in use
                </p>
              ) : null}
            </div>
          </div>
        </div>
        <Section title={structure.name} className="xl:sticky xl:top-16">
          {"problem" in read ? (
            <p className="text-loss">{read.problem}</p>
          ) : preview.isError ? (
            <Surface>
              <Empty title="No preview right now">{hostedErrorMessage(preview.error)}</Empty>
            </Surface>
          ) : preview.data ? (
            <div className={cn(!current && "opacity-60")}>
              <Preview preview={preview.data} target={draft.target.trim() !== ""} />
            </div>
          ) : (
            <Surface>
              <LoadingRows rows={4} />
            </Surface>
          )}
          <div className="mt-5 flex flex-col gap-2">
            {real && confirming && preview.data ? (
              <Confirm preview={preview.data} busy={busy} onBack={() => setConfirming(false)} onConfirm={() => void start()} />
            ) : real ? (
              <Button
                onClick={() => setConfirming(true)}
                disabled={!current || busy || realUnavailable !== null || !(Number(amount) > 0)}
              >
                Review and start with real money
              </Button>
            ) : (
              <Button onClick={() => void start()} disabled={!current || busy || !scope || !(Number(amount) > 0)}>
                {busy ? "Starting" : "Start on practice"}
              </Button>
            )}
            <p className="text-muted-foreground">
              {real
                ? `One trade per expiry. It checks each market day at ${OPTIONS_READY_MADE.atTime}, and each entry waits for your approval. It does not enter now.`
                : `One trade per expiry. It runs each market day at ${OPTIONS_READY_MADE.atTime} and closes one trading day before expiry if the stop-loss or target has not closed it.`}
            </p>
            {failure ? (
              <p role="alert" className="text-loss">
                {failure}
              </p>
            ) : null}
          </div>
        </Section>
      </div>
    </div>
  );
}

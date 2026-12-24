"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";

import { Panel } from "@/features/market/components/panel";
import { Sized } from "@/features/options/components/sized";
import { ExitsPanel } from "@/features/options/components/exits-panel";
import { LegsEditor } from "@/features/options/components/legs-editor";
import { PayoffSvg, type IndexLevel } from "@/features/options/components/payoff-svg";
import { StrategyPicker } from "@/features/options/components/strategy-picker";
import { SummaryRow } from "@/features/options/components/summary-row";
import { TradePanel } from "@/features/options/components/trade-panel";
import { useBuilderPreview, useLegChains, useReadyMadeStructures } from "@/features/options/hooks/use-options-queries";
import { legsFromPreview, repriceLegs, strikesOf } from "@/features/options/lib/builder-legs";
import { draftFromDefaults, readExits, type ExitsDraft } from "@/features/options/lib/exits";
import { sigmaPoints, yearsToExpiry } from "@/features/options/lib/black-scholes";
import { computePayoffProfile, type PayoffLeg } from "@/features/options/lib/payoff";
import { buildPayoffView, netPremium } from "@/features/options/lib/payoff-view";
import { LaunchPicker } from "@/features/options/components/launch-picker";
import { useLaunchIdea } from "@/features/ideas/hooks/use-ideas";
import { launchBody, launchProblem, type LaunchChoice } from "@/features/options/lib/launch";
import { LIVE_SCOPE, PRACTICE, REAL_MONEY, fetchPracticeFunds, isLiveStructure, realMoneyUnavailable, setPracticeMoney, type Money } from "@/features/options/lib/ready-made";
import { newIdempotencyKey } from "@/features/strategies/lib/format";
import { detectStructure, metaOf, structureList } from "@/features/options/lib/structures";
import { marginView, popPercent, rewardRisk } from "@/features/options/lib/summary";
import { buildParams, premiumNeeded, suggestedMoney, tileParams, tradeProblem } from "@/features/options/lib/trade";
import { useHostedOptions } from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { previewErrorMessage } from "@/features/options/lib/preview-error";
import { inMarketHours } from "@/lib/owner/market";
import { ownerKeys } from "@/lib/owner/queries";
import { rupees } from "@/lib/format";
import { previewReadyMade } from "@/lib/options/api";
import type { OptionUnderlying, TradeTag } from "@/lib/options/types";
import { cn } from "@/lib/utils";

function useSettled<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(value), ms);
    return () => window.clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

type BuilderProps = Readonly<{
  legs: PayoffLeg[];
  setLegs: (legs: PayoffLeg[]) => void;
  underlying: OptionUnderlying;
  /** The expiry the chain on screen shows. New tiles fill from it. */
  pageExpiry: string | null;
  expiries: string[];
  /** Strikes of the chain on screen, for legs whose own chain has not loaded. */
  pageStrikes: number[];
  lotSize: number | null;
  spot: number | null;
  atmIv: number | null;
  now: Date | null;
  /** Wide screens: payoff and exits side by side. */
  split?: boolean;
  className?: string;
}>;

/** The builder: pick a ready-made strategy or build legs from the chain, set the exits, read the summary, trade. */
export function BuilderPanel({ legs, setLegs, underlying, pageExpiry, expiries, pageStrikes, lotSize, spot, atmIv, now, split = false, className }: BuilderProps) {
  const queryClient = useQueryClient();
  const options = useHostedOptions();
  const structuresQuery = useReadyMadeStructures();
  const tiles = useMemo(() => structureList(structuresQuery.data), [structuresQuery.data]);

  // Each leg is priced from its own expiry's chain.
  const legExpiries = useMemo(() => [...new Set(legs.map((l) => l.expiry).filter((e): e is string => Boolean(e)))].sort(), [legs]);
  const chains = useLegChains(underlying, legExpiries);
  const { legs: priced, missing } = useMemo(() => repriceLegs(legs, chains), [legs, chains]);
  const strikesFor = (expiry: string | undefined) => {
    const own = strikesOf(expiry ? chains.get(expiry) : undefined);
    return own.length > 0 ? own : pageStrikes;
  };

  const detected = detectStructure(priced);
  const structure = detected.structure;
  const meta = metaOf(structure);

  // Exits: the server's suggestion until the owner edits one; then theirs, for this structure.
  const seedKey = `${structure ?? "custom"}|${underlying}`;
  const [userExits, setUserExits] = useState<{ key: string; draft: ExitsDraft } | null>(null);
  const touched = userExits?.key === seedKey;
  const [tag, setTag] = useState<TradeTag | null>(null);
  const [money, setMoney] = useState<Money>(PRACTICE);
  const [practiceMoney, setPracticeMoneyText] = useState("200000");
  // Real money starts from what the trade needs; null until the owner types their own amount.
  const [realTyped, setRealTyped] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [choice, setChoice] = useState<LaunchChoice>({ ideaId: null, newName: "", setupId: null, setupLabel: "" });
  const launchKey = useRef<{ sig: string; key: string } | null>(null);
  const launch = useLaunchIdea();
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [sent, setSent] = useState<{ strategyId: string; real: boolean; startedNow: boolean } | null>(null);
  const [filling, setFilling] = useState<string | null>(null);
  const [fillError, setFillError] = useState<string | null>(null);

  const fallbackExpiry = pageExpiry ?? expiries[0] ?? "";
  const ready = structure !== null && priced.length > 0 && missing.size === 0 && priced.every((l) => l.expiry);

  // The server's read of what is on screen. Exits are sent only once the owner has edited them, so a suggestion never chases the market.
  const sentDraft = useSettled(touched ? userExits!.draft : null, 400);
  const first = readExits(sentDraft ?? draftFromDefaults(undefined), meta?.family, spot);
  const sentExits = sentDraft && "exits" in first ? first.exits : undefined;
  const previewParams = useMemo(
    () => (ready && structure ? buildParams({ structure, underlying, legs: priced, fallbackExpiry, exits: sentExits }) : null),
    [ready, structure, underlying, priced, fallbackExpiry, sentExits],
  );
  const preview = useBuilderPreview(previewParams);
  const serverView = preview.data;
  const family = serverView?.family ?? meta?.family;
  const bias = serverView?.bias ?? meta?.bias;

  const draft = touched ? userExits!.draft : draftFromDefaults(serverView?.defaults);
  const read = readExits(draft, family, spot);
  const exitsProblem = "problem" in read ? read.problem : null;

  // What the legs come to, worked out here so it moves as you edit; the server adds margin, chance of profit and the rules.
  const profile = useMemo(() => computePayoffProfile(priced), [priced]);
  const credit = netPremium(priced);
  const lead = priced[0];
  const years = lead?.expiry && now ? yearsToExpiry(legExpiries[0] ?? lead.expiry, now) : 0;
  const sigma = spot != null && atmIv != null ? sigmaPoints(spot, atmIv, years) : null;
  const levels: IndexLevel[] = [
    ...(Number.isFinite(Number(draft.indexLower)) && draft.indexLower.trim() ? [{ x: Number(draft.indexLower), label: "Lower" }] : []),
    ...(Number.isFinite(Number(draft.indexUpper)) && draft.indexUpper.trim() ? [{ x: Number(draft.indexUpper), label: "Upper" }] : []),
  ].filter(() => family !== "long_vol");
  const view = useMemo(
    () => buildPayoffView(priced, { spot, sigma, years, fallbackVol: atmIv ?? 0.15, include: levels.map((l) => l.x) }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [priced, spot, sigma, years, atmIv, draft.indexLower, draft.indexUpper, family],
  );
  const margin = marginView(serverView?.margin);

  const scope = options.data?.account_scopes.find((item) => item.toLowerCase().includes("paper"));
  const funds = useQuery({
    queryKey: ["options", "practice-funds", scope],
    queryFn: ({ signal }) => fetchPracticeFunds(scope as string, signal),
    enabled: money === PRACTICE && Boolean(scope),
    retry: false,
  });
  const realUnavailable = realMoneyUnavailable(options.data);
  const need = premiumNeeded(priced);
  const amountText = money === REAL_MONEY ? (realTyped ?? (need != null ? String(suggestedMoney(need)) : "")) : practiceMoney;
  const fresh = Boolean(serverView) && !preview.isPlaceholderData && !preview.isError;
  const problem = tradeProblem({
    money,
    structure,
    tag,
    legs: priced,
    exitsProblem,
    previewReady: fresh,
    amount: Number(amountText),
    need,
    options: options.data,
    practiceScope: scope,
  });

  async function fill(id: string) {
    setFilling(id);
    setFillError(null);
    try {
      const result = await previewReadyMade(tileParams(id, underlying, pageExpiry ?? "nearest", 1));
      setLegs(legsFromPreview(result, () => lotSize ?? 1));
      setUserExits(null);
      setConfirming(false);
      setSent(null);
    } catch (error) {
      setFillError(previewErrorMessage(error));
    } finally {
      setFilling(null);
    }
  }

  function edit(next: ExitsDraft) {
    setConfirming(false);
    setUserExits({ key: seedKey, draft: next });
  }

  function changeLegs(next: PayoffLeg[]) {
    setConfirming(false);
    setSent(null);
    setLegs(next);
  }

  async function trade() {
    if (problem !== null || !structure || !("exits" in read)) return;
    const real = money === REAL_MONEY;
    const params = buildParams({ structure, underlying, legs: priced, fallbackExpiry, exits: read.exits, tag });
    const open = inMarketHours(new Date());
    setBusy(true);
    setFailure(null);
    try {
      if (real && (params.lots !== 1 || !isLiveStructure(params.structure))) throw new Error("Real money takes one lot of a hedged trade.");
      const account = real ? LIVE_SCOPE : (scope ?? "");
      // The paper engine checks the paper account's own cash, so the number typed has to land there.
      if (!real) await setPracticeMoney(account, Number(amountText));
      const context = { money, accountScope: account, params };
      const sig = JSON.stringify([context, choice, amountText]);
      if (launchKey.current?.sig !== sig) launchKey.current = { sig, key: newIdempotencyKey("launch") };
      const result = await launch.mutateAsync(launchBody(context, choice, Number(amountText), launchKey.current.key));
      setSent({ strategyId: result.setup_id, real, startedNow: open });
      void queryClient.invalidateQueries({ queryKey: ownerKeys.strategies });
      void queryClient.invalidateQueries({ queryKey: ["strategies"] });
    } catch (error) {
      setFailure(previewErrorMessage(error));
    } finally {
      setBusy(false);
      setConfirming(false);
    }
  }

  const launchParams = ready && structure && "exits" in read ? buildParams({ structure, underlying, legs: priced, fallbackExpiry, exits: read.exits, tag }) : null;
  const launchSig = launchParams ? JSON.stringify([money, scope, launchParams]) : "";
  const liveContext = useMemo(
    () => (launchParams ? { money, accountScope: money === REAL_MONEY ? LIVE_SCOPE : (scope ?? ""), params: launchParams } : null),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [launchSig],
  );
  const launchContext = useSettled(liveContext, 400);
  const launchProblemText = problem ?? launchProblem(choice);

  const exits = (
    <ExitsPanel
      family={family}
      bias={bias}
      draft={draft}
      onChange={edit}
      rules={serverView?.rules}
      spot={spot}
      underlying={underlying}
      premiumInr={priced.length > 0 ? Math.abs(credit) : null}
      maxProfitInr={profile.maxProfit}
      singleLong={priced.length === 1 && lead?.side === "BUY"}
      problem={exitsProblem}
      suggested={!touched}
      onReset={() => setUserExits(null)}
    />
  );
  const chart = view ? (
    <Sized initial={{ w: 420, h: split ? 300 : 210 }} height={split ? 300 : 210} className="overflow-hidden">
      {({ w, h }) => <PayoffSvg view={view} spot={spot} breakevens={profile.breakevens} levels={levels} width={w} height={h} />}
    </Sized>
  ) : null;

  return (
    <Panel
      title="Builder"
      label="Builder and payoff"
      className={className}
      actions={
        legs.length > 0 ? (
          <button
            type="button"
            onClick={() => {
              changeLegs([]);
              setUserExits(null);
            }}
            className="ml-auto h-7 rounded-md px-2 text-[13px] text-muted-foreground hover:bg-secondary hover:text-foreground"
          >
            Clear
          </button>
        ) : null
      }
    >
      <div className="flex min-h-0 flex-col gap-3.5">
        <StrategyPicker structures={tiles} active={structure} busy={filling} onPick={(id) => void fill(id)} />
        {fillError ? (
          <p role="alert" className="text-xs text-loss">
            {fillError}
          </p>
        ) : null}
        <LegsEditor legs={priced} onChange={changeLegs} expiries={expiries} strikesFor={strikesFor} missing={missing} />
        {preview.isError ? (
          <p role="alert" className="text-xs text-loss">
            {previewErrorMessage(preview.error)}
          </p>
        ) : null}
        {priced.length > 0 ? (
          <>
            <SummaryRow
              maxProfit={profile.maxProfit}
              maxLoss={profile.maxLoss}
              breakevens={profile.breakevens}
              pop={popPercent(serverView?.pop)}
              rewardRisk={rewardRisk(profile.maxProfit, profile.maxLoss)}
              netPremium={credit}
              margin={margin}
              greeks={profile.netGreeks}
            />
            <div className={cn("grid gap-x-5 gap-y-3.5", split && "grid-cols-2")}>
              <div className="flex min-w-0 flex-col gap-1.5">
                {chart}
                <p className="text-xs text-muted-foreground">
                  Solid: at expiry. Dashed: today, estimated from each leg&apos;s volatility. Shaded: ±1σ and ±2σ
                  {sigma != null ? ` (±${Math.round(sigma).toLocaleString("en-IN")} pts)` : ""}. Red lines: your index exits.
                </p>
              </div>
              {exits}
            </div>
            <TradePanel
              legs={priced}
              maxLoss={profile.maxLoss}
              maxLossKnown
              tag={tag}
              onTag={setTag}
              money={money}
              onMoney={(next) => {
                setMoney(next);
                setConfirming(false);
              }}
              amount={amountText}
              onAmount={money === REAL_MONEY ? setRealTyped : setPracticeMoneyText}
              need={need}
              problem={launchProblemText}
              launch={<LaunchPicker context={launchContext} structure={structure} structureName={meta?.name ?? ""} choice={choice} onChoice={setChoice} />}
              realUnavailable={realUnavailable}
              confirming={confirming}
              onTrade={() => (money === REAL_MONEY ? setConfirming(true) : void trade())}
              onConfirm={() => void trade()}
              onBack={() => setConfirming(false)}
              busy={busy}
              failure={failure}
              sent={sent}
              practiceFunds={funds.data ? `Practice account: ${rupees(funds.data.available_funds, 0)} available, ${rupees(funds.data.blocked_funds, 0)} in use` : null}
            />
          </>
        ) : null}
      </div>
    </Panel>
  );
}

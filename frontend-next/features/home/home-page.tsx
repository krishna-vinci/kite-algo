"use client";

import Link from "next/link";
import { CircleAlert, CircleCheck, CircleX, Moon, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";

import { ModeChip } from "@/components/shared/mode-chip";
import { Empty, Figure, Figures, LoadError, LoadingRows, Section, Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { buildActivity, buildNeeds, homeHeadline } from "@/features/home/home-model";
import { useSafetyReadiness, useWriteClaims } from "@/features/platform/hooks/use-safety-queries";
import { readinessChecks } from "@/features/platform/lib/readiness";
import { StrategyRow, StrategyRowsHeader } from "@/features/strategies/components/strategy-row";
import { scheduleIsOn, strategyStatus } from "@/features/strategies/lib/overview";
import { clockTime, dayName, gainClass, rupees, sentenceCase, signedPercent, signedRupees } from "@/lib/format";
import { portfolioPrices } from "@/lib/owner/prices";
import { useNow, usePortfolio, useShareChanges, useStrategiesOverview } from "@/lib/owner/queries";
import type { Portfolio, StrategiesOverview } from "@/lib/owner/types";
import { cn } from "@/lib/utils";

import { ShareChanges } from "./share-changes";

function TextLink({ href, children }: Readonly<{ href: string; children: ReactNode }>) {
  return (
    <Link
      href={href}
      className="text-sm font-medium text-muted-foreground hover:text-foreground hover:underline hover:underline-offset-4"
    >
      {children}
    </Link>
  );
}

function Money({ portfolio, loading }: Readonly<{ portfolio: Portfolio | undefined; loading: boolean }>) {
  const holdings = portfolio?.holdings ?? [];
  const value = holdings.reduce((sum, row) => sum + row.value, 0);
  const change = holdings.reduce((sum, row) => sum + row.day_change, 0);
  const before = value - change;
  const positions = portfolio?.positions ?? [];
  const positionPnl = positions.reduce((sum, row) => sum + row.pnl, 0);
  const open = positions.filter((row) => row.quantity !== 0).length;
  const missing = !portfolio && !loading;

  return (
    <Figures>
      <Figure
        loading={loading}
        label="Cash to trade"
        value={missing ? "Not known" : rupees(portfolio?.funds.available, 0)}
      />
      <Figure
        loading={loading}
        label="Shares you hold"
        value={missing ? "Not known" : rupees(value, 0)}
        note={portfolio ? `${holdings.length} ${holdings.length === 1 ? "holding" : "holdings"}` : undefined}
      />
      <Figure
        loading={loading}
        label="Holdings today"
        value={missing ? "Not known" : signedRupees(Math.round(change))}
        tone={missing ? undefined : gainClass(change)}
        note={before > 0 ? signedPercent((change / before) * 100) : undefined}
      />
      <Figure
        loading={loading}
        label="Positions"
        value={missing ? "Not known" : signedRupees(positionPnl)}
        tone={missing ? undefined : gainClass(positionPnl)}
        note={portfolio ? (open === 0 ? "None open" : `${open} open`) : undefined}
      />
    </Figures>
  );
}

function StrategiesOn({
  overview,
  portfolio,
  now,
}: Readonly<{ overview: StrategiesOverview; portfolio: Portfolio | undefined; now: Date }>) {
  const prices = portfolioPrices(portfolio);
  const on = overview.strategies
    .filter((row) => scheduleIsOn(row) || row.holding.length > 0 || strategyStatus(row, now).kind === "running")
    .sort((a, b) => Number(b.mode === "live") - Number(a.mode === "live"));
  if (on.length === 0) {
    return (
      <Empty
        title="No strategy is switched on"
        action={
          <Button asChild size="sm">
            <Link href="/strategies/new">New strategy</Link>
          </Button>
        }
      >
        Give a strategy a schedule and it shows here with what it holds and when it runs next.
      </Empty>
    );
  }
  return (
    <>
      <StrategyRowsHeader />
      <ul className="divide-y">
        {on.map((row) => (
          <StrategyRow key={row.strategy_id} strategy={row} prices={prices} now={now} />
        ))}
      </ul>
    </>
  );
}

const CHECK_ICON = {
  ok: <CircleCheck className="size-4 text-gain" aria-hidden />,
  resting: <Moon className="size-4 text-dim" aria-hidden />,
  warn: <TriangleAlert className="size-4 text-dim" aria-hidden />,
  problem: <CircleX className="size-4 text-loss" aria-hidden />,
};

export function HomePage() {
  const now = useNow();
  const portfolio = usePortfolio();
  const overview = useStrategiesOverview();
  const readiness = useSafetyReadiness();
  const claims = useWriteClaims();
  const changes = useShareChanges().data?.cases ?? [];

  const checks = readinessChecks(readiness.data);
  const needs = buildNeeds({
    strategies: overview.data?.strategies ?? [],
    checks,
    unresolvedOrders: claims.data?.claims.length ?? 0,
    now,
  });
  const headline = homeHeadline({
    readiness: readiness.data,
    readinessFailed: readiness.isError,
    needs: needs.length + changes.length,
    overview: overview.data,
    now,
  });
  const activity = buildActivity({ overview: overview.data, portfolio: portfolio.data, now });
  const upcoming = (overview.data?.strategies ?? [])
    .filter(scheduleIsOn)
    .sort((a, b) => (a.schedule?.next_run_at ?? "").localeCompare(b.schedule?.next_run_at ?? ""))
    .slice(0, 5);

  return (
    <div className="flex flex-col gap-8">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight text-balance">{headline.title}</h1>
        <p className="mt-1 max-w-2xl text-muted-foreground">{headline.detail}</p>
      </header>

      {needs.length + changes.length > 0 ? (
        <Section title="Needs you">
          <ShareChanges
            changes={changes}
            names={new Map((overview.data?.strategies ?? []).map((row) => [row.strategy_id, row.name]))}
          />
          {needs.length > 0 ? (
            <Surface className={cn("border-warn/35", changes.length > 0 && "mt-3")}>
              <ul className="divide-y">
                {needs.map((need) => (
                  <li key={need.key} className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 px-4 py-3">
                    <p className="flex min-w-0 flex-1 basis-64 items-start gap-2.5">
                      <CircleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden />
                      <span className="min-w-0 break-words">
                        {need.name ? <span className="font-medium">{need.name}: </span> : null}
                        {need.text}
                      </span>
                    </p>
                    <Button asChild size="sm" variant="outline">
                      <Link href={need.href}>{need.action}</Link>
                    </Button>
                  </li>
                ))}
              </ul>
            </Surface>
          ) : null}
        </Section>
      ) : null}

      <div>
        <Money portfolio={portfolio.data} loading={portfolio.isLoading} />
        {portfolio.isError || portfolio.data?.stale ? (
          <p role="status" className="mt-2 text-sm text-warn">
            {portfolio.data
              ? `Kite is not answering. These figures are from ${clockTime(portfolio.data.as_of)}.`
              : "Kite is not answering, so your money figures are not known right now."}
          </p>
        ) : null}
      </div>

      <Section title="Strategies at work" action={<TextLink href="/strategies">All strategies</TextLink>}>
        <Surface>
          {overview.isLoading ? (
            <LoadingRows rows={2} />
          ) : overview.data ? (
            <StrategiesOn overview={overview.data} portfolio={portfolio.data} now={now} />
          ) : (
            <LoadError what="your strategies" onRetry={() => void overview.refetch()} />
          )}
        </Surface>
      </Section>

      <div className="grid gap-x-10 gap-y-8 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <Section title={activity.title} action={<TextLink href="/portfolio?tab=orders">Today&apos;s orders</TextLink>}>
          {overview.isLoading || portfolio.isLoading ? (
            <LoadingRows className="px-0" />
          ) : activity.items.length === 0 ? (
            <p className="text-muted-foreground">No strategy has run and no order was placed.</p>
          ) : (
            <ol className="divide-y border-y">
              {activity.items.map((item) => (
                <li key={item.key} className="grid grid-cols-[4.75rem_minmax(0,1fr)] gap-3 py-2.5">
                  <time dateTime={item.at} className="text-muted-foreground">
                    {clockTime(item.at)}
                  </time>
                  <div className="min-w-0">
                    <p className={cn("break-words", item.problem && "text-loss")}>{item.text}</p>
                    <p className="mt-0.5 flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
                      {item.href ? (
                        <Link
                          href={item.href}
                          className="hover:text-foreground hover:underline hover:underline-offset-4"
                        >
                          {item.by}
                        </Link>
                      ) : (
                        item.by
                      )}
                      {item.mode ? <ModeChip mode={item.mode} /> : null}
                    </p>
                  </div>
                </li>
              ))}
            </ol>
          )}
        </Section>

        <div className="flex flex-col gap-8">
          <Section title="Coming up">
            {upcoming.length === 0 ? (
              <p className="text-muted-foreground">
                {overview.isLoading ? "Loading" : overview.data ? "Nothing is scheduled." : "Not known."}
              </p>
            ) : (
              <ul className="divide-y border-y">
                {upcoming.map((row) => (
                  <li key={row.strategy_id} className="flex items-baseline justify-between gap-4 py-2.5">
                    <Link
                      href={`/strategies/${row.strategy_id}?tab=schedule`}
                      className="min-w-0 truncate hover:underline hover:underline-offset-4"
                    >
                      {row.name}
                    </Link>
                    <span className="shrink-0 text-muted-foreground">
                      {sentenceCase(dayName(row.schedule?.next_run_at, now))}, {clockTime(row.schedule?.next_run_at)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Section>

          <div id="checks" className="scroll-mt-16">
            <Section title="System checks">
              {checks.length === 0 ? (
                <p className="text-muted-foreground">
                  {readiness.isLoading
                    ? "Checking"
                    : "The app could not check itself. Buying stays blocked until it can."}
                </p>
              ) : (
                <ul className="divide-y border-y">
                  {checks.map((check) => (
                    <li key={check.key} className="flex items-center gap-2.5 py-2" title={check.detail}>
                      {CHECK_ICON[check.state]}
                      <span className="min-w-0 flex-1">{check.label}</span>
                      <span
                        className={cn("text-right", check.state === "problem" ? "text-loss" : "text-muted-foreground")}
                      >
                        {check.text}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </Section>
          </div>
        </div>
      </div>
    </div>
  );
}

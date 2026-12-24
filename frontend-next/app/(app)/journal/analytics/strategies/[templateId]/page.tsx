"use client";

import { percentOf } from "@/lib/journal/format";
import { StrategyName } from "@/components/journal/strategy-name";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeftIcon } from "lucide-react";

import { fetchStrategyDeepDive } from "@/lib/analytics/api";
import dynamic from "next/dynamic";

import { MetricValue } from "@/components/shared/metric-value";
import { PnlBadge } from "@/components/shared/pnl-badge";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { useWorkspace } from "@/components/workspace/workspace-provider";
import type { Period } from "@/components/shared/period-selector";
import type { AnalyticsMetrics } from "@/lib/analytics/types";

const EquityCurveChart = dynamic(() => import("@/components/analytics/equity-curve-chart").then((m) => m.EquityCurveChart), {
  ssr: false,
  loading: () => <div className="h-60 w-full" aria-hidden />,
});

function toNum(v: string | number | null | undefined): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return isNaN(n) ? null : n;
}

function fmtCcy(v: string | number | null | undefined): string {
  const n = toNum(v);
  if (n === null) return "—";
  const abs = Math.abs(n);
  if (abs >= 1_00_00_000) return `${n < 0 ? "-" : ""}₹${(abs / 1_00_00_000).toFixed(2)}Cr`;
  if (abs >= 1_00_000) return `${n < 0 ? "-" : ""}₹${(abs / 1_00_000).toFixed(2)}L`;
  return `₹${n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtPct(v: string | number | null | undefined): string {
  const n = toNum(v);
  if (n === null) return "—";
  return `${n >= 0 ? "+" : ""}${n.toFixed(1)}%`;
}

function fmtRatio(v: string | number | null | undefined): string {
  const n = toNum(v);
  if (n === null) return "—";
  return n.toFixed(2);
}

function fmtDuration(seconds: number | null): string {
  if (seconds === null || seconds === 0) return "—";
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

function MetricRow({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4 py-1.5">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="text-right text-xs font-medium tabular-nums text-foreground/90">{value}</span>
    </div>
  );
}

function MetricSection({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-xl border border-border/60 bg-background/40 p-4">
      <p className="mb-2 text-xs text-muted-foreground">{title}</p>
      <div className="divide-y divide-border/40">{children}</div>
    </div>
  );
}

function PerformanceMetrics({ m }: { m: AnalyticsMetrics }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
      <MetricSection title="P&amp;L">
        <MetricRow label="P&L before charges" value={fmtCcy(m.gross_pnl)} />
        <MetricRow label="Net P&L" value={<PnlBadge value={m.net_pnl} formatter={(n) => fmtCcy(n).replace("₹", "")} className="text-xs" />} />
        <MetricRow label="Charges" value={<span className="text-[var(--red)]">{fmtCcy(m.total_charges)}</span>} />
        <MetricRow label="Charges against profit" value={m.cost_ratio !== null ? `${Number(m.cost_ratio).toFixed(1)}%` : "—"} />
      </MetricSection>

      <MetricSection title="Win / Loss">
        <MetricRow label="Win rate" value={m.win_rate !== null ? percentOf(m.win_rate) : "—"} />
        <MetricRow label="Wins / Losses" value={`${m.win_count}W · ${m.loss_count}L`} />
        <MetricRow label="Average win" value={<span className="text-[var(--green)]">{fmtCcy(m.average_win)}</span>} />
        <MetricRow label="Average loss" value={<span className="text-[var(--red)]">{fmtCcy(m.average_loss)}</span>} />
        <MetricRow label="Profit Factor" value={fmtRatio(m.profit_factor)} />
        <MetricRow label="Average per trade" value={fmtCcy(m.expectancy)} />
      </MetricSection>

      <MetricSection title="Risk">
        <MetricRow label="Sharpe ratio" value={fmtRatio(m.sharpe_ratio)} />
        <MetricRow label="Sortino ratio" value={fmtRatio(m.sortino_ratio)} />
        <MetricRow label="Biggest fall" value={<span className="text-[var(--red)]">{m.max_drawdown !== null ? `${Number(m.max_drawdown).toFixed(1)}%` : "—"}</span>} />
        <MetricRow label="Longest fall" value={m.max_drawdown_duration_days !== null ? `${m.max_drawdown_duration_days}d` : "—"} />
        <MetricRow label="Reward vs risk" value={fmtRatio(m.r_multiple)} />
        <MetricRow label="Total return" value={fmtPct(m.cumulative_return)} />
      </MetricSection>

      <MetricSection title="Trade stats">
        <MetricRow label="Closed trades" value={<MetricValue value={m.closed_episode_count} />} />
        <MetricRow label="Average time held" value={fmtDuration(m.hold_seconds_avg)} />
        <MetricRow label="Longest winning streak" value={m.max_win_streak} />
        <MetricRow label="Longest losing streak" value={m.max_loss_streak} />
        <MetricRow label="MAE" value={fmtCcy(m.mae)} />
        <MetricRow label="MFE" value={fmtCcy(m.mfe)} />
      </MetricSection>

      <MetricSection title="Charges">
        <MetricRow label="Brokerage" value={fmtCcy(m.cost_breakdown.brokerage)} />
        <MetricRow label="Exchange charges" value={fmtCcy(m.cost_breakdown.exchange_txn_charge)} />
        <MetricRow label="STT" value={fmtCcy(m.cost_breakdown.stt)} />
        <MetricRow label="Stamp duty" value={fmtCcy(m.cost_breakdown.stamp_duty)} />
        <MetricRow label="SEBI" value={fmtCcy(m.cost_breakdown.sebi_charge)} />
        <MetricRow label="GST" value={fmtCcy(m.cost_breakdown.gst)} />
      </MetricSection>
    </div>
  );
}

function WinLossDistribution({ winCount, lossCount }: { winCount: number; lossCount: number }) {
  const total = winCount + lossCount;
  const winWidth = total > 0 ? (winCount / total) * 100 : 0;
  const lossWidth = total > 0 ? (lossCount / total) * 100 : 0;

  return (
    <div className="rounded-xl border border-border/60 bg-background/40 p-4">
      <div className="flex items-center justify-between gap-3">
        <p className="text-xs text-muted-foreground">Wins and losses</p>
        <p className="text-xs text-muted-foreground">{winCount}W · {lossCount}L</p>
      </div>
      <div className="mt-3 h-3 overflow-hidden rounded-full bg-muted/40">
        <div className="flex h-full w-full">
          <div className="bg-[var(--green)]/80" style={{ width: `${winWidth}%` }} />
          <div className="bg-[var(--red)]/80" style={{ width: `${lossWidth}%` }} />
        </div>
      </div>
      <div className="mt-2 flex items-center justify-between text-xs text-muted-foreground">
        <span>{total > 0 ? `${winWidth.toFixed(1)}% win` : "—"}</span>
        <span>{total > 0 ? `${lossWidth.toFixed(1)}% loss` : "—"}</span>
      </div>
    </div>
  );
}

export default function JournalStrategyDeepDivePage() {
  const params = useParams<{ templateId: string }>();
  const searchParams = useSearchParams();
  const { selectedEnvironmentId: workspaceEnvId } = useWorkspace();

  const templateId = params.templateId;
  const envId = searchParams.get("env") || workspaceEnvId || "";
  const period = (searchParams.get("period") ?? "month") as Period;

  const backSp = new URLSearchParams();
  const envParam = searchParams.get("env") || workspaceEnvId || "";
  const modeParam = searchParams.get("mode") || undefined;
  const periodParam = searchParams.get("period");
  if (envParam) backSp.set("env", envParam);
  if (modeParam) backSp.set("mode", modeParam);
  if (periodParam) backSp.set("period", periodParam);
  const backHref = `/journal/analytics${backSp.toString() ? `?${backSp.toString()}` : ""}`;

  const { data, isLoading, error } = useQuery({
    queryKey: ["analytics-strategy", templateId, envId, period],
    queryFn: () => fetchStrategyDeepDive({ environment_id: envId, template_id: templateId, period }),
    enabled: !!envId && !!templateId,
  });

  if (!envId) {
    return (
      <div className="rounded-xl border border-border/60 bg-muted/20 px-4 py-8 text-center text-sm text-muted-foreground">
        Choose an account to see strategy analytics.
      </div>
    );
  }

  if (isLoading) {
    return (
      <div className="flex flex-col gap-4">
        <div className="h-8 w-48 animate-pulse rounded-lg bg-muted/40" />
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: 5 }).map((_, i) => (
            <div key={i} className="h-[200px] animate-pulse rounded-xl border border-border/70 bg-background/40" />
          ))}
        </div>
        <div className="h-[280px] animate-pulse rounded-xl border border-border/70 bg-background/40" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="flex flex-col gap-4">
        <Button variant="ghost" size="sm" className="w-fit gap-1.5 px-2 text-xs text-muted-foreground" asChild>
          <Link href={backHref}>
            <ArrowLeftIcon data-icon="inline-start" />
            Analytics
          </Link>
        </Button>
        <div className="rounded-xl border border-rose-400/30 bg-rose-400/5 px-4 py-3 text-sm text-rose-300">
          Could not load strategy data: {error instanceof Error ? error.message : "Something went wrong"}
        </div>
      </div>
    );
  }

  if (!data) return null;

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              className="h-6 gap-1 px-1.5 text-xs text-muted-foreground"
              asChild
            >
              <Link href={backHref}>
                <ArrowLeftIcon data-icon="inline-start" />
                Analytics
              </Link>
            </Button>
          </div>
          <h3 className="text-base font-semibold tracking-tight"><StrategyName strategy={data.strategy} /></h3>
          <p className="text-xs text-muted-foreground">
            {data.strategy.strategy_family?.replace(/_/g, " ")}{" "}
            <span className="mx-1 text-border">·</span>
            {data.period} period
            {data.anchor_date && (
              <span className="ml-1 text-muted-foreground/60">as of {data.anchor_date}</span>
            )}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="rounded-lg border border-border/60 bg-background/40 px-3 py-1.5 text-center">
            <p className="text-xs text-muted-foreground">Net P&L</p>
            <PnlBadge
              value={data.metrics.net_pnl}
              formatter={(n) => fmtCcy(n).replace("₹", "")}
              className="mt-0.5 text-sm font-semibold"
            />
          </div>
          <div className="rounded-lg border border-border/60 bg-background/40 px-3 py-1.5 text-center">
            <p className="text-xs text-muted-foreground">Win rate</p>
            <p className="mt-0.5 text-sm font-semibold tabular-nums">
              {data.metrics.win_rate !== null ? percentOf(data.metrics.win_rate) : "—"}
            </p>
          </div>
          <div className="rounded-lg border border-border/60 bg-background/40 px-3 py-1.5 text-center">
            <p className="text-xs text-muted-foreground">Sharpe</p>
            <p className="mt-0.5 text-sm font-semibold tabular-nums">{fmtRatio(data.metrics.sharpe_ratio)}</p>
          </div>
          <div className="rounded-lg border border-border/60 bg-background/40 px-3 py-1.5 text-center">
            <p className="text-xs text-muted-foreground">Biggest fall</p>
            <p className="mt-0.5 text-sm font-semibold tabular-nums text-[var(--red)]">
              {data.metrics.max_drawdown !== null ? `${Number(data.metrics.max_drawdown).toFixed(1)}%` : "—"}
            </p>
          </div>
        </div>
      </div>

      <Separator />

      <WinLossDistribution winCount={data.metrics.win_count} lossCount={data.metrics.loss_count} />

      {data.equity_curve.length > 0 && (
        <div>
          <p className="mb-2 text-xs font-medium text-muted-foreground">Equity curve</p>
          <div className="rounded-xl border border-border/60 bg-background/40 p-4">
            <EquityCurveChart points={data.equity_curve} height={240} />
          </div>
        </div>
      )}

      <div>
        <p className="mb-3 text-xs font-medium text-muted-foreground">Performance</p>
        <PerformanceMetrics m={data.metrics} />
      </div>

      <div className="pt-1">
        <Button
          variant="outline"
          size="sm"
          className="text-xs text-muted-foreground"
          asChild
        >
          <Link
            href={`/journal${backSp.toString() ? `?${backSp.toString()}` : ""}`}
          >
            View in Journal →
          </Link>
        </Button>
      </div>
    </div>
  );
}

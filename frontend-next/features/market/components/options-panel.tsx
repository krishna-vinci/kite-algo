"use client";

import { Body, Panel, SkeletonRows, Warnings } from "@/features/market/components/panel";
import { useFlash, flashClass } from "@/features/market/hooks/use-flash";
import { useOptionsSnapshot, useVolatility } from "@/features/market/hooks/use-market-queries";
import { oiCompact, price, share, shortDate, signedOi, whole } from "@/features/market/lib/format";
import { DEFAULT_WINDOWS } from "@/features/market/lib/sigma";
import type { IndexOption } from "@/features/market/lib/indices";
import type { OiEntry, OptionsSnapshotData } from "@/features/market/types";
import { cn } from "@/lib/utils";

function Metric({
  label,
  value,
  note,
  flashOn,
}: Readonly<{ label: string; value: string; note?: string; flashOn?: number | null }>) {
  const flash = useFlash(flashOn);
  return (
    <div className="min-w-0">
      <dt className="text-[11px] text-muted-foreground">{label}</dt>
      <dd className={cn("w-fit rounded-sm text-lg leading-tight tabular-nums transition-colors", flashClass(flash))}>{value}</dd>
      {note ? <dd className="text-[11px] text-muted-foreground">{note}</dd> : null}
    </div>
  );
}

function pcrNote(pcr: number | null): string | undefined {
  if (pcr == null) return undefined;
  if (pcr > 1) return "more puts than calls";
  if (pcr < 1) return "more calls than puts";
  return "balanced";
}

function expiryText(data: OptionsSnapshotData): string {
  const days = data.days_to_expiry;
  return `${shortDate(data.expiry)} · ${days === 0 ? "expires today" : `${days} ${days === 1 ? "day" : "days"}`}`;
}

function OiList({ title, rows }: Readonly<{ title: string; rows: OiEntry[] }>) {
  return (
    <div className="min-w-0">
      <h3 className="mb-0.5 text-[11px] text-muted-foreground">{title}</h3>
      {rows.length === 0 ? (
        <p className="text-xs text-muted-foreground">No open interest yet.</p>
      ) : (
        <ul className="space-y-0.5 text-xs">
          {rows.map((row) => (
            <li key={`${row.strike}${row.type}`} className="flex justify-between gap-2 tabular-nums">
              <span>
                {whole(row.strike)} {row.type}
              </span>
              <span className="text-muted-foreground">
                {oiCompact(row.oi)}
                {row.oi_change ? <span className="text-foreground"> {signedOi(row.oi_change)}</span> : null}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function OptionsPanel({ index }: Readonly<{ index: IndexOption }>) {
  const snapshot = useOptionsSnapshot(index.key);
  // ATM IV is not in the snapshot; the volatility endpoint's IV mode has it.
  const iv = useVolatility(index.name, "iv", DEFAULT_WINDOWS);
  const atmIv = iv.data?.implied?.atm_iv ?? null;

  return (
    <Panel title="Options" result={snapshot} quietBelowS={30} actions={
      snapshot.data ? <span className="text-xs text-muted-foreground">{index.key} {expiryText(snapshot.data)}</span> : null
    }>
      <Body result={snapshot} skeleton={<SkeletonRows rows={6} />} className="flex flex-col gap-3">
        {(data: OptionsSnapshotData) => {
          const calls = data.oi_buildup.filter((row) => row.type === "CE").sort((a, b) => b.oi - a.oi).slice(0, 3);
          const puts = data.oi_buildup.filter((row) => row.type === "PE").sort((a, b) => b.oi - a.oi).slice(0, 3);
          return (
            <>
              <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5">
                <Metric
                  label={data.atm_strike != null ? `Straddle ${whole(data.atm_strike)}` : "Straddle"}
                  value={price(data.straddle)}
                  note={data.expected_move_pct != null ? `±${data.expected_move_pct.toFixed(2)}% expected` : undefined}
                  flashOn={data.straddle}
                />
                <Metric label="PCR" value={data.pcr != null ? data.pcr.toFixed(2) : "–"} note={pcrNote(data.pcr)} flashOn={data.pcr} />
                <Metric label="Max pain" value={whole(data.max_pain)} />
                <Metric label="ATM IV" value={atmIv != null ? share(atmIv * 100) : "–"} />
              </dl>
              <div className="grid grid-cols-2 gap-x-4">
                <OiList title="Most calls (OI, change today)" rows={calls} />
                <OiList title="Most puts (OI, change today)" rows={puts} />
              </div>
            </>
          );
        }}
      </Body>
      <Warnings warnings={snapshot.warnings} />
    </Panel>
  );
}

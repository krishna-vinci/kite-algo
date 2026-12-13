"use client";

import { useState } from "react";

import { Body, Panel, SkeletonRows, Warnings } from "@/features/market/components/panel";
import { shortDate } from "@/features/market/lib/format";
import { IvSmileChart } from "@/features/options/components/iv-smile";
import { NotAvailable } from "@/features/options/components/oi-panel";
import { Sized } from "@/features/options/components/sized";
import { useOptionIvSmile } from "@/features/options/hooks/use-options-queries";
import { isUnavailable } from "@/features/options/lib/iv-smile";
import { asResult } from "@/features/options/lib/view-result";
import { cn } from "@/lib/utils";

type SmilePanelProps = Readonly<{ underlying: string; expiry: string | null; nextExpiry: string | null; chartHeight?: number; className?: string }>;

/** IV by strike for the chosen expiry, optionally against the next one. */
export function SmilePanel({ underlying, expiry, nextExpiry, chartHeight = 190, className }: SmilePanelProps) {
  const [compare, setCompare] = useState(false);
  const expiries = expiry ? (compare && nextExpiry ? [expiry, nextExpiry] : [expiry]) : [];
  const query = useOptionIvSmile(underlying, expiries);
  const unavailable = query.data === undefined && isUnavailable(query.error);
  const result = asResult(query, { stale: query.data?.stale, warnings: query.data?.warnings });
  return (
    <Panel
      title="IV smile"
      label="Implied volatility by strike"
      result={unavailable ? undefined : result}
      quietBelowS={45}
      className={className}
      actions={
        nextExpiry ? (
          <button
            type="button"
            aria-pressed={compare}
            onClick={() => setCompare((on) => !on)}
            className={cn("h-7 rounded-md border px-2.5 text-[13px]", compare ? "bg-muted font-medium text-foreground" : "text-muted-foreground hover:text-foreground")}
          >
            Compare {shortDate(nextExpiry)}
          </button>
        ) : null
      }
    >
      {unavailable ? (
        <NotAvailable what="Implied volatility by strike will show here once the server provides it." />
      ) : (
        <Body result={result} skeleton={<SkeletonRows rows={5} />} className="flex min-h-0 flex-1 flex-col gap-1.5">
          {(data) => {
            const shown = (data.expiries ?? []).filter((item) => item.available !== false);
            return shown.length === 0 ? (
              <p className="text-[13px] text-muted-foreground">No implied volatility for this expiry yet.</p>
            ) : (
              <>
                <Sized height={chartHeight} initial={{ w: 420, h: chartHeight }}>{({ w, h }) => <IvSmileChart smiles={shown} width={w} height={h} />}</Sized>
                <p className="text-xs text-muted-foreground">
                  Blue: calls. Grey: puts.{shown.length > 1 ? ` Solid ${shortDate(shown[0].expiry)}, dashed ${shortDate(shown[1].expiry)}.` : ""}
                </p>
              </>
            );
          }}
        </Body>
      )}
      <Warnings warnings={query.data?.warnings ?? []} limit={1} />
    </Panel>
  );
}

"use client";

import { Body, Panel, SkeletonRows, Warnings } from "@/features/market/components/panel";
import { OiChart, OiSummary } from "@/features/options/components/oi-chart";
import { Sized } from "@/features/options/components/sized";
import { useOptionOiProfile } from "@/features/options/hooks/use-options-queries";
import { isUnavailable } from "@/features/options/lib/iv-smile";
import { asResult } from "@/features/options/lib/view-result";
import { findWalls } from "@/features/options/lib/oi-profile";
import { whole } from "@/features/market/lib/format";

/** Quiet stand-in for a panel whose data route is not served yet (404) or has no chain data (503). */
export function NotAvailable({ what }: Readonly<{ what: string }>) {
  return (
    <p className="text-[13px] text-muted-foreground" role="status">
      Not available yet. {what}
    </p>
  );
}

type OiPanelProps = Readonly<{ underlying: string; expiry: string | null; window: number; spot: number | null; chartHeight?: number; className?: string }>;

export function OiPanel({ underlying, expiry, window, spot, chartHeight = 270, className }: OiPanelProps) {
  const query = useOptionOiProfile(underlying, expiry, window);
  const unavailable = query.data === undefined && isUnavailable(query.error);
  const result = asResult(query, { stale: query.data?.stale, warnings: query.data?.warnings });
  return (
    <Panel title="Open interest by strike" label="Open interest by strike" result={unavailable ? undefined : result} quietBelowS={45} className={className}>
      {unavailable ? (
        <NotAvailable what="Open interest by strike will show here once the server provides it." />
      ) : (
        <Body result={result} skeleton={<SkeletonRows rows={6} />} className="flex min-h-0 flex-1 flex-col gap-2">
          {(profile) =>
            profile.strikes.length === 0 ? (
              <p className="text-[13px] text-muted-foreground">No open interest for this expiry yet.</p>
            ) : (
              <>
                <Sized height={chartHeight} initial={{ w: 420, h: chartHeight }} className="[scrollbar-gutter:stable]">{({ w, h }) => <OiChart profile={profile} spot={spot ?? profile.spot ?? null} width={w} height={h} />}</Sized>
                <OiSummary profile={profile} />
                <p className="text-xs text-muted-foreground" title="Open interest change counts from the first sample the app saw today.">
                  Lighter bar: change since first seen today.
                  {(() => {
                    const walls = findWalls(profile, spot ?? profile.spot ?? null);
                    return walls.call != null || walls.put != null ? ` Walls: calls ${whole(walls.call)}, puts ${whole(walls.put)}.` : "";
                  })()}
                </p>
              </>
            )
          }
        </Body>
      )}
      <Warnings warnings={query.data?.warnings ?? []} limit={1} />
    </Panel>
  );
}

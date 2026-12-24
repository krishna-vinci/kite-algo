"use client";

import Link from "next/link";

import { DeckState, TD, TH } from "@/features/deck/components/deck-parts";
import type { AlertFeedItem } from "@/features/deck/hooks/use-deck-data";
import { dayAndTime } from "@/lib/format";
import { useNow } from "@/lib/owner/queries";
import { cn } from "@/lib/utils";

type Query = { data: AlertFeedItem[] | undefined; isLoading: boolean; error: unknown; refetch: () => unknown };

/** The latest times an alert fired, newest first. */
export function AlertsTab({ query }: Readonly<{ query: Query }>) {
  const now = useNow();
  return (
    <DeckState query={query} empty={(data) => data.length === 0} emptyText="No alerts have fired yet">
      {(items) => (
        <table className="w-full border-separate border-spacing-0">
          <thead>
            <tr>
              <th className={TH}>When</th>
              <th className={TH}>Alert</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.id} className="border-t">
                <td className={cn(TD, "align-top text-muted-foreground")}>{dayAndTime(item.firedAt, now) || "Time not known"}</td>
                <td className={cn(TD, "font-medium whitespace-normal")}>
                  <Link href={`/alerts/${encodeURIComponent(item.workflowId)}`} className="hover:underline hover:underline-offset-4">
                    {item.name}
                  </Link>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </DeckState>
  );
}

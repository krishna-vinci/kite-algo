"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";

import { StrategyName } from "@/components/journal/strategy-name";
import { Empty, LoadError, LoadingRows, Surface } from "@/components/shared/page";
import { useWorkspace } from "@/components/workspace/workspace-provider";
import { Button } from "@/components/ui/button";
import { Pnl } from "@/features/strategies/components/strategy-parts";
import { dayAndTime, plainWord } from "@/lib/format";
import { fetchEpisodeList } from "@/lib/journal/api-v2";
import { useNow } from "@/lib/owner/queries";

const PAGE = 50;
const FILTERS = [
  { value: "", label: "All" },
  { value: "open", label: "Open" },
  { value: "closed", label: "Closed" },
] as const;

/** Every trade in the journal, newest first, with the same row on each. `/journal/episodes` used to be a 404. */
export default function JournalEpisodesPage() {
  const searchParams = useSearchParams();
  const { selectedEnvironmentId } = useWorkspace();
  const now = useNow();
  const environmentId = searchParams?.get("env") ?? selectedEnvironmentId ?? "";
  const [status, setStatus] = useState<(typeof FILTERS)[number]["value"]>("");
  const [pages, setPages] = useState(1);

  const query = useQuery({
    queryKey: ["journal", "episodes", environmentId, status, pages],
    queryFn: () => fetchEpisodeList({ environment_id: environmentId, status: status || undefined, limit: PAGE * pages }),
    enabled: Boolean(environmentId),
    staleTime: 30_000,
  });
  const items = query.data?.items ?? [];

  if (!environmentId) {
    return (
      <Surface>
        <Empty title="Choose an account">Pick real money or practice above to see its trades.</Empty>
      </Surface>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <div role="group" aria-label="Show" className="flex gap-1">
        {FILTERS.map((item) => (
          <Button
            key={item.value}
            size="sm"
            variant={status === item.value ? "secondary" : "ghost"}
            aria-pressed={status === item.value}
            onClick={() => {
              setStatus(item.value);
              setPages(1);
            }}
          >
            {item.label}
          </Button>
        ))}
      </div>
      <Surface>
        {query.isLoading ? (
          <LoadingRows rows={4} />
        ) : query.isError ? (
          <LoadError what="the trades" onRetry={() => void query.refetch()} />
        ) : items.length === 0 ? (
          <Empty title="No trades here">Nothing matches this filter yet.</Empty>
        ) : (
          <ul className="divide-y">
            {items.map((item) => (
              <li key={item.episode_id} className="relative flex flex-wrap items-center justify-between gap-x-4 gap-y-1 px-4 py-3 hover:bg-secondary/50">
                <div className="min-w-0">
                  <Link
                    href={`/journal/episodes/${item.episode_id}?env=${encodeURIComponent(environmentId)}`}
                    className="font-medium break-words after:absolute after:inset-0"
                  >
                    <StrategyName strategy={item.strategy} />
                  </Link>
                  <p className="text-sm text-muted-foreground">
                    {plainWord(item.status)}. Opened {dayAndTime(item.opened_at, now)}
                    {item.closed_at ? `, closed ${dayAndTime(item.closed_at, now)}` : ""}.
                  </p>
                </div>
                <Pnl value={item.status === "open" ? null : Number(item.outcome.net_pnl)} className="font-medium" />
              </li>
            ))}
          </ul>
        )}
      </Surface>
      {query.data && query.data.count >= PAGE * pages ? (
        <Button variant="outline" className="self-start" onClick={() => setPages(pages + 1)} disabled={query.isFetching}>
          Show more
        </Button>
      ) : null}
    </div>
  );
}

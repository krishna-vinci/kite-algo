"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { AssistantChat, chipButton } from "@/features/assistant/components/chat";
import { istTime } from "@/features/assistant/components/evidence";
import { deleteThread, getThread, getThreads, renameThread, type Thread } from "@/features/assistant/lib/api";
import { cn } from "@/lib/utils";

const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");

const SEARCH_FROM = 5; // fewer threads are quicker to read than to search

/** Every word must appear in what the row shows: its name, scope or day. Messages are not loaded, so they are not searched. */
function matches(t: Thread, query: string): boolean {
  const text = `${t.title || "Untitled"} ${t.scope} ${istTime(t.updated_at).split(",")[0]}`.toLowerCase();
  return query.toLowerCase().split(/\s+/).every((word) => text.includes(word));
}

/** Named, resumable threads beside the conversation. The conversation is the same one the chart panel shows. */
export function ChatTab() {
  const a = useAssistant();
  const [threads, setThreads] = useState<Thread[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [listOpen, setListOpen] = useState(false);
  const [renaming, setRenaming] = useState<{ id: string; title: string } | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const searchBox = useRef<HTMLInputElement>(null);
  const seq = useRef(0);

  const load = useCallback(async () => {
    const id = ++seq.current;
    try {
      const next = await getThreads();
      if (id !== seq.current) return;
      setThreads(next);
      setError(null);
    } catch (e) {
      if (id === seq.current) setError(`Could not load threads. ${msg(e)}`);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);
  // A finished reply creates or touches a thread.
  const settled = a?.outgoing ? 0 : (a?.turns.length ?? 0);
  useEffect(() => {
    if (settled) void load();
  }, [settled, load]);

  if (!a) return null;

  async function act(id: string, run: () => Promise<void>) {
    if (busy) return;
    setBusy(id);
    setError(null);
    try {
      await run();
      await load();
    } catch (e) {
      setError(msg(e));
    } finally {
      setBusy(null);
      setConfirm(null);
    }
  }

  const resume = (t: Thread) =>
    act(t.id, async () => {
      a?.resume(t, await getThread(t.id));
      setListOpen(false);
    });

  const searchable = (threads?.length ?? 0) >= SEARCH_FROM;
  const query = searchable ? search.trim() : ""; // without a box to clear it, a search must not hide anything
  const found = threads?.filter((t) => matches(t, query)) ?? [];
  // A name being edited stays, so searching cannot lose it.
  const shown = threads?.filter((t) => found.includes(t) || renaming?.id === t.id);

  return (
    <div className="grid gap-3 md:grid-cols-[220px_minmax(0,1fr)]">
      <section aria-label="Threads" className="flex min-w-0 flex-col gap-2">
        <button type="button" aria-expanded={listOpen} aria-controls="thread-list" onClick={() => setListOpen(!listOpen)} className={cn(chipButton, "self-start md:hidden")}>
          Threads{threads ? ` (${threads.length})` : ""}
        </button>
        <div id="thread-list" className={cn("flex-col gap-2", listOpen ? "flex" : "hidden md:flex")}>
          <h2 className="hidden text-xs font-medium text-dim md:block">Threads</h2>
          {error ? (
            <p role="alert" className="text-[13px] text-warn">
              {error} <button type="button" onClick={() => void load()} className="underline underline-offset-2">Retry</button>
            </p>
          ) : null}
          {threads && threads.length === 0 && !error ? <p className="text-[13px] text-muted-foreground">No saved threads yet. Ask something to start one.</p> : null}
          {!threads && !error ? <p role="status" className="text-[13px] text-muted-foreground">Loading threads…</p> : null}
          {searchable ? (
            <>
              <div className="flex gap-1.5">
                <input
                  ref={searchBox}
                  type="search"
                  aria-label="Search threads"
                  placeholder="Name, scope or date"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  onKeyDown={(e) => e.key === "Escape" && setSearch("")}
                  className="h-7 min-w-0 flex-1 rounded-md border bg-background px-1.5 text-[13px] outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-search-cancel-button]:hidden"
                />
                {search ? <button type="button" aria-label="Clear search" onClick={() => { setSearch(""); searchBox.current?.focus(); }} className={chipButton}>Clear</button> : null}
              </div>
              <p role="status" className={query ? "text-xs wrap-anywhere text-muted-foreground" : "sr-only"}>
                {!query ? "" : found.length ? `${found.length} of ${threads?.length} threads` : `No thread matches “${query}”. Messages are not searched.`}
              </p>
            </>
          ) : null}
          <ul className="flex max-h-72 flex-col gap-1.5 overflow-y-auto md:max-h-[70dvh]">
            {shown?.map((t) => {
              const title = t.title || "Untitled";
              const current = t.id === a.threadId;
              return (
                <li key={t.id} className={cn("flex flex-col gap-1 rounded-md p-2", current && "bg-secondary")}>
                  {renaming?.id === t.id ? (
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        const next = renaming.title.trim();
                        if (next) void act(t.id, async () => { await renameThread(t.id, next); setRenaming(null); });
                      }}
                      className="flex flex-wrap gap-1.5"
                    >
                      <label className="sr-only" htmlFor={`rename-${t.id}`}>Thread name</label>
                      <input
                        id={`rename-${t.id}`}
                        autoFocus
                        value={renaming.title}
                        maxLength={80}
                        onChange={(e) => setRenaming({ id: t.id, title: e.target.value })}
                        onKeyDown={(e) => e.key === "Escape" && setRenaming(null)}
                        className="h-7 min-w-0 flex-1 rounded-md border bg-background px-1.5 text-[13px]"
                      />
                      <button type="submit" disabled={!renaming.title.trim() || busy === t.id} className={chipButton}>Save</button>
                      <button type="button" onClick={() => setRenaming(null)} className={chipButton}>Cancel</button>
                    </form>
                  ) : (
                    <>
                      <button type="button" onClick={() => void resume(t)} disabled={busy === t.id} aria-current={current ? "true" : undefined} className="min-w-0 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring">
                        <span className="block truncate text-[13px] font-medium">{title}</span>
                        <span className="block text-xs text-dim">{t.scope} · {istTime(t.updated_at)}</span>
                      </button>
                      <div className="flex gap-1.5">
                        <button type="button" onClick={() => setRenaming({ id: t.id, title })} aria-label={`Rename ${title}`} className={chipButton}>Rename</button>
                        <button
                          type="button"
                          disabled={busy === t.id}
                          onBlur={() => setConfirm(null)}
                          onClick={() => (confirm === t.id ? void act(t.id, async () => { await deleteThread(t.id); a.dropThread(t.id); }) : setConfirm(t.id))}
                          aria-label={`${confirm === t.id ? "Confirm delete" : "Delete"} ${title}`}
                          className={chipButton}
                        >
                          {confirm === t.id ? "Confirm delete" : "Delete"}
                        </button>
                      </div>
                    </>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      </section>
      <div className="flex h-[calc(100dvh-20.5rem)] min-h-[320px] md:h-[calc(100dvh-14rem)] min-w-0 flex-col overflow-hidden rounded-xl border bg-background">
        <AssistantChat />
      </div>
    </div>
  );
}

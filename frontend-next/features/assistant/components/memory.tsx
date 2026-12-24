"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { istTime } from "@/features/assistant/components/evidence";
import { SavedPreferences } from "@/features/assistant/components/preference";
import { getMemory, memoryAction, reflectMemory, saveMemory, type Memory, type MemoryItem } from "@/features/assistant/lib/api";
import { cn } from "@/lib/utils";

const btn = "inline-flex h-7 items-center rounded-md border px-2 text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");

function Group({ title, children }: Readonly<{ title: string; children: ReactNode }>) {
  return (
    <section aria-label={title} className="flex flex-col gap-2">
      <h3 className="text-xs font-medium text-dim">{title}</h3>
      {children}
    </section>
  );
}

/** Lessons and principles you have approved, and suggestions waiting for your decision. */
export function MemoryTab() {
  const a = useAssistant();
  const refreshPrefs = a?.refreshPrefs;
  const [mem, setMem] = useState<Memory | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null);
  const [draft, setDraft] = useState({ kind: "principle" as MemoryItem["kind"], text: "" });
  const seq = useRef(0);

  const load = useCallback(async () => {
    const id = ++seq.current;
    try {
      const next = await getMemory();
      if (id === seq.current) {
        setMem(next);
        setError(null);
      }
    } catch (e) {
      if (id === seq.current) setError(`Could not load memory. ${msg(e)}`);
    }
  }, []);

  useEffect(() => {
    void load();
    refreshPrefs?.();
  }, [load, refreshPrefs]);

  if (!a?.status?.memory) return <p className="text-[13px] text-muted-foreground">Memory is not enabled.</p>;

  /** Every mutation returns the whole memory; the newest reply wins. */
  async function act(key: string, run: () => Promise<Memory>, done?: () => void) {
    if (busy) return;
    setBusy(key);
    setError(null);
    const id = ++seq.current;
    try {
      const next = await run();
      if (id === seq.current) setMem(next);
      done?.();
    } catch (e) {
      setError(`${msg(e)} Nothing was changed.`);
    } finally {
      setBusy(null);
      setConfirm(null);
    }
  }

  const suggested = mem?.items.filter((i) => i.status === "suggested" && !i.revoked) ?? [];
  const withdrawn = mem?.items.filter((i) => i.status === "suggested" && i.revoked) ?? [];
  const saved = mem?.items.filter((i) => i.status === "saved") ?? [];

  const row = (i: MemoryItem) => (
    <li key={i.id} className="flex flex-col gap-1.5 rounded-md border p-3 text-[13px]">
      {editing?.id === i.id ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (editing.text.trim()) void act(i.id, () => memoryAction(i.id, "edit", editing.text.trim()), () => setEditing(null));
          }}
          className="flex flex-col gap-2"
        >
          <label className="sr-only" htmlFor={`edit-${i.id}`}>Text</label>
          <textarea id={`edit-${i.id}`} value={editing.text} rows={3} maxLength={500} onChange={(e) => setEditing({ id: i.id, text: e.target.value })} className="resize-none rounded-md border bg-background px-2 py-1.5" />
          <div className="flex gap-2">
            <button type="submit" disabled={!editing.text.trim() || busy === i.id} className={btn}>Save edit</button>
            <button type="button" onClick={() => setEditing(null)} className={btn}>Cancel</button>
          </div>
        </form>
      ) : (
        <>
          <p className="whitespace-pre-wrap">{i.text}</p>
          <p className="text-xs text-dim">
            {i.kind === "lesson" ? "Lesson" : "Principle"} · {i.scope || "general"} · {istTime(i.created_at)} · {i.synced ? "Synced" : "Local only"}
            {i.source_id ? ` · from trade or source ${i.source_id.slice(0, 8)}` : ""}
          </p>
          {i.citations.length ? <p className="text-xs text-muted-foreground">Based on: {i.citations.join(", ")}</p> : null}
          <div className="flex flex-wrap gap-1.5">
            {i.revoked ? (
              <button type="button" disabled={!!busy} onClick={() => void act(i.id, () => memoryAction(i.id, "approve"))} className={btn}>Still valid, approve again</button>
            ) : null}
            {i.status === "suggested" && !i.revoked ? (
              <>
                <button type="button" disabled={!!busy} onClick={() => void act(i.id, () => memoryAction(i.id, "approve"))} className={btn}>Approve and save</button>
                <button type="button" disabled={!!busy} onClick={() => void act(i.id, () => memoryAction(i.id, "reject"))} className={btn}>Reject</button>
              </>
            ) : null}
            {i.status === "saved" ? <button type="button" disabled={!!busy} onClick={() => setEditing({ id: i.id, text: i.text })} className={btn}>Edit</button> : null}
            {i.status === "saved" ? <button type="button" disabled={!!busy} onClick={() => void act(i.id, () => memoryAction(i.id, "revoke"))} className={btn}>Withdraw approval</button> : null}
            {i.status === "saved" || i.revoked ? (
              <button
                type="button"
                disabled={!!busy}
                onBlur={() => setConfirm(null)}
                onClick={() => (confirm === i.id ? void act(i.id, () => memoryAction(i.id, "forget")) : setConfirm(i.id))}
                className={btn}
              >
                {confirm === i.id ? "Confirm forget" : "Forget"}
              </button>
            ) : null}
          </div>
        </>
      )}
    </li>
  );

  return (
    <div className="flex flex-col gap-4">
      <p className="text-[13px] text-muted-foreground">
        {mem?.remote_enabled
          ? "Remote memory is on. Only topic labels and opaque IDs sync; the text of a lesson stays in Kite."
          : "Remote memory is off. Everything stays in Kite."}{" "}
        Nothing is saved unless you approve it, and memory never changes a workflow. Only saved entries are recalled. Withdraw one to
        stop recall until you check it again; forget one to delete its text. Either also removes principles based on it.
      </p>
      {mem?.warning ? <p role="status" className="text-[13px] text-warn">{mem.warning}</p> : null}
      {mem && mem.pending_cleanup > 0 ? (
        <p role="status" className="text-[13px] text-warn">
          {mem.pending_cleanup} removal{mem.pending_cleanup === 1 ? " is" : "s are"} waiting to be cleared from remote memory. They retry on their own.
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="text-[13px] text-warn">
          {error} <button type="button" onClick={() => void load()} className="underline underline-offset-2">Reload</button>
        </p>
      ) : null}
      {!mem && !error ? <p role="status" className="text-[13px] text-muted-foreground">Loading memory…</p> : null}

      {mem ? (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" disabled={!!busy} onClick={() => void act("reflect", reflectMemory)} className={btn}>
              {busy === "reflect" ? "Reviewing…" : "Suggest from this week"}
            </button>
            <span className="text-xs text-muted-foreground">Suggestions wait here until you approve them.</span>
          </div>
          {suggested.length ? <Group title="Suggested"><ul className="flex flex-col gap-2">{suggested.map(row)}</ul></Group> : null}
          <Group title="Saved">
            {saved.length ? <ul className="flex flex-col gap-2">{saved.map(row)}</ul> : <p className="text-[13px] text-muted-foreground">Nothing saved yet. Save a lesson from Ask Journal or add a principle below.</p>}
          </Group>
          {withdrawn.length ? <Group title="Withdrawn, not recalled"><ul className="flex flex-col gap-2">{withdrawn.map(row)}</ul></Group> : null}
        </>
      ) : null}

      <SavedPreferences />

      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (draft.text.trim()) void act("add", () => saveMemory({ kind: draft.kind, text: draft.text.trim() }), () => setDraft({ ...draft, text: "" }));
        }}
        className={cn("flex flex-col gap-2 rounded-md border p-3 text-[13px]")}
      >
        <label htmlFor="memory-text" className="font-medium">Add a principle or lesson</label>
        <textarea id="memory-text" value={draft.text} rows={2} maxLength={500} onChange={(e) => setDraft({ ...draft, text: e.target.value })} className="resize-none rounded-md border bg-background px-2 py-1.5" />
        <div className="flex flex-wrap items-center gap-2">
          <label className="sr-only" htmlFor="memory-kind">Type</label>
          <select id="memory-kind" value={draft.kind} onChange={(e) => setDraft({ ...draft, kind: e.target.value as MemoryItem["kind"] })} className="h-7 rounded-md border bg-card px-1.5">
            <option value="principle">Principle</option>
            <option value="lesson">Lesson</option>
          </select>
          <button type="submit" disabled={!draft.text.trim() || !!busy} className={btn}>Save to memory</button>
          <span className="text-xs text-muted-foreground">Leave out account details.</span>
        </div>
      </form>
    </div>
  );
}

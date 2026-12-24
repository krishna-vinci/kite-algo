"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";

import { randomId } from "@/lib/ids";
import { call, post, type Turn, type Workflow } from "@/features/assistant/lib/api";

const MARKET = ["breadth", "leaders", "events", "low40"] as const;
const PERIODS = ["day", "week", "month", "year"] as const;
const SCHEDULES = ["manual", "morning", "close", "weekly", "monthly", "yearly"] as const;
type Period = (typeof PERIODS)[number];
type Section = (typeof MARKET)[number] | Period;
type Schedule = (typeof SCHEDULES)[number];
type NotebookRecipe = { kind: "notebook"; title: string; sections: Section[]; schedule: Schedule; changes_only?: true };
type Template = Omit<Workflow, "recipe"> & { recipe: NotebookRecipe };
type Preview = { preview_id: string; next_run: string | null; sample: { summary: string; snapshots: Turn[]; gaps: string[] }; recipe: NotebookRecipe };
type Draft = {
  title: string; sections: Section[]; schedule: Schedule; gaps: string[]; changes_only?: boolean;
  edit?: { workflow_id: string; version: number };
  /** A suggested schedule, offered only after the manual template is saved. */
  wanted?: Schedule;
};

const SECTION_NAME: Record<Section, string> = {
  breadth: "Breadth", leaders: "Leaders", events: "India events", low40: "40-session low",
  day: "Day review", week: "Week review", month: "Month review", year: "Year review",
};
const SCHEDULE_NAME: Record<Schedule, string> = {
  manual: "Manual", morning: "Every morning", close: "After the close", weekly: "Weekly", monthly: "Monthly", yearly: "Yearly",
};
/** The sections "changes only" can filter, with when each one is shown. */
const THRESHOLD: Partial<Record<Section, string>> = {
  breadth: "Breadth shows when advancing stocks change by 5 or more, out of the same 50.",
  leaders: "Leaders show when the top positive or negative contributor over a rolling 30 sessions changes.",
  low40: "40-session low shows when top 10 membership changes.",
};
const canFilter = (sections: readonly Section[]) => sections.some((s) => s in THRESHOLD);
const PERIOD_SCHEDULE: Record<Period, Schedule> = { day: "close", week: "weekly", month: "monthly", year: "yearly" };
const LAST_DAY: Partial<Record<Schedule, string>> = {
  monthly: "Runs after the close on the last trading day of the month.",
  yearly: "Runs after the close on the last trading day of the year.",
};

const btn = "inline-flex min-h-9 items-center rounded-md border px-2.5 text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const primary = `${btn} border-transparent bg-primary font-medium text-primary-foreground hover:bg-primary`;
const field = "w-full min-w-0 rounded-md border bg-background px-2.5 py-1.5 text-base outline-none focus-visible:ring-2 focus-visible:ring-ring sm:text-sm";

const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");
const texts = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);
const isPeriod = (s: unknown): s is Period => PERIODS.includes(s as Period);
const schedulesFor = (sections: readonly Section[]): readonly Schedule[] =>
  isPeriod(sections[0]) ? ["manual", PERIOD_SCHEDULE[sections[0]]] : SCHEDULES;

/** Copies only the supported fields of an untrusted recipe, or gives null when any of them is unsupported. */
function asRecipe(value: unknown): NotebookRecipe | null {
  const r = value as Partial<Record<keyof NotebookRecipe, unknown>> | null | undefined;
  if (r?.kind !== "notebook" || typeof r.title !== "string" || !Array.isArray(r.sections)) return null;
  const title = r.title.trim();
  const sections = [...r.sections] as Section[];
  const period = sections.length === 1 && isPeriod(sections[0]);
  const market = sections.length > 0 && new Set(sections).size === sections.length && sections.every((s) => (MARKET as readonly string[]).includes(s));
  if (!title || title.length > 100 || !(period || market)) return null;
  const only = r.changes_only;
  if (only != null && only !== false && !(only === true && canFilter(sections))) return null;
  const schedule = schedulesFor(sections).find((s) => s === r.schedule);
  return schedule ? { kind: "notebook", title, sections, schedule, ...(only === true ? { changes_only: true as const } : {}) } : null;
}

/** IST with the year, since a yearly run can be far away. A plain day has no time to show. */
function stamp(value: string | null | undefined): string {
  const date = new Date(value ?? "");
  if (!value || Number.isNaN(date.getTime())) return "unknown";
  const day = { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric" } as const;
  return /^\d{4}-\d{2}-\d{2}$/.test(value)
    ? date.toLocaleDateString("en-IN", day)
    : `${date.toLocaleString("en-IN", { ...day, hour: "2-digit", minute: "2-digit", hour12: false })} IST`;
}

const names = (sections: Section[]) => sections.map((s) => SECTION_NAME[s] ?? s).join(", ");
const draftOf = (w: Template): Draft => ({
  title: w.recipe.title, sections: [...w.recipe.sections], schedule: w.recipe.schedule, gaps: [],
  changes_only: w.recipe.changes_only === true,
  edit: { workflow_id: w.id, version: w.version },
});

function Gaps({ title, items }: Readonly<{ title: string; items: string[] }>) {
  return items.length ? (
    <div className="text-xs text-warn">
      <p className="font-medium">{title}</p>
      <ul className="list-disc pl-4 wrap-anywhere">{items.map((g, i) => <li key={i}>{g}</li>)}</ul>
    </div>
  ) : null;
}

function ChangesOnly({ recipe }: Readonly<{ recipe: NotebookRecipe }>) {
  return recipe.changes_only === true ? (
    <p className="text-xs text-muted-foreground">Changes only{recipe.sections.includes("events") ? " · India events unfiltered" : ""}</p>
  ) : null;
}

function PreviewView({ preview }: Readonly<{ preview: Preview }>) {
  const { recipe, sample, next_run } = preview;
  const snapshots = Array.isArray(sample?.snapshots) ? sample.snapshots : [];
  return (
    <>
      <div>
        <p className="font-medium wrap-anywhere">{recipe.title}</p>
        <p className="text-xs text-muted-foreground">{names(recipe.sections)}</p>
        <ChangesOnly recipe={recipe} />
        <p className="text-xs text-muted-foreground">
          {recipe.schedule === "manual" ? "Manual. Runs only when you choose Run now." : `${SCHEDULE_NAME[recipe.schedule]} · next run ${stamp(next_run)}`}
        </p>
      </div>
      <p className="whitespace-pre-wrap wrap-anywhere">{sample?.summary || "No sample text."}</p>
      <Gaps title="Missing data" items={texts(sample?.gaps)} />
      {snapshots.length ? (
        <details className="text-xs">
          <summary className="cursor-pointer py-1 text-muted-foreground">Sample sources ({snapshots.length})</summary>
          <ul className="flex flex-col gap-2">
            {snapshots.map((s, i) => (
              <li key={i} className="wrap-anywhere">
                <p className="text-muted-foreground">{s.card?.title ?? (s.report ? "NIFTY 50 report" : "Saved answer")} · data time {stamp(s.report?.as_of ?? s.card?.as_of)}</p>
                <p className="whitespace-pre-wrap">{s.answer || "No answer text."}</p>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </>
  );
}

type EditorProps = Readonly<{ initial: Draft; onSaved: (row: Template, wanted?: Schedule) => void; onUnconfirmed: () => void; onClose: () => void }>;

/** Any change drops the preview, so only what was read can be confirmed. */
function Editor({ initial, onSaved, onUnconfirmed, onClose }: EditorProps) {
  const id = useId();
  const [draft, setDraft] = useState(initial);
  const [instruction, setInstruction] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState<"suggest" | "preview" | "confirm" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { title, sections, schedule, edit } = draft;
  const period = isPeriod(sections[0]) ? sections[0] : null;

  const change = (next: Partial<Draft>) => {
    setPreview(null);
    setDraft((d) => {
      const merged = { ...d, ...next };
      if (!canFilter(merged.sections)) merged.changes_only = false;
      return schedulesFor(merged.sections).includes(merged.schedule) ? merged : { ...merged, schedule: "manual" };
    });
  };
  const move = (i: number, by: number) => {
    const next = [...sections];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    change({ sections: next });
  };

  async function act(kind: NonNullable<typeof busy>, run: () => Promise<void>) {
    if (busy) return;
    setBusy(kind);
    setError(null);
    try {
      await run();
    } catch (e) {
      setError(msg(e));
    } finally {
      setBusy(null);
    }
  }

  const suggest = () => act("suggest", async () => {
    const reply = await call<{ recipe: unknown; gaps: unknown }>("notebook-templates/suggest", post({ instruction: instruction.trim() }));
    const recipe = asRecipe(reply?.recipe);
    if (!recipe) throw new Error("The suggestion was not a supported format. Choose sections below.");
    // The title never comes from the model, so one the user typed is kept.
    change({
      title: title.trim() ? title : recipe.title, sections: recipe.sections, schedule: "manual", wanted: recipe.schedule === "manual" ? undefined : recipe.schedule, gaps: texts(reply.gaps),
      // The server reads this from the user's words, never from the model. Without it a ticked box stays ticked.
      ...(recipe.changes_only ? { changes_only: true } : {}),
    });
  });

  const load = () => act("preview", async () => {
    setPreview(null);
    const recipe: NotebookRecipe = {
      kind: "notebook", title: title.trim(), sections, schedule: edit ? schedule : "manual",
      ...(draft.changes_only ? { changes_only: true as const } : {}),
    };
    const reply = await call<Preview>("notebook-templates/preview", post({ recipe, ...edit }));
    const checked = asRecipe(reply?.recipe);
    if (!checked || typeof reply.preview_id !== "string") throw new Error("The preview was incomplete. Try again.");
    if (checked.changes_only !== recipe.changes_only) throw new Error("The preview did not match your changes only choice. Try again.");
    setPreview({ ...reply, recipe: checked });
  });

  const confirm = () => act("confirm", async () => {
    if (!preview) return;
    try {
      const row = await call<Template>("notebook-templates/confirm", post({ preview_id: preview.preview_id }));
      onSaved(row, draft.wanted);
    } catch (e) {
      setPreview(null);
      onUnconfirmed(); // the save may have landed even though the reply was lost
      throw new Error(`${msg(e)} The save was not confirmed. Close this and check the list before trying again.`);
    }
  });

  return (
    <div
      role="group"
      aria-label={edit ? "Edit template" : "New template"}
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.stopPropagation(); // closes the editor, not the whole panel
        if (!busy) onClose();
      }}
    >
      <fieldset disabled={!!busy} className="flex min-w-0 flex-col gap-3">
        {edit ? null : (
          <div className="flex flex-col gap-1.5">
            <label htmlFor={`${id}-ask`} className="font-medium">Describe a template (optional)</label>
            <textarea id={`${id}-ask`} aria-describedby={`${id}-public`} value={instruction} rows={2} maxLength={800} placeholder="e.g. Breadth and leaders after the close" onChange={(e) => setInstruction(e.target.value)} className={`${field} resize-y`} />
            <p id={`${id}-public`} className="text-xs text-muted-foreground">Suggest format sends only the text above to DeepSeek. Your notes and records are not sent. Leave out trades, holdings and anything private.</p>
            <button type="button" aria-describedby={`${id}-public`} disabled={!instruction.trim()} onClick={suggest} className={`${btn} self-start`}>{busy === "suggest" ? "Suggesting…" : "Suggest format"}</button>
            <Gaps title="Not covered by this format" items={draft.gaps} />
          </div>
        )}
        <div className="flex flex-col gap-1">
          <label htmlFor={`${id}-title`} className="font-medium">Title</label>
          <input id={`${id}-title`} value={title} maxLength={100} onChange={(e) => change({ title: e.target.value })} className={field} />
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor={`${id}-format`} className="font-medium">Format</label>
          <select id={`${id}-format`} value={period ?? "market"} onChange={(e) => change({ sections: isPeriod(e.target.value) ? [e.target.value] : ["breadth"] })} className={field}>
            <option value="market">Market sections</option>
            {PERIODS.map((p) => <option key={p} value={p}>{SECTION_NAME[p]}</option>)}
          </select>
        </div>
        {period ? null : (
          <div className="flex flex-col gap-1.5">
            <p className="text-xs text-muted-foreground">Sections use NIFTY 50. Events cover India.</p>
            <ol aria-label="Sections" className="divide-y">
              {sections.map((s, i) => (
                <li key={s} className="flex items-center gap-1.5 py-1">
                  <span className="min-w-0 flex-1">{SECTION_NAME[s]}</span>
                  <button type="button" aria-label={`Move ${SECTION_NAME[s]} up`} disabled={i === 0} onClick={() => move(i, -1)} className={btn}>↑</button>
                  <button type="button" aria-label={`Move ${SECTION_NAME[s]} down`} disabled={i === sections.length - 1} onClick={() => move(i, 1)} className={btn}>↓</button>
                  <button type="button" aria-label={`Hide ${SECTION_NAME[s]}`} disabled={sections.length === 1} onClick={() => change({ sections: sections.filter((x) => x !== s) })} className={btn}>Hide</button>
                </li>
              ))}
            </ol>
            <div className="flex flex-wrap gap-1.5">
              {MARKET.filter((s) => !sections.includes(s)).map((s) => (
                <button key={s} type="button" onClick={() => change({ sections: [...sections, s] })} className={btn}>Add {SECTION_NAME[s]}</button>
              ))}
            </div>
            {canFilter(sections) ? (
              <div>
                <label className="flex min-h-11 items-center gap-2 lg:min-h-9">
                  <input type="checkbox" checked={!!draft.changes_only} onChange={(e) => change({ changes_only: e.target.checked })} className="size-4" />
                  Changes only
                </label>
                {draft.changes_only ? (
                  <ul className="text-xs text-muted-foreground">
                    <li>Compares the last two verified trading closes, even when scheduled weekly.</li>
                    {sections.map((s) => (THRESHOLD[s] ? <li key={s}>{THRESHOLD[s]}</li> : null))}
                    {sections.includes("events") ? <li>India events are always included, unfiltered.</li> : null}
                    <li>Missing data is listed as a gap, not treated as unchanged.</li>
                  </ul>
                ) : null}
              </div>
            ) : null}
          </div>
        )}
        {edit ? (
          <div className="flex flex-col gap-1">
            <label htmlFor={`${id}-schedule`} className="font-medium">Schedule</label>
            <select id={`${id}-schedule`} value={schedule} onChange={(e) => change({ schedule: e.target.value as Schedule })} className={field}>
              {schedulesFor(sections).map((s) => <option key={s} value={s}>{SCHEDULE_NAME[s]}</option>)}
            </select>
            {LAST_DAY[schedule] ? <p className="text-xs text-muted-foreground">{LAST_DAY[schedule]}</p> : null}
          </div>
        ) : <p className="text-xs text-muted-foreground">Saves as manual. You can set a schedule after saving.</p>}
        <div className="flex flex-wrap gap-1.5">
          <button type="button" disabled={!title.trim()} onClick={load} className={btn}>{busy === "preview" ? "Previewing…" : "Preview sample"}</button>
          <button type="button" onClick={onClose} className={btn}>Close</button>
        </div>
        {error ? <p role="alert" className="text-warn wrap-anywhere">{error}</p> : null}
        {preview ? (
          <section aria-label="Template preview" className="flex min-w-0 flex-col gap-2 border-t pt-3">
            <PreviewView preview={preview} />
            <button type="button" onClick={confirm} className={`${primary} self-start`}>
              {busy === "confirm" ? "Saving…" : preview.recipe.schedule === "manual" ? "Save template" : "Confirm schedule"}
            </button>
          </section>
        ) : null}
      </fieldset>
    </div>
  );
}

/** Mounted only when the user opens Templates in Research. */
export function NotebookTemplates({ onOpen }: Readonly<{ onOpen: (id: string) => void }>) {
  const [items, setItems] = useState<Template[] | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saved, setSaved] = useState<{ row: Template; wanted?: Schedule } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [archiving, setArchiving] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  /** Request ids of runs without a reply, by template version. A retry reuses the id so it cannot make a second note. */
  const [pending, setPending] = useState<Record<string, string | undefined>>({});
  const [notes, setNotes] = useState<Record<string, string>>({});
  const latest = useRef(0);

  const load = useCallback(async () => {
    const id = ++latest.current;
    try {
      const reply = await call<{ items: Template[] }>("notebook-templates");
      if (id !== latest.current) return;
      setItems(reply?.items ?? []);
      setLoadError(null);
    } catch (e) {
      if (id === latest.current) setLoadError(`Could not load templates. ${msg(e)}`);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const edit = (next: Draft) => {
    setSaved(null);
    setArchiving(null);
    setError(null);
    setDraft(next);
  };

  async function act(w: Template, run: () => Promise<void>) {
    if (busy) return;
    setBusy(w.id);
    setSaved(null); // its version may be about to change
    setError(null);
    try {
      await run();
    } catch (e) {
      setError(msg(e));
    } finally {
      setBusy(null);
      setArchiving(null);
      void load();
    }
  }

  const keyOf = (w: Template) => `${w.id}:${w.version}`;
  const run = (w: Template) => act(w, async () => {
    const key = keyOf(w);
    const request_id = pending[key] ?? randomId();
    setPending((p) => ({ ...p, [key]: request_id }));
    const reply = await call<{ id: string }>(`notebook-templates/${encodeURIComponent(w.id)}/run`, post({ version: w.version, request_id }));
    if (typeof reply?.id !== "string") throw new Error("The run reply was incomplete. Retry to find the note.");
    setPending((p) => ({ ...p, [key]: undefined }));
    setNotes((n) => ({ ...n, [w.id]: reply.id }));
  });
  const toggle = (w: Template) => act(w, async () => {
    await call(`workflows/${encodeURIComponent(w.id)}/${w.paused ? "resume" : "pause"}`, post({ version: w.version }));
  });
  const archive = (w: Template) => act(w, async () => {
    await call(`workflows/${encodeURIComponent(w.id)}/archive`, post({ version: w.version }));
  });

  return (
    <section aria-label="Notebook templates" className="flex min-w-0 flex-col gap-3 text-[13px]">
      {draft ? (
        <Editor
          initial={draft}
          onUnconfirmed={() => void load()}
          onClose={() => setDraft(null)}
          onSaved={(row, wanted) => {
            setDraft(null);
            setSaved({ row, wanted });
            void load();
          }}
        />
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={() => edit({ title: "", sections: ["breadth"], schedule: "manual", gaps: [] })} className={btn}>New template</button>
            <p className="text-xs text-muted-foreground">Runs save to Notebook only. Nothing is sent.</p>
          </div>
          {saved ? (
            <div role="status" className="flex flex-wrap items-center gap-2">
              <span className="wrap-anywhere">
                Saved “{saved.row.recipe.title}”. {saved.row.recipe.schedule === "manual" ? "No schedule is active." : `Next run ${stamp(saved.row.next_run)}.`}
              </span>
              {saved.row.recipe.schedule === "manual" ? (
                <button
                  type="button"
                  onClick={() => {
                    const next = draftOf(saved.row);
                    const wanted = saved.wanted && schedulesFor(next.sections).includes(saved.wanted) ? saved.wanted : "manual";
                    edit({ ...next, schedule: wanted });
                  }}
                  className={btn}
                >Set schedule</button>
              ) : null}
            </div>
          ) : null}
          {error ? <p role="alert" className="text-warn wrap-anywhere">{error}</p> : null}
          {loadError ? (
            <div className="flex flex-wrap items-center gap-2">
              <p role="alert" className="text-warn wrap-anywhere">{loadError}</p>
              <button type="button" onClick={() => void load()} className={btn}>Try again</button>
            </div>
          ) : null}
          {!items && !loadError ? <p className="text-muted-foreground">Loading…</p> : null}
          {items?.length === 0 ? <p className="text-muted-foreground">No templates yet.</p> : null}
          <ul className="flex flex-col divide-y">
            {items?.map((w) => {
              const manual = w.recipe.schedule === "manual";
              const note = notes[w.id];
              return (
                <li key={w.id} className="flex flex-col gap-1.5 py-2">
                  <div className="min-w-0">
                    <p className="font-medium wrap-anywhere">{w.recipe.title}</p>
                    <p className="text-xs text-muted-foreground">{names(w.recipe.sections)}</p>
                    <ChangesOnly recipe={w.recipe} />
                    <p className="text-xs text-muted-foreground">
                      {SCHEDULE_NAME[w.recipe.schedule] ?? w.recipe.schedule}
                      {w.paused ? " · Paused" : manual ? "" : ` · next ${stamp(w.next_run)}`}
                      {` · last run ${w.last_run ? stamp(w.last_run) : "never"}`}{w.last_status ? ` (${w.last_status})` : ""}
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    <button type="button" disabled={!!busy} onClick={() => run(w)} className={btn}>{busy === w.id ? "Working…" : pending[keyOf(w)] ? "Retry run" : "Run now"}</button>
                    <button type="button" disabled={!!busy} onClick={() => edit(draftOf(w))} className={btn}>Edit</button>
                    {w.paused || !manual ? <button type="button" disabled={!!busy} onClick={() => toggle(w)} className={btn}>{w.paused ? "Resume" : "Pause"}</button> : null}
                    {note ? <button type="button" onClick={() => onOpen(note)} className={btn}>Open note</button> : null}
                    {archiving === w.id ? null : <button type="button" disabled={!!busy} onClick={() => setArchiving(w.id)} className={btn}>Archive</button>}
                  </div>
                  {archiving === w.id ? (
                    <div role="group" aria-label="Archive template" className="flex flex-wrap items-center gap-1.5">
                      <span className="wrap-anywhere">Archive “{w.recipe.title}”? It leaves this list and stops running.</span>
                      <button type="button" disabled={!!busy} onClick={() => archive(w)} className={btn}>Confirm archive</button>
                      <button type="button" disabled={!!busy} onClick={() => setArchiving(null)} className={btn}>Keep</button>
                    </div>
                  ) : null}
                </li>
              );
            })}
          </ul>
        </>
      )}
    </section>
  );
}

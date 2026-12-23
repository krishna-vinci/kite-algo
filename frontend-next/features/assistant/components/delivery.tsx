"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { istTime } from "@/features/assistant/components/evidence";
import { ResultView } from "@/features/assistant/components/workflows";
import { getWorkflowRun, type WorkflowRun } from "@/features/assistant/lib/api";

// Shapes from backend/assistant/delivery-contract.md.
type Slot = "morning" | "intraday" | "evening";
type Interrupt = "none" | "explicit" | "all";
type Settings = {
  channel_id: string | null; channel_name?: string | null; interrupt: Interrupt;
  schedule: Partial<Record<Slot, string | null>> | null; quiet: { start: string; end: string } | null; expires_on: string;
};
type Channel = { id: string; name: string };
type DeliveryLink = { ref: string; label: string; href: string };
type Item = { id: string; revision: number; summary: string; links: DeliveryLink[] };
type Update = Item & { unread: boolean; updated_at: string };
type Digest = { id: string; logical_at: string; title: string; total: number; items: Item[] };
type State = { active: boolean; status: string; settings: Settings | null; channels: Channel[]; unread: number; events: Update[]; digests: Digest[] };
type Preview = {
  preview_id: string; expires_at: string; settings: Settings; channels: string[];
  next_digests: { slot: Slot; at: string }[]; description: string[]; sample: { subject: string; body: string } | null;
};

const REFRESH_MS = 60_000;
const SHOWN = 5;
const SHOWN_LINKS = 3;
const SLOTS: { id: Slot; label: string; at: string; min: string; max: string }[] = [
  { id: "morning", label: "Morning", at: "08:45", min: "00:00", max: "11:59" },
  { id: "intraday", label: "Intraday", at: "12:30", min: "09:15", max: "15:30" },
  { id: "evening", label: "Evening", at: "16:15", min: "15:30", max: "23:59" },
];
const PUSH: Record<Interrupt, string> = {
  none: "Digests only",
  explicit: "My triggers, as they happen",
  all: "Every new update, as it happens",
};
const field = "rounded-md border bg-background px-2 py-1 outline-none focus-visible:ring-2 focus-visible:ring-ring";

class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function api<T>(path = "", init: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api/assistant/delivery${path}`, { credentials: "same-origin", ...init });
  if (!response.ok) {
    const detail = await response.json().then((b: { detail?: unknown }) => b?.detail, () => undefined);
    const text = Array.isArray(detail) ? detail.map((d: { msg?: string }) => d?.msg).filter(Boolean).join(". ") : detail;
    throw new ApiError(typeof text === "string" && text ? text : `Request failed (${response.status})`, response.status);
  }
  const text = await response.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

const write = (method: "POST" | "DELETE", body?: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json", "X-Kite-Assistant": "1" },
  ...(body === undefined ? {} : { body: JSON.stringify(body) }),
});

const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");
const istDay = (ahead = 0) => new Date(Date.now() + (330 + ahead * 1440) * 60_000).toISOString().slice(0, 10);

/** Only a path inside this app may become a link: no scheme, host, backslash, control character or API route. */
function appPath(href: unknown): URL | null {
  if (typeof href !== "string" || !href.startsWith("/") || href.startsWith("//")) return null;
  if ([...href].some((c) => c <= " " || c === "\\" || c === "\x7f")) return null;
  const base = "https://app.invalid";
  const url = new URL(href, base);
  return url.origin === base && !url.pathname.startsWith("//") && !/^\/api(\/|$)/i.test(url.pathname) ? url : null;
}

function Links({ links, onRun }: Readonly<{ links: DeliveryLink[]; onRun: (id: string) => void }>) {
  const one = (l: DeliveryLink, i: number) => {
    const url = appPath(l.href);
    const here = url?.pathname === "/assistant" ? url.searchParams : null;
    const run = here?.get("run");
    let node;
    if (!url) node = <span>{l.label || "Link unavailable"}</span>;
    else if (run && /^[\w-]{1,64}$/.test(run)) {
      node = <button type="button" onClick={() => onRun(run)} className="underline underline-offset-2">{l.label || "View result"}</button>;
    } else if (here?.get("workflow")) {
      // The saved workflow is already on this tab, so a link would go nowhere.
      node = <span className="text-muted-foreground">{l.label || "Saved workflow"} (see Workflows)</span>;
    } else {
      node = <Link href={url.pathname + url.search + url.hash} className="underline underline-offset-2">{l.label || (url.pathname === "/alerts" ? "Open Alerts" : "Open")}</Link>;
    }
    return <li key={`${l.ref}|${l.href}|${i}`}>{node}</li>;
  };
  if (!links?.length) return null;
  const list = "flex flex-wrap gap-x-3 gap-y-1 text-xs";
  return (
    <>
      <ul className={list}>{links.slice(0, SHOWN_LINKS).map(one)}</ul>
      {links.length > SHOWN_LINKS ? (
        <details className="text-xs">
          <summary className="cursor-pointer text-muted-foreground">{links.length - SHOWN_LINKS} more links</summary>
          <ul className={`${list} mt-1`}>{links.slice(SHOWN_LINKS).map(one)}</ul>
        </details>
      ) : null}
    </>
  );
}

type SetupProps = Readonly<{
  channels: Channel[];
  current: Settings | null;
  onSaved: (next: State) => void;
  onStale: () => void;
  onClose: () => void;
}>;

/** Choose, preview the exact effect, then confirm. Nothing is saved or sent before Confirm. */
function Setup({ channels, current, onSaved, onStale, onClose }: SetupProps) {
  const [form, setForm] = useState(() => ({
    channel: channels.some((c) => c.id === current?.channel_id) ? (current?.channel_id ?? "") : "",
    interrupt: (current?.channel_id ? current.interrupt : "explicit") as Interrupt,
    slots: Object.fromEntries(SLOTS.map((s) => [s.id, { on: !!current?.schedule?.[s.id], at: current?.schedule?.[s.id] || s.at }])) as Record<Slot, { on: boolean; at: string }>,
    quietOn: current?.channel_id ? !!current.quiet : true,
    start: current?.quiet?.start ?? "21:00",
    end: current?.quiet?.end ?? "07:00",
    expires: current && current.expires_on >= istDay() ? current.expires_on : istDay(90),
  }));
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState<"preview" | "confirm" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const lost = current?.channel_id && !channels.some((c) => c.id === current.channel_id);

  const change = (patch: Partial<typeof form>) => {
    setForm((f) => ({ ...f, ...patch }));
    setPreview(null); // a preview only describes the values it was made from
    setError(null);
  };
  const slot = (id: Slot, patch: Partial<{ on: boolean; at: string }>) => change({ slots: { ...form.slots, [id]: { ...form.slots[id], ...patch } } });

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy("preview");
    setError(null);
    setPreview(null);
    try {
      setPreview(await api<Preview>("/preview", write("POST", {
        channel_id: form.channel || null,
        interrupt: form.channel ? form.interrupt : "none",
        schedule: Object.fromEntries(SLOTS.filter((s) => form.slots[s.id].on).map((s) => [s.id, form.slots[s.id].at])),
        quiet: form.channel && form.quietOn ? { start: form.start, end: form.end } : null,
        expires_on: form.expires,
      })));
    } catch (err) {
      setError(msg(err));
    } finally {
      setBusy(null);
    }
  }

  async function confirm() {
    if (!preview || busy) return;
    if (Date.parse(preview.expires_at) <= Date.now()) {
      setPreview(null);
      setError("This preview expired. Preview again before confirming.");
      return;
    }
    setBusy("confirm");
    setError(null);
    try {
      onSaved(await api<State>("/confirm", write("POST", { preview_id: preview.preview_id })));
    } catch (err) {
      setPreview(null);
      setError(err instanceof ApiError && err.status === 409
        ? `${msg(err)} Nothing was changed. Preview again.`
        : `${msg(err)} Check the status above before trying again.`);
      setBusy(null);
      onStale();
    }
  }

  return (
    <div role="group" aria-label="Update settings" className="flex flex-col gap-2 rounded-md border bg-card p-3">
      <form onSubmit={submit} className="flex flex-col gap-2">
        <fieldset disabled={!!busy} className="flex flex-col gap-2">
          {lost ? <p className="text-warn">Your previous channel{current?.channel_name ? ` “${current.channel_name}”` : ""} is not available. Choose where to send.</p> : null}
          <label className="flex flex-wrap items-center gap-2">
            Send to
            <select value={form.channel} onChange={(e) => change({ channel: e.target.value })} className={field}>
              <option value="">In app only</option>
              {channels.map((c) => <option key={c.id} value={c.id}>In app and ntfy: {c.name}</option>)}
            </select>
          </label>
          {form.channel ? (
            <label className="flex flex-wrap items-center gap-2">
              Push
              <select value={form.interrupt} onChange={(e) => change({ interrupt: e.target.value as Interrupt })} className={field}>
                {Object.entries(PUSH).map(([v, label]) => <option key={v} value={v}>{label}</option>)}
              </select>
            </label>
          ) : null}
          <p className="text-xs font-medium text-dim">Digests (optional, IST)</p>
          {SLOTS.map((s) => (
            <div key={s.id} className="flex min-h-7 flex-wrap items-center gap-2">
              <label className="flex w-24 items-center gap-1.5">
                <input type="checkbox" checked={form.slots[s.id].on} onChange={(e) => slot(s.id, { on: e.target.checked })} />
                {s.label}
              </label>
              {form.slots[s.id].on ? (
                <input type="time" required aria-label={`${s.label} digest time`} min={s.min} max={s.max} value={form.slots[s.id].at} onChange={(e) => slot(s.id, { at: e.target.value })} className={field} />
              ) : null}
            </div>
          ))}
          {form.channel ? (
            <div className="flex flex-wrap items-center gap-2">
              <label className="flex items-center gap-1.5">
                <input type="checkbox" checked={form.quietOn} onChange={(e) => change({ quietOn: e.target.checked })} />
                Quiet hours
              </label>
              {form.quietOn ? (
                <>
                  <input type="time" required aria-label="Quiet from" value={form.start} onChange={(e) => change({ start: e.target.value })} className={field} />
                  <span>to</span>
                  <input type="time" required aria-label="Quiet until" value={form.end} onChange={(e) => change({ end: e.target.value })} className={field} />
                </>
              ) : null}
            </div>
          ) : null}
          <label className="flex flex-wrap items-center gap-2">
            Ends after
            <input type="date" required min={istDay()} max={istDay(366)} value={form.expires} onChange={(e) => change({ expires: e.target.value })} className={field} />
          </label>
          <p className="text-xs text-muted-foreground">Your safety and order alerts are separate and do not change.</p>
          <div className="flex gap-2">
            <Button type="submit" size="xs" variant="outline">{busy === "preview" ? "Previewing…" : "Preview"}</Button>
            <Button type="button" size="xs" variant="ghost" onClick={onClose}>Cancel</Button>
          </div>
        </fieldset>
      </form>
      {error ? <p role="alert" className="text-warn">{error}</p> : null}
      {preview ? (
        <section aria-label="Update preview" className="flex flex-col gap-2 border-t pt-2">
          {preview.description?.map((line) => <p key={line}>{line}</p>)}
          <p className="text-xs text-muted-foreground">
            Delivers {preview.channels?.includes("ntfy") ? `in app and by ntfy${preview.settings?.channel_name ? ` (${preview.settings.channel_name})` : ""}` : "in app only"}
            {preview.next_digests?.map((d) => ` · next ${d.slot} digest ${istTime(d.at)}`)}
            {` · preview expires ${istTime(preview.expires_at)}`}
          </p>
          {preview.sample ? (
            <figure className="rounded-md border p-2">
              <figcaption className="text-xs text-dim">Sample push (not sent)</figcaption>
              <p className="font-medium">{preview.sample.subject}</p>
              <p className="whitespace-pre-wrap wrap-anywhere">{preview.sample.body}</p>
            </figure>
          ) : null}
          <div>
            <Button type="button" size="xs" disabled={!!busy} onClick={confirm}>{busy === "confirm" ? "Saving…" : "Confirm"}</Button>
          </div>
        </section>
      ) : null}
    </div>
  );
}

function describe(s: Settings, channels: Channel[]) {
  const name = s.channel_name || channels.find((c) => c.id === s.channel_id)?.name || "ntfy";
  const digests = SLOTS.flatMap((x) => (s.schedule?.[x.id] ? [`${x.label.toLowerCase()} ${s.schedule[x.id]}`] : []));
  return [
    s.channel_id ? `Push to ${name}: ${PUSH[s.interrupt]?.toLowerCase() ?? s.interrupt}` : "In app only",
    digests.length ? `Digests ${digests.join(", ")} IST` : "No digests",
    s.quiet && s.channel_id ? `Quiet ${s.quiet.start}–${s.quiet.end}` : null,
    `Ends after ${s.expires_on}`,
  ].filter(Boolean).join(" · ");
}

/** Optional grouped updates and scheduled digests. Renders nothing when the server has the feature off. */
export function Delivery() {
  const [data, setData] = useState<State | null>(null);
  const [hidden, setHidden] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [confirmOff, setConfirmOff] = useState(false);
  const [all, setAll] = useState(false);
  const [run, setRun] = useState<WorkflowRun | null>(null);
  const latest = useRef(0); // replies older than the newest request or save are ignored
  const wantedRun = useRef<string | null>(null);

  const load = useCallback(async () => {
    const id = ++latest.current;
    try {
      const next = await api<State>();
      if (id !== latest.current) return;
      setData(next);
      setHidden(false);
      setLoadError(null);
    } catch (e) {
      if (id !== latest.current) return;
      if (e instanceof ApiError && e.status === 404) setHidden(true);
      else setLoadError(`Could not load updates. ${msg(e)}`);
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = setInterval(() => !document.hidden && void load(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [load]);

  async function act(work: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (e) {
      setError(msg(e));
    } finally {
      setBusy(false);
    }
  }

  const read = (u: Update) => act(async () => {
    try {
      await api<void>("/read", write("POST", { event_id: u.id, revision: u.revision }));
    } finally {
      await load();
    }
  });

  const turnOff = () => act(async () => {
    setConfirmOff(false);
    await api<void>("", write("DELETE"));
    setRun(null);
    await load();
  });

  async function openRun(id: string) {
    wantedRun.current = id;
    setError(null);
    try {
      const next = await getWorkflowRun(id);
      if (wantedRun.current === id) setRun(next);
    } catch (e) {
      if (wantedRun.current === id) setError(`Could not open the result. ${msg(e)}`);
    }
  }

  if (hidden) return null;
  if (!data) return loadError ? <p role="alert" className="text-[13px] text-warn">{loadError}</p> : null;

  const settings = data.settings ?? null;
  const events = data.events ?? [];
  const digests = data.digests ?? [];
  const expired = data.status === "Expired";

  return (
    <section aria-label="Updates and digests" className="flex flex-col gap-2 text-[13px]">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-xs font-medium text-dim">Updates and digests{data.unread ? ` · ${data.unread} unread` : ""}</h3>
        {!editing ? (
          <div className="flex gap-1.5">
            <Button size="xs" variant="outline" disabled={busy} onClick={() => setEditing(true)}>{!settings ? "Set up" : expired ? "Renew" : "Edit"}</Button>
            {settings ? (
              <Button size="xs" variant="ghost" disabled={busy} onBlur={() => setConfirmOff(false)} onClick={() => (confirmOff ? void turnOff() : setConfirmOff(true))}>
                {confirmOff ? "Confirm turn off" : "Turn off"}
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>
      {!settings ? <p className="text-muted-foreground">Off. Optionally collect workflow and alert changes in one place, with scheduled digests.</p> : null}
      {settings && !expired ? <p className="text-xs text-muted-foreground">{describe(settings, data.channels ?? [])}</p> : null}
      {expired ? <p className="text-warn">Expired. Nothing new is collected or sent until you renew.</p> : null}
      {data.status === "Channel unavailable" ? <p className="text-warn">The ntfy channel was removed or disabled. Edit to choose another.</p> : null}
      {data.status === "Push failed" ? <p className="text-warn">A push could not be queued. It will be retried.</p> : null}
      {confirmOff ? <p className="text-xs text-warn">Turning off deletes these settings, updates and digests. Messages already queued may still send.</p> : null}
      {loadError ? <p role="alert" className="text-warn">{loadError}</p> : null}
      {error ? <p role="alert" className="text-warn">{error}</p> : null}

      {editing ? (
        <Setup
          channels={data.channels ?? []}
          current={settings}
          onSaved={(next) => {
            latest.current++;
            setData(next);
            setLoadError(null);
            setError(null);
            setEditing(false);
          }}
          onStale={() => void load()}
          onClose={() => setEditing(false)}
        />
      ) : null}

      {data.active && !events.length ? <p className="text-muted-foreground">No updates yet.</p> : null}
      {events.length ? (
        <ul aria-label="Grouped updates" className="flex flex-col divide-y">
          {(all ? events : events.slice(0, SHOWN)).map((u) => (
            <li key={u.id} className="flex flex-col gap-1 py-2">
              <div className="flex items-start gap-2">
                <p className={`min-w-0 flex-1 wrap-anywhere ${u.unread ? "font-medium" : ""}`}>{u.summary}</p>
                {u.unread ? <Button size="xs" variant="ghost" disabled={busy} aria-label={`Mark read: ${u.summary}`} onClick={() => void read(u)}>Mark read</Button> : null}
              </div>
              <p className="text-xs text-dim">{u.revision > 1 ? "Changed " : ""}{istTime(u.updated_at)}</p>
              <Links links={u.links} onRun={(id) => void openRun(id)} />
            </li>
          ))}
        </ul>
      ) : null}
      {events.length > SHOWN ? (
        <button type="button" onClick={() => setAll(!all)} className="self-start text-xs underline underline-offset-2">
          {all ? "Show fewer" : `Show ${events.length - SHOWN} more updates`}
        </button>
      ) : null}

      {digests.length ? (
        <details>
          <summary className="cursor-pointer text-xs font-medium text-dim">Digests ({digests.length})</summary>
          <div className="mt-1 flex flex-col gap-1">
            {digests.map((d) => (
              <details key={d.id} className="rounded-md border px-3 py-1.5">
                <summary className="cursor-pointer">{d.title} <span className="text-xs text-dim">{istTime(d.logical_at)}</span></summary>
                <ul className="mt-1 flex flex-col gap-1.5">
                  {d.items.map((item) => (
                    <li key={`${item.id}|${item.revision}`} className="flex flex-col gap-1">
                      <p className="wrap-anywhere">{item.summary}</p>
                      <Links links={item.links} onRun={(id) => void openRun(id)} />
                    </li>
                  ))}
                </ul>
                {d.total > d.items.length ? <p className="mt-1 text-xs text-muted-foreground">{d.total - d.items.length} more</p> : null}
              </details>
            ))}
          </div>
        </details>
      ) : null}

      {run ? (
        <div role="group" aria-label="Saved result" className="flex flex-col gap-2 rounded-md border p-3">
          <p className="flex items-center justify-between gap-2 font-medium">
            <span>{run.recipe?.title} · {istTime(run.logical_at)}</span>
            <Button size="xs" variant="ghost" onClick={() => { wantedRun.current = null; setRun(null); }}>Close result</Button>
          </p>
          <ResultView result={run.result} />
        </div>
      ) : null}
    </section>
  );
}

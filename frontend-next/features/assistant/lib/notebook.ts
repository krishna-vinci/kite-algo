import { randomId } from "@/lib/ids";
import { call, post, type Turn } from "@/features/assistant/lib/api";

export type Period = "day" | "week" | "month" | "year";
export type OutcomeInput = { mode: "paper" | "live"; trade_id: string; definition: string; met: boolean | null; comment: string };
export type Outcome = OutcomeInput & { strategy: string; setup_version: string | null; created_at: string };
/** A closing range check locked by the server when the note was created. Read only. */
export type Prediction = {
  range_pct: number; status: "pending" | "met" | "missed"; move_pct: number | null; previous_day: string | null; reason: string | null;
};
export type Note = {
  id: string; title: string; day: string; body: string; tags: string[]; version: number; created_at: string; updated_at: string;
  snapshots: Turn[];
  links: { id: string; title: string; version: number; stale: boolean }[];
  period?: Period | null;
  template?: { title: string; version: number } | null;
  outcomes: Outcome[];
  prediction?: Prediction | null;
  /** Period notes only. Sources were added or updated, or automatic scores changed, since the last update. */
  review_stale?: boolean;
};
export type NoteItem = Pick<Note, "id" | "day" | "title" | "version" | "tags" | "period">;
export type NoteQuery = { q: string; day: string };
export type NoteChange = { title?: string; body?: string; tags?: string[]; message_id?: string; append?: string; outcome?: OutcomeInput };
export type Send = (path: string, body: object) => Promise<Note>;

export const TITLE_MAX = 120;
export const BODY_MAX = 16000;
export const TAGS_MAX = 10;
export const TAG_MAX = 40;

const path = (id: string) => `notebook/${encodeURIComponent(id)}`;
export const noteHref = (id: string) => `/assistant?tab=research&note=${encodeURIComponent(id)}`;
export const errorText = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");
export const tagList = (text: string) => [...new Set(text.split(",").map((t) => t.trim()).filter(Boolean))];

/** Undefined when left empty, null when it is not 0.01 to 20 with up to two decimals. */
export function parseRange(text: string): number | null | undefined {
  const value = text.trim();
  if (!value) return undefined;
  const n = Number(value);
  return /^(\d+(\.\d{0,2})?|\.\d{1,2})$/.test(value) && n >= 0.01 && n <= 20 ? n : null;
}

export const getNote = (id: string) => call<Note>(path(id));
export function listNotes({ q, day }: NoteQuery, offset = 0) {
  const params = new URLSearchParams();
  if (q.trim()) params.set("q", q.trim());
  if (day) params.set("day", day);
  if (offset) params.set("offset", String(offset));
  const query = params.toString();
  return call<{ items: NoteItem[]; more: boolean }>(`notebook${query ? `?${query}` : ""}`);
}

/** Repeats the request id while a failed request is unchanged, so a retry after a lost reply cannot save twice. */
export function retrySafe(): Send {
  let key = "";
  let request_id = "";
  return async (to, body) => {
    const next = `${to} ${JSON.stringify(body)}`;
    if (next !== key) {
      key = next;
      request_id = randomId();
    }
    const note = await call<Note>(to, post({ request_id, ...body }));
    if (key === next) key = "";
    return note;
  };
}

/** After a failure the note is read again. `landed` tells a lost reply from a change made elsewhere. */
export async function changeNote(
  send: Send, note: Pick<Note, "id" | "version">, change: NoteChange, landed: (latest: Note) => boolean,
): Promise<{ note: Note; saved: boolean }> {
  try {
    return { note: await send(path(note.id), { version: note.version, ...change }), saved: true };
  } catch (e) {
    const latest = await getNote(note.id).catch(() => null);
    if (!latest || latest.version === note.version) throw e;
    return { note: latest, saved: landed(latest) };
  }
}

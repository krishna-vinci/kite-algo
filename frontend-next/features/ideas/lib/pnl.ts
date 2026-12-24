import { dayAndTime, isSameDay } from "@/lib/format";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";
import type { IdeaBook, IdeaDetail, IdeaRow, SetupRow } from "@/lib/strategy-ideas/types";

const markClock = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", timeStyle: "medium" });

export function markTime(value: string | null | undefined, now: Date) {
  if (!value || !isSameDay(value, now)) return dayAndTime(value, now);
  return markClock.format(new Date(value));
}

/** One server snapshot of one setup in one book. */
export type Mark = Pick<SetupRow, "id" | "mode" | "pnl_today" | "pnl_total" | "as_of">;

const markOf = (id: string, { mode, pnl_today, pnl_total, as_of }: Omit<Mark, "id">): Mark => ({ id, mode, pnl_today, pnl_total, as_of });

/** An undated snapshot is older than any dated one. */
function timeOf(value: string | null | undefined) {
  const time = Date.parse(value ?? "");
  return Number.isFinite(time) ? time : -Infinity;
}

const rowOf = (rows: StrategyRowV2[], id: string, mode: string) => rows.find((row) => row.strategy_id === id && row.mode === mode);

/** The newest snapshot of the same setup and book. The view's own one wins a tie. */
export function newestMark(own: Mark, others: Mark[]): Mark {
  return others.reduce(
    (best, item) => (item.id === own.id && item.mode === own.mode && timeOf(item.as_of) > timeOf(best.as_of) ? item : best),
    own,
  );
}

/**
 * The overview is shared by every view, so it wins unless the mark is strictly newer. A newer unknown amount stays unknown.
 * A reconciling overview must still hide unavailable amounts.
 */
export function setupPnl(row: StrategyRowV2, mark?: Mark) {
  if (mark?.id !== row.strategy_id || mark.mode !== row.mode ||
      row.pnl.today == null || row.pnl.total == null || mark.pnl_today === undefined || mark.pnl_total === undefined ||
      timeOf(mark.as_of) <= timeOf(row.pnl.as_of)) return row.pnl;
  return { today: mark.pnl_today, total: mark.pnl_total, as_of: mark.as_of ?? null };
}

/** The only setup of a book, null for an aggregate. An older server leaves it to the listed setups or to an idea with one setup. */
function soleSetupId(idea: IdeaRow, book: IdeaBook, setups: SetupRow[] = []): string | null {
  if (book.setup_count !== 1) return null;
  if (book.sole_setup_id !== undefined) return book.sole_setup_id;
  const own = setups.filter((setup) => setup.mode === book.mode);
  if (own.length === 1) return own[0].id;
  return idea.setup_count === 1 && idea.books?.length === 1 ? (idea.sole_setup_id ?? null) : null;
}

/** Snapshots in the strategies list. Aggregates are left out. */
export function listMarks(items: IdeaRow[]): Mark[] {
  return items.flatMap((idea) =>
    (idea.books ?? []).flatMap((book) => {
      const id = soleSetupId(idea, book);
      return id ? [markOf(id, book)] : [];
    }),
  );
}

/** Snapshots in one strategy's detail. A book with one setup speaks for that setup. */
export function detailMarks({ idea, setups }: Pick<IdeaDetail, "idea" | "setups">): Mark[] {
  return setups.map((setup) =>
    markOf(setup.id, idea.books?.find((book) => book.mode === setup.mode && soleSetupId(idea, book, setups) === setup.id) ?? setup),
  );
}

/** A single setup can refresh its whole book. Aggregates belong to the server. */
export function currentBook(idea: IdeaRow, book: IdeaBook, rows: StrategyRowV2[], marks: Mark[] = [], setups: SetupRow[] = []): IdeaBook {
  const id = soleSetupId(idea, book, setups);
  if (!id) return book;
  const mark = newestMark(markOf(id, book), marks);
  const row = rowOf(rows, id, book.mode);
  const pnl = row?.pnl ? setupPnl(row, mark) : { today: mark.pnl_today ?? null, total: mark.pnl_total ?? null, as_of: mark.as_of ?? null };
  if (pnl.as_of === book.as_of && pnl.today === book.pnl_today && pnl.total === book.pnl_total) return book;
  return {
    ...book, as_of: pnl.as_of, pnl_today: pnl.today, pnl_total: pnl.total,
    pnl_at_start: pnl.total == null || pnl.today == null ? null : pnl.total - pnl.today,
  };
}

/** One setup among several, with the same figures its own page shows. */
export function currentSetup(setup: SetupRow, rows: StrategyRowV2[]): SetupRow {
  const row = rowOf(rows, setup.id, setup.mode);
  if (!row?.pnl) return setup;
  const pnl = setupPnl(row, setup);
  return { ...setup, pnl_today: pnl.today, pnl_total: pnl.total, as_of: pnl.as_of };
}

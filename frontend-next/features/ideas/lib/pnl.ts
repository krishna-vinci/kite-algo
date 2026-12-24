import { dayAndTime, isSameDay } from "@/lib/format";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";
import type { IdeaBook, IdeaRow, SetupRow } from "@/lib/strategy-ideas/types";

const markClock = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", timeStyle: "medium" });

export function markTime(value: string | null | undefined, now: Date) {
  if (!value || !isSameDay(value, now)) return dayAndTime(value, now);
  return markClock.format(new Date(value));
}

type Mark = Pick<SetupRow, "id" | "mode" | "pnl_today" | "pnl_total" | "as_of">;

/** Pick one complete journal snapshot. A reconciling overview must still hide unavailable amounts. */
export function setupPnl(row: StrategyRowV2, mark?: Mark) {
  if (mark?.id === row.strategy_id && mark.mode === row.mode &&
      row.pnl.today != null && row.pnl.total != null && mark.pnl_today != null && mark.pnl_total != null &&
      mark.as_of && (!row.pnl.as_of || Date.parse(mark.as_of) >= Date.parse(row.pnl.as_of))) {
    return { today: mark.pnl_today, total: mark.pnl_total, as_of: mark.as_of };
  }
  return row.pnl;
}

/** A single setup can refresh its whole book. Aggregates belong to the server. */
export function currentBook(idea: IdeaRow, book: IdeaBook, rows: StrategyRowV2[]): IdeaBook {
  const id = idea.sole_setup_id;
  if (!id || idea.setup_count !== 1 || idea.books?.length !== 1 || book.setup_count !== 1 ||
      book.pnl_today == null || book.pnl_total == null) return book;
  const row = rows.find((item) => item.strategy_id === id && item.mode === book.mode);
  if (!row?.pnl) return book;
  const mark = setupPnl(row, { ...book, id });
  if (mark.as_of === book.as_of && mark.today === book.pnl_today && mark.total === book.pnl_total) return book;
  return {
    ...book, as_of: mark.as_of, pnl_today: mark.today, pnl_total: mark.total,
    pnl_at_start: mark.total == null || mark.today == null ? null : mark.total - mark.today,
  };
}

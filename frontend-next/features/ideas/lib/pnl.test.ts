import { describe, expect, it } from "vitest";

import { currentBook, currentSetup, detailMarks, listMarks, newestMark, setupPnl } from "@/features/ideas/lib/pnl";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";
import type { IdeaBook, IdeaRow, SetupRow } from "@/lib/strategy-ideas/types";

type Amounts = { today: number | null; total: number | null; as_of: string | null };

const amounts = (today: number | null, total: number | null, second: number | null): Amounts => ({
  today, total, as_of: second == null ? null : `2026-01-15T05:00:${String(second).padStart(2, "0")}Z`,
});
const fields = ({ today, total, as_of }: Amounts) => ({ pnl_today: today, pnl_total: total, as_of });

const row = (pnl: Amounts, mode = "live") => ({ strategy_id: "s1", mode, pnl }) as unknown as StrategyRowV2;
const book = (pnl: Amounts, over: Partial<IdeaBook> = {}): IdeaBook => ({ mode: "live", setup_count: 1, open_run_count: 0, state: "idle", ...fields(pnl), ...over });
const idea = (books: IdeaBook[], over: Partial<IdeaRow> = {}) => ({ id: "i1", setup_count: 1, sole_setup_id: "s1", books, ...over }) as unknown as IdeaRow;
const setup = (pnl: Amounts, over: Partial<SetupRow> = {}) => ({ id: "s1", mode: "live", ...fields(pnl), ...over }) as unknown as SetupRow;

/** What the list, the strategy page and the setup page show for one setup, from the same cache. */
function views({ list, detail, overview }: { list: Amounts; detail: Amounts; overview: Amounts }) {
  const listed = idea([book(list)]);
  const loaded = { idea: idea([book(detail)]), setups: [setup(detail)] };
  const rows = [row(overview)];
  const shown = ({ pnl_today, pnl_total, as_of }: IdeaBook) => ({ today: pnl_today, total: pnl_total, as_of });
  const { today, total, as_of } = setupPnl(rows[0], newestMark(detailMarks(loaded)[0], listMarks([listed])));
  return [
    shown(currentBook(listed, listed.books![0], rows, detailMarks(loaded))),
    shown(currentBook(loaded.idea, loaded.idea.books![0], rows, listMarks([listed]), loaded.setups)),
    { today, total, as_of },
  ];
}

describe("one setup in every view", () => {
  const a = amounts(1, 10, 1);
  const b = amounts(2, 20, 2);
  const c = amounts(3, 30, 3);

  it.each([
    ["list", { list: c, detail: a, overview: b }, c],
    ["detail", { list: a, detail: c, overview: b }, c],
    ["overview", { list: a, detail: b, overview: c }, c],
    ["overview on a tie", { list: amounts(7, 70, 3), detail: amounts(8, 80, 3), overview: c }, c],
    ["newer overview over an older unknown", { list: amounts(null, null, 1), detail: amounts(null, null, null), overview: c }, c],
    ["newer unknown", { list: amounts(null, null, 3), detail: a, overview: b }, amounts(null, null, 3)],
    ["reconciling overview", { list: c, detail: c, overview: amounts(null, null, 2) }, amounts(null, null, 2)],
  ])("shows the %s", (_, sources, expected) => {
    expect(views(sources)).toEqual([expected, expected, expected]);
  });
});

describe("an idea with one setup in each mode", () => {
  const live = book(amounts(1, 10, 1), { sole_setup_id: "s1" });
  const paper = book(amounts(2, 20, 5), { mode: "paper", sole_setup_id: "s2" });
  const mixed = idea([live, paper], { setup_count: 2, sole_setup_id: null });
  const rows = [row(amounts(3, 30, 3))];

  it("refreshes each book from its own setup in every view", () => {
    const setups = [setup(amounts(1, 10, 1)), setup(amounts(2, 20, 5), { id: "s2", mode: "paper" })];
    const marks = listMarks([mixed]);
    expect(marks.map(({ id, mode }) => [id, mode])).toEqual([["s1", "live"], ["s2", "paper"]]);
    expect(detailMarks({ idea: mixed, setups })).toEqual(marks);
    const listed = currentBook(mixed, live, rows);
    expect(listed).toMatchObject(fields(amounts(3, 30, 3)));
    expect(currentBook(mixed, live, rows, marks, setups)).toEqual(listed);
    expect(setupPnl(rows[0], newestMark(detailMarks({ idea: mixed, setups })[0], marks))).toEqual(amounts(3, 30, 3));
    expect(currentBook(mixed, paper, rows, marks, setups)).toBe(paper);
  });

  it("keeps the server's book when the setup is null, not reported or one of several", () => {
    for (const over of [{ sole_setup_id: null }, { sole_setup_id: undefined }, { setup_count: 2 }]) {
      const kept = { ...live, ...over };
      const parent = { ...mixed, books: [kept, paper] };
      expect(currentBook(parent, kept, rows)).toBe(kept);
      expect(listMarks([parent]).map((mark) => mark.id)).toEqual(["s2"]);
    }
  });
});

describe("aggregates and other books", () => {
  it("never changes a total that covers several setups", () => {
    const total = book(amounts(5, 50, 1), { setup_count: 2 });
    const parent = idea([total], { setup_count: 2, sole_setup_id: null });
    const setups = [setup(amounts(1, 10, 1)), setup(amounts(4, 40, 1), { id: "s2" })];
    const rows = [row(amounts(9, 90, 9))];
    expect(currentBook(parent, total, rows, detailMarks({ idea: parent, setups }), setups)).toBe(total);
    expect(listMarks([parent])).toEqual([]);
    expect(currentSetup(setups[0], rows)).toMatchObject({ pnl_today: 9, pnl_total: 90 });
    expect(currentSetup(setups[1], rows)).toBe(setups[1]);
  });

  it("does not take amounts from the other mode", () => {
    const own = book(amounts(1, 10, 1));
    const practice = row(amounts(9, 90, 9), "paper");
    expect(currentBook(idea([own]), own, [practice])).toBe(own);
    expect(currentSetup(setup(amounts(1, 10, 1)), [practice])).toMatchObject({ pnl_total: 10 });
    expect(setupPnl(practice, setup(amounts(1, 10, 30)))).toBe(practice.pnl);
  });
});

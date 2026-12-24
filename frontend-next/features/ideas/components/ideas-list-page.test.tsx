import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { IdeasListPage } from "@/features/ideas/components/ideas-list-page";
import type { IdeaBook, IdeaRow } from "@/lib/strategy-ideas/types";

const state = vi.hoisted(() => ({
  search: "",
  ideas: {} as Record<string, unknown>,
  approvals: {} as Record<string, unknown>,
  marks: [] as unknown[],
}));

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(state.search) }));
vi.mock("next/link", async () => {
  const react = await import("react");
  return { default: ({ children, ...props }: React.ComponentProps<"a">) => react.createElement("a", props, children) };
});
vi.mock("@/features/ideas/hooks/use-ideas", () => ({ useIdeas: () => state.ideas, useCachedMarks: () => state.marks }));
vi.mock("@/features/strategies/hooks/use-strategies-v2", () => ({ useStrategiesV2: () => state.approvals }));
vi.mock("@/lib/owner/queries", () => ({ useNow: () => new Date("2026-01-15T06:00:00Z") }));

const book = (over: Partial<IdeaBook> = {}): IdeaBook => ({
  mode: "live", setup_count: 1, open_run_count: 0, pnl_today: 100, pnl_total: 200, as_of: "2026-01-15T05:00:00Z", state: "idle", ...over,
});

/** The unscoped totals are deliberately loud, so any use of them fails a test. */
const idea = (over: Partial<IdeaRow> = {}): IdeaRow => ({
  id: "idea_1", name: "Synthetic one", kind: "options", structure: null, notes: null, status: "active", created_at: "", updated_at: "",
  setup_count: 1, open_run_count: 0, pnl_today: 777777, pnl_total: 888888, win_rate: 0.5, state: "idle", ...over,
});

function show(items: IdeaRow[]) {
  state.ideas = { data: { items }, isLoading: false, isError: false, refetch: vi.fn() };
  const html = renderToStaticMarkup(createElement(IdeasListPage));
  expect(html).not.toContain("7,77,777");
  expect(html).not.toContain("8,88,888");
  return html;
}

/** The markup of one labelled section. */
const section = (html: string, label: string) => html.split(`<section aria-label="${label}"`)[1]?.split("</section>")[0] ?? "";

beforeEach(() => {
  state.search = "";
  state.marks = [];
  state.approvals = { data: { strategies: [] }, isError: false };
});

describe("strategies list", () => {
  const mixed = idea({ books: [book({ mode: "paper", pnl_today: -300, pnl_total: 4000 }), book({ pnl_today: 1200, pnl_total: -500 })] });

  it("uses the latest complete same-mode setup snapshot and its timestamp for a sole book", () => {
    const item = idea({ sole_setup_id: "s", books: [book({ mode: "paper", open_run_count: 1 })] });
    const pnl = { as_of: "2026-01-15T05:00:13Z", today: -6.5, total: 93.5 };
    const row = { strategy_id: "s", mode: "paper", pnl };
    const render = (rows: unknown[]) => {
      state.approvals = { data: { strategies: rows } };
      return section(show([item]), "Practice");
    };
    const html = render([row]);
    expect(html).toContain("−₹6.50");
    expect(html).toContain("+₹93.50");
    expect(html).toContain("As of 10:30:13");
    expect(render([{ ...row, mode: "live" }])).toContain("+₹200");
    expect(render([{ ...row, pnl: { ...pnl, as_of: "2026-01-15T04:59:59Z" } }])).toContain("+₹200");
    expect(render([{ ...row, pnl: { ...pnl, today: null, total: null } }])).toContain("Not available");
  });

  it("keeps the newest amounts after a failed overview refresh and after visiting the strategy", () => {
    const item = idea({ sole_setup_id: "s", books: [book({ open_run_count: 1 })] });
    const pnl = { as_of: "2026-01-15T05:00:13Z", today: -6.5, total: 93.5 };
    state.approvals = { data: { strategies: [{ strategy_id: "s", mode: "live", pnl }] }, isError: true };
    const failed = section(show([item]), "Real money");
    expect(failed).toContain("+₹93.50");
    expect(failed).toContain("As of 10:30:13");
    state.marks = [{ id: "s", mode: "live", pnl_today: 5, pnl_total: 105, as_of: "2026-01-15T05:00:20Z" }];
    const visited = section(show([item]), "Real money");
    expect(visited).toContain("+₹105");
    expect(visited).toContain("As of 10:30:20");
  });

  it("refreshes each mode of a mixed strategy from its own setup and still links to the strategy", () => {
    const item = idea({ setup_count: 2, sole_setup_id: null, books: [
      book({ sole_setup_id: "s1" }),
      book({ mode: "paper", sole_setup_id: "s2", pnl_total: 4000 }),
    ] });
    const at = "2026-01-15T05:00:13Z";
    state.approvals = { data: { strategies: [
      { strategy_id: "s1", mode: "live", pnl: { today: -6.5, total: 93.5, as_of: at } },
      { strategy_id: "s2", mode: "paper", pnl: { today: null, total: null, as_of: at } },
    ] }, isError: false };
    const html = show([item]);
    expect(section(html, "Real money")).toContain("+₹93.50");
    expect(section(html, "Practice")).toContain("Not available");
    expect(section(html, "Practice")).not.toContain("₹");
    expect(html).toContain('href="/strategies/ideas/idea_1"');
    expect(html).not.toContain('href="/strategies/s1');
    expect(html).not.toContain('href="/strategies/s2');
  });

  it("opens a sole setup by ID and keeps the filter without guessing from names", () => {
    state.search = "mode=paper";
    const one = idea({ books: [book({ mode: "paper" })], sole_setup_id: "setup/1" });
    expect(show([one])).toContain('href="/strategies/setup%2F1?idea=idea_1&amp;fromMode=paper"');
    expect(show([{ ...one, sole_setup_id: undefined }])).toContain('href="/strategies/ideas/idea_1?fromMode=paper"');
    expect(show([{ ...mixed, sole_setup_id: "wrong" }])).not.toContain("/strategies/wrong");
  });

  it("shows a mixed strategy once per book, Real money first", () => {
    const html = show([mixed]);
    const real = section(html, "Real money");
    const practice = section(html, "Practice");
    expect(real).toContain("+₹1,200");
    expect(real).toContain("−₹500");
    expect(real).not.toContain("₹4,000");
    expect(practice).toContain("−₹300");
    expect(practice).toContain("+₹4,000");
    expect(practice).not.toContain("₹1,200");
    expect(html.indexOf('aria-label="Real money"')).toBeLessThan(html.indexOf('aria-label="Practice"'));
    expect(real).toContain('href="/strategies/ideas/idea_1"');
  });

  it.each([
    ["mode=paper", "Practice", "Real money"],
    ["mode=live", "Real money", "Practice"],
  ])("respects ?%s", (search, shown, hidden) => {
    state.search = search;
    const html = show([mixed]);
    expect(section(html, shown)).not.toBe("");
    expect(section(html, hidden)).toBe("");
    expect(html).toContain("Show all");
  });

  it("ignores an unknown mode in the address", () => {
    state.search = "mode=other";
    const html = show([mixed]);
    expect(section(html, "Real money")).not.toBe("");
    expect(section(html, "Practice")).not.toBe("");
  });

  it("says an unknown amount is not available and keeps a real zero", () => {
    const real = section(show([idea({ books: [book({ pnl_today: null, pnl_total: 0 })] })]), "Real money");
    expect(real).toContain("Not available");
    expect(real.match(/₹/g)).toHaveLength(1);
    expect(real).toContain("₹0");
  });

  it.each<{ name: string; books: IdeaBook[] | undefined }>([
    { name: "absent", books: undefined },
    { name: "empty", books: [] },
  ])("shows no money when books are $name", ({ books }) => {
    const html = show([idea({ books })]);
    expect(html).not.toContain("₹");
    expect(section(html, "Other strategies")).toContain("Real or Practice not reported");
    expect(section(html, "Real money")).toContain("None confirmed");
  });

  it("dates figures that are not from today", () => {
    expect(show([idea({ books: [book()] })])).not.toContain("As of");
    expect(show([idea({ books: [book({ as_of: "2026-01-12T09:00:00Z" })] })])).toContain("As of Mon 12 Jan");
  });

  it("folds archived strategies away unless one has an open trade", () => {
    const closed = show([idea({ status: "archived", books: [book({ mode: "paper" })] })]);
    expect(closed).toContain("Archived (1)");
    expect(closed).not.toMatch(/<details[^>]* open/);
    const open = show([idea({ status: "archived", open_run_count: 1, books: [book({ open_run_count: 1 })] })]);
    expect(open).toMatch(/<details[^>]* open/);
    expect(open).toContain("still has open trades");
  });

  it("keeps approvals reachable, also when they could not be read", () => {
    state.approvals = { data: { strategies: [{ pending_approval: { request_id: "r1" } }, { pending_approval: null }] }, isError: false };
    expect(show([mixed])).toContain("1 to approve");
    state.approvals = { data: undefined, isError: true };
    expect(show([mixed])).toContain("Check approvals");
  });

  it("does not count a request that can no longer be approved", () => {
    state.approvals = { data: { strategies: [{ pending_approval: { request_id: "r1" }, blocked_approvals: { r1: "The run stopped." } }] }, isError: false };
    expect(show([mixed])).not.toContain("to approve");
  });

  it("shows the problem and the approval of an open book, each in its own section", () => {
    const html = show([idea({ books: [
      book({ state: "open", open_run_count: 1, approvals_waiting: 1, needs_attention: 1, authorization_mode: "approval_based" }),
      book({ mode: "paper", state: "running" }),
    ] })]);
    const real = section(html, "Real money");
    for (const text of ["Needs you", "Open", "Needs approval", "Approval-based"]) expect(real).toContain(text);
    const practice = section(html, "Practice");
    expect(practice).toContain("Running");
    expect(practice).not.toContain("Needs");
  });

  describe("problems from the overview", () => {
    const row = (over: Record<string, unknown>) => ({
      strategy_id: "hs_1", name: "Setup A", mode: "live", tab: "active", pending_approval: null,
      needs_action: { code: "EXIT_STUCK", text: "The exit has not finished." }, ...over,
    });
    const real = row({});
    const practice = row({ strategy_id: "hs_2", name: "Setup B", mode: "paper" });

    it("shows cause, mode and a direct link above the lists, Real money first", () => {
      state.approvals = { data: { strategies: [practice, real] }, isError: false };
      const html = show([mixed]);
      const needs = section(html, "Needs you");
      for (const text of ["Exit stuck", "The exit has not finished.", 'href="/strategies/hs_1"', 'href="/strategies/hs_2"']) expect(needs).toContain(text);
      expect(needs.indexOf("Setup A")).toBeLessThan(needs.indexOf("Setup B"));
      expect(html.indexOf('aria-label="Needs you"')).toBeLessThan(html.indexOf('aria-label="Real money"'));
    });

    it("never hides a real-money problem behind the Practice filter", () => {
      state.approvals = { data: { strategies: [practice, real] }, isError: false };
      state.search = "mode=paper";
      expect(section(show([mixed]), "Needs you")).toContain("Setup A");
      state.search = "mode=live";
      expect(section(show([mixed]), "Needs you")).not.toContain("Setup B");
    });

    it("does not call a test-only setup Practice", () => {
      state.approvals = { data: { strategies: [row({ mode: "dry_run" })] }, isError: false };
      const needs = section(show([mixed]), "Needs you");
      expect(needs).toContain("Test only");
      expect(needs).not.toContain("Practice");
    });

    it("stays on screen when the strategies could not be loaded", () => {
      state.approvals = { data: { strategies: [real] }, isError: false };
      state.ideas = { data: undefined, isLoading: false, isError: true, refetch: vi.fn() };
      const html = renderToStaticMarkup(createElement(IdeasListPage));
      expect(html).toContain("Could not load your strategies");
      expect(section(html, "Needs you")).toContain("Exit stuck");
    });

    it("says so when problems could not be checked", () => {
      state.approvals = { data: undefined, isError: true };
      expect(show([mixed])).toContain("Could not check for problems and approvals");
    });
  });

  it("marks the current mode in the mode links", () => {
    state.search = "mode=live";
    const html = show([mixed]);
    const nav = html.split('<nav aria-label="Show strategies"')[1].split("</nav>")[0];
    expect(nav.match(/aria-current="page"/g)).toHaveLength(1);
    expect(nav).toMatch(/<a [^>]*aria-current="page"[^>]*>Real money</);
    expect(nav).toContain('href="/strategies"');
    expect(nav).toContain('href="/strategies?mode=paper"');
  });

  it("puts problems, approvals and open trades first among 20 strategies", () => {
    const quiet = Array.from({ length: 17 }, (_, index) => idea({ id: `q${index}`, name: `Quiet ${index}`, books: [book()] }));
    const html = show([
      ...quiet,
      idea({ id: "o", name: "Has open", books: [book({ state: "open", open_run_count: 2 })] }),
      idea({ id: "a", name: "Has approval", books: [book({ state: "waiting" })] }),
      idea({ id: "p", name: "Has problem", books: [book({ needs_attention: 1 })] }),
    ]);
    const real = section(html, "Real money");
    const order = ["Has problem", "Has approval", "Has open", "Quiet 0", "Quiet 16"].map((name) => real.indexOf(name));
    expect(order[0]).toBeGreaterThan(-1);
    expect(order).toEqual([...order].sort((a, b) => a - b));
    expect(real.match(/<li/g)).toHaveLength(20);
    expect(real).toContain("2 open");
  });

  it("says there are no strategies without inventing figures", () => {
    const html = show([]);
    expect(html).toContain("No active strategies");
    expect(html).toContain("New strategy");
    expect(html).not.toContain("₹");
  });

  it("opens the archive when an archived strategy has a problem", () => {
    const html = show([idea({ status: "archived", state: "archived", books: [book({ needs_attention: 1 })] })]);
    expect(html).toMatch(/<details[^>]* open/);
    expect(html).toContain(", needs you");
  });

  it("warns when a refresh failed but older figures remain", () => {
    state.ideas = { data: { items: [mixed] }, isLoading: false, isError: true, refetch: vi.fn() };
    expect(renderToStaticMarkup(createElement(IdeasListPage))).toContain("These figures may be old");
  });
});

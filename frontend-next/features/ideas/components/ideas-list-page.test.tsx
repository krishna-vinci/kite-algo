import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { IdeasListPage } from "@/features/ideas/components/ideas-list-page";
import type { IdeaBook, IdeaRow } from "@/lib/strategy-ideas/types";

const state = vi.hoisted(() => ({
  search: "",
  ideas: {} as Record<string, unknown>,
  approvals: {} as Record<string, unknown>,
}));

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(state.search) }));
vi.mock("next/link", async () => {
  const react = await import("react");
  return { default: ({ children, ...props }: React.ComponentProps<"a">) => react.createElement("a", props, children) };
});
vi.mock("@/features/ideas/hooks/use-ideas", () => ({ useIdeas: () => state.ideas }));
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
  state.approvals = { data: { strategies: [] }, isError: false };
});

describe("strategies list", () => {
  const mixed = idea({ books: [book({ mode: "paper", pnl_today: -300, pnl_total: 4000 }), book({ pnl_today: 1200, pnl_total: -500 })] });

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

  it("warns when a refresh failed but older figures remain", () => {
    state.ideas = { data: { items: [mixed] }, isLoading: false, isError: true, refetch: vi.fn() };
    expect(renderToStaticMarkup(createElement(IdeasListPage))).toContain("These figures may be old");
  });
});

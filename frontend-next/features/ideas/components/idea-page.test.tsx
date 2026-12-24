import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import { IdeaPage } from "@/features/ideas/components/idea-page";
import type { CompareRow, IdeaBook, IdeaDetail, IdeaRow, SetupRow } from "@/lib/strategy-ideas/types";

const state = vi.hoisted(() => ({ query: {} as Record<string, unknown>, live: {} as Record<string, unknown>, list: {} as Record<string, unknown> }));

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams() }));
vi.mock("next/link", async () => {
  const react = await import("react");
  return { default: ({ children, ...props }: React.ComponentProps<"a">) => react.createElement("a", props, children) };
});
vi.mock("@/features/ideas/hooks/use-ideas", () => ({
  useIdea: () => state.query,
  useIdeas: () => state.list,
  usePatchIdea: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));
vi.mock("@/features/strategies/hooks/use-strategies-v2", () => ({ useStrategiesV2: () => state.live }));
vi.mock("@/lib/owner/queries", () => ({ useNow: () => new Date("2026-01-15T06:00:00Z") }));

const book = (over: Partial<IdeaBook> = {}): IdeaBook => ({
  mode: "live", setup_count: 1, open_run_count: 0, pnl_today: 100, pnl_total: 200, as_of: "2026-01-15T05:00:00Z", state: "idle", ...over,
});

const setup = (over: Partial<SetupRow> = {}): SetupRow => ({
  id: "hs_1", label: "Setup A", underlying: "NIFTY", entry: { kind: "time", at: "09:20" }, exits: null, lots: 1, mode: "live",
  trades: 4, win_rate: 0.5, net: 60, state: "idle", open_run: null, next_run_at: null, pnl_today: 11, pnl_total: 22, ...over,
});

const compare = (setup_id: string, net: number): CompareRow => ({
  setup_id, trades: 4, wins: 2, win_rate: 0.5, net, expectancy: 15, max_drawdown: 30, equity_curve: { per_trade: [], per_day: [] },
});

function show({ books, setups, rows = [], idea = {} }: { books?: IdeaBook[]; setups: SetupRow[]; rows?: CompareRow[]; idea?: Partial<IdeaRow> }) {
  const detail = {
    idea: {
      id: "idea_1", name: "Synthetic one", kind: "options", structure: null, notes: null, status: "active", created_at: "", updated_at: "",
      setup_count: setups.length, open_run_count: 0, pnl_today: 777777, pnl_total: 888888, win_rate: 0.5, state: "idle", books, ...idea,
    },
    setups,
    compare: rows,
    // Mixed figures the page must not show.
    performance: { trades: 99, win_rate: 0.5, expectancy: 666666, max_drawdown: 666666, net: 666666 },
  } as unknown as IdeaDetail;
  state.query = { data: detail, isLoading: false, isError: false, refetch: vi.fn() };
  const html = renderToStaticMarkup(createElement(IdeaPage, { ideaId: "idea_1" }));
  for (const mixed of ["7,77,777", "8,88,888", "6,66,666"]) expect(html).not.toContain(mixed);
  return html;
}

const section = (html: string, label: string) => html.split(`<section aria-label="${label}"`)[1]?.split("</section>")[0] ?? "";

describe("strategy page", () => {
  it("refreshes a sole book from the overview without replacing aggregate amounts", () => {
    state.live = { data: { strategies: [{ strategy_id: "hs_1", mode: "live",
      pnl: { today: -6.5, total: 93.5, as_of: "2026-01-15T05:00:13Z" } }] } };
    try {
      const html = show({ idea: { sole_setup_id: "hs_1" }, books: [book()], setups: [setup()] });
      expect(html).toContain("−₹6.50");
      expect(html).toContain("+₹93.50");
      expect(html).toContain("As of 10:30:13");
      // The total stays the server's. The setup row matches its own page and shows its own time.
      const group = show({ books: [book({ setup_count: 2 })], setups: [setup(), setup({ id: "hs_2", pnl_total: 33 })] });
      const [totals, rows] = group.split('aria-label="Real money setups"');
      expect(totals).toContain("+₹200");
      expect(totals).toContain("As of 10:30:00");
      expect(totals).not.toContain("+₹93.50");
      expect(rows).toContain("+₹93.50");
      expect(rows).toContain("As of 10:30:13");
      expect(rows).toContain("+₹33<");
    } finally {
      state.live = {};
    }
  });

  it("refreshes the only setup of each mode and keeps the last amounts after a failed refresh", () => {
    state.live = { isError: true, refetch: vi.fn(), data: { strategies: [{ strategy_id: "hs_1", mode: "live",
      pnl: { today: -6.5, total: 93.5, as_of: "2026-01-15T05:00:13Z" } }] } };
    try {
      const html = show({
        books: [book(), book({ mode: "paper", pnl_total: 9000 })],
        setups: [setup(), setup({ id: "hs_2", label: "Setup B", mode: "paper" })],
      });
      expect(section(html, "Real money")).toContain("+₹93.50");
      expect(section(html, "Real money")).toContain("As of 10:30:13");
      expect(section(html, "Practice")).toContain("+₹9,000");
    } finally {
      state.live = {};
    }
  });

  it("does not step back from a newer figure in the cached list", () => {
    const listed = { id: "idea_1", setup_count: 1, sole_setup_id: "hs_1", books: [book({ pnl_total: 250, as_of: "2026-01-15T05:00:20Z" })] };
    state.list = { data: { items: [listed] } };
    try {
      const html = show({ books: [book()], setups: [setup()] });
      expect(html).toContain("+₹250");
      expect(html).toContain("As of 10:30:20");
    } finally {
      state.list = {};
    }
  });

  it("distinguishes the opening loss from the current total", () => {
    const html = show({
      books: [book({ mode: "paper", pnl_at_start: -300.25, pnl_today: 700.75, pnl_total: 400.50 })],
      setups: [setup({ mode: "paper" })],
    });
    expect(html).toContain("Started at −₹300.25");
    expect(html).toContain("+₹700.75");
    expect(html).toContain("+₹400.50");
  });

  it("keeps Real money and Practice apart, comparison included", () => {
    const html = show({
      books: [book({ pnl_total: 1500 }), book({ mode: "paper", pnl_total: 9000 })],
      setups: [setup(), setup({ id: "hs_2", label: "Setup B", mode: "paper" })],
      rows: [compare("hs_1", 61), compare("hs_2", 62)],
    });
    const real = section(html, "Real money");
    const practice = section(html, "Practice");
    expect(real).toContain("+₹1,500");
    expect(real).toContain("+₹61");
    expect(real).not.toContain("Setup B");
    expect(practice).toContain("+₹9,000");
    expect(practice).toContain("+₹62");
    expect(practice).not.toContain("Setup A");
    expect(html).not.toContain(">Best<");
  });

  it("shows money per setup only when the section has several", () => {
    const one = show({ books: [book()], setups: [setup()] });
    expect(one).toContain("+₹200");
    expect(one).not.toContain("+₹22<");
    const two = show({ books: [book({ setup_count: 2 })], setups: [setup(), setup({ id: "hs_2", label: "Setup B", pnl_total: 33 })] });
    expect(two).toContain("+₹22<");
    expect(two).toContain("+₹33<");
    expect(two).toContain("Compare setups");
  });

  it("labels closed-trade results as after charges and marks the best setup", () => {
    const html = show({
      books: [book({ setup_count: 2 })],
      setups: [setup(), setup({ id: "hs_2", label: "Setup B" })],
      rows: [compare("hs_1", 61), compare("hs_2", 62)],
    });
    expect(html).toContain("Closed trades only, after charges");
    expect(html).toContain("Before charges");
    expect(html).toContain(">Best<");
  });

  it("makes no total up for an older server", () => {
    const html = show({ setups: [setup({ pnl_today: undefined, pnl_total: undefined })] });
    const real = section(html, "Real money");
    expect(real).toContain("Real money total is not available");
    expect(real.split("<details")[0]).not.toContain("₹");
    expect(real).toContain("Not available");
  });

  it("does not call an unknown mode Practice", () => {
    const html = show({ books: [], setups: [setup({ mode: "test_only" })] });
    expect(section(html, "Practice")).toBe("");
    const unknown = section(html, "Mode not known");
    expect(unknown).toContain("Setup A");
    expect(unknown).not.toContain("₹");
  });

  it("links to the setup and to approvals when one is waiting", () => {
    const html = show({ books: [book()], setups: [setup({ state: "waiting", entry: { kind: "one_off" } })] });
    expect(html).toContain('href="/strategies/hs_1?idea=idea_1"');
    expect(html).toContain("Needs approval");
    expect(html).toContain('href="/strategies/approvals"');
  });

  it("does not call a busy run an approval", () => {
    const html = show({ books: [book({ state: "running" })], setups: [setup({ state: "running", needs_approval: false })] });
    expect(html).toContain("Running");
    expect(html).not.toContain("Needs approval");
    expect(html).not.toContain("Review approvals");
  });

  it("shows the problem, the open trade and the approval together, with the cause and the mode", () => {
    const html = show({
      books: [book()],
      setups: [setup({
        state: "open", needs_approval: true, authorization_mode: "autonomous",
        open_run: { id: "t", option_run_id: null, opened_at: null, net: 1 },
        attention: { code: "FAILED_WITH_OPEN_POSITION", text: "The run failed while the strategy still holds positions." },
      })],
    });
    for (const text of ["Run failed", "Open", "Needs approval", "still holds positions", "Autonomous mode", "Needs you"]) expect(html).toContain(text);
  });

  it("explains a paused setup and never offers approvals for a stale request", () => {
    const paused = show({ books: [book()], setups: [setup({ state: "paused", state_reason: "The schedule is paused. Resume it to run again." })] });
    expect(paused).toContain("Resume it to run again.");
    const stale = show({ books: [book()], setups: [setup({ needs_approval: false, attention: { code: "APPROVAL_STALE", text: "Reject it." } })] });
    expect(stale).toContain("Approval stale");
    expect(stale).not.toContain("Review approvals");
  });

  it("adds a stuck exit from the live row only for the same book", () => {
    const row = { strategy_id: "hs_1", tab: "active", needs_action: { code: "EXIT_STUCK", text: "The exit has not finished." } };
    try {
      state.live = { data: { strategies: [{ ...row, mode: "paper" }] } };
      expect(show({ books: [book()], setups: [setup()] })).not.toContain("Exit stuck");
      state.live = { data: { strategies: [{ ...row, mode: "live" }] } };
      expect(show({ books: [book()], setups: [setup()] })).toContain("Exit stuck");
    } finally {
      state.live = {};
    }
  });

  it("shows a sole setup once, with the book's figures", () => {
    const real = section(show({ books: [book({ pnl_today: 0, pnl_total: null })], setups: [setup()] }), "Real money").split("<details")[0];
    expect(real).not.toContain("<dl");
    expect(real).toContain("₹0");
    expect(real).toContain("Not available");
    expect(real).not.toContain("+₹11<");
  });

  it("keeps the book total apart when the server counts more setups than it lists", () => {
    const real = section(show({ books: [book({ setup_count: 2 })], setups: [setup()] }), "Real money");
    expect(real).toContain("<dl");
    expect(real).toContain("+₹200");
    expect(real).toContain("+₹22<");
  });

  it("lists the setup with a problem first", () => {
    const html = show({
      books: [book({ setup_count: 2 })],
      setups: [setup(), setup({ id: "hs_2", label: "Setup B", attention: { code: "RUN_FAILED", text: "The run failed." } })],
    });
    const list = html.split('aria-label="Real money setups"')[1].split("</ul>")[0];
    expect(list.indexOf("Setup B")).toBeLessThan(list.indexOf("Setup A"));
  });

  it("says so when stuck exits could not be checked", () => {
    try {
      state.live = { isError: true, refetch: vi.fn() };
      expect(show({ books: [book()], setups: [setup()] })).toContain("Could not check for stuck exits");
    } finally {
      state.live = {};
    }
  });

  it("keeps the main action and the menu", () => {
    const options = show({ books: [book()], setups: [setup()] });
    expect(options).toContain("New run");
    expect(options).toContain('aria-label="More actions"');
    const code = show({ books: [book()], setups: [setup()], idea: { kind: "code" } });
    expect(code).toContain("tab=advanced#strategy-code");
  });
});

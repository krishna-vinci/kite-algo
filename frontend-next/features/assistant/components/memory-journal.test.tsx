import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AskJournal } from "@/features/assistant/components/journal-ask";
import { MemoryTab } from "@/features/assistant/components/memory";

vi.mock("@/features/assistant/components/assistant-provider", () => ({
  useAssistant: () => ({ status: { memory: true, watches: false }, prefs: [], refreshPrefs: undefined }),
}));

const NOW = "2026-12-21T04:42:00Z";
const reply = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body)));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("memory approval", () => {
  const item = (id: string, status: "saved" | "suggested", revoked = false) => ({
    id, kind: "lesson", text: "Watch events", scope: "ALL", source_id: "", created_at: NOW, status, revoked, citations: [], synced: false,
  });
  const memory = (entry: object) => ({ items: [entry], pending_cleanup: 0, remote_enabled: false, warning: null });

  it("withdraws approval, then approves again only on an explicit press", async () => {
    const fetchMock = vi.fn((url: string, init: RequestInit = {}) => {
      if (!init.method) return reply(memory(item("m1", "saved")));
      if (url.endsWith("/m1/revoke")) return reply(memory(item("rv1", "suggested", true)));
      return reply(memory(item("rv1", "saved")));
    });
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<MemoryTab />);

    await user.click(await screen.findByRole("button", { name: "Withdraw approval" }));
    const withdrawn = await screen.findByRole("region", { name: "Withdrawn, not recalled" });
    expect(within(withdrawn).getByRole("button", { name: "Forget" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Approve and save" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith("/approve"))).toHaveLength(0);

    await user.click(within(withdrawn).getByRole("button", { name: "Still valid, approve again" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Withdrawn, not recalled" })).toBeNull());
    expect(screen.getByRole("button", { name: "Withdraw approval" })).toBeTruthy();
  });
});

describe("strategy comparison", () => {
  it("fills an example without conflicting fields and keeps unknown results unknown", async () => {
    const side = {
      label: "Straddle", settled: 2, wins: 2, losses: 0, flat: 0, win_rate: 1, net: 150, gross: 170, charges: 20, average: 75,
      avg_win: 75, avg_loss: null, max_drawdown: 0, worst: 50, excluded: {}, uncosted: 0,
    };
    const none = {
      ...side, label: "Strangle", settled: 0, wins: 0, win_rate: null, net: null, gross: null, charges: null, average: null,
      avg_win: null, max_drawdown: null, worst: null, excluded: { open: 1 },
    };
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => ReturnType<typeof reply>>(() => reply({
      summary: "Summary", trades: [], analysis: [side, none], card: { title: "Facts", as_of: NOW, source: "Journal", warnings: [], rows: [] },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<AskJournal defaultMode="paper" initial={{ date: "2026-12-01", strategy: "iron", trade_id: "t1" }} />);
    await user.click(screen.getByRole("button", { name: "Straddle and strangle" }));
    expect(fetchMock).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Ask Journal" }));

    const table = await screen.findByRole("table", { name: "Strategy results" });
    expect(JSON.parse(fetchMock.mock.calls[0][1]!.body as string)).toEqual({
      mode: "paper", period: "day", question: "Compare straddle and strangle this month",
    });
    expect(within(table).getByRole("row", { name: "Net after charges ₹150 Unknown" })).toBeTruthy();
    expect(within(table).getByRole("row", { name: "Average loss No losses Unknown" })).toBeTruthy();
    expect(within(table).getByRole("row", { name: "Excluded None 1 open" })).toBeTruthy();
  });
});

describe("journal follow-ups", () => {
  it("keeps the choices for a follow-up, drops the trade when its mode changes, and starts over", async () => {
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => ReturnType<typeof reply>>(() => reply({
      summary: "Summary", trades: [], card: { title: "Facts", as_of: NOW, source: "Journal", warnings: [], rows: [] },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const sent = (i: number) => JSON.parse(fetchMock.mock.calls[i][1]!.body as string);
    const user = userEvent.setup();
    render(<AskJournal defaultMode="live" initial={{ mode: "paper", date: "2026-12-18", trade_id: "t1" }} />);
    const ask = () => user.click(screen.getByRole("button", { name: "Ask Journal" }));

    await ask();
    expect(await screen.findByText("Asked: Practice · Day, 2026-12-18 · one trade")).toBeTruthy();
    await user.type(screen.getByRole("textbox", { name: /^Question/ }), "Why?");
    await ask();
    expect(await screen.findByText(/one trade · “Why\?”/)).toBeTruthy();
    expect(sent(1)).toEqual({ mode: "paper", period: "day", date: "2026-12-18", trade_id: "t1", question: "Why?" });

    await user.click(screen.getByRole("radio", { name: "live" }));
    expect(screen.queryByText("One trade selected")).toBeNull();
    expect(screen.getByText(/You have changed the form since/)).toBeTruthy(); // the Practice answer stays labelled
    await ask();
    expect(await screen.findByText(/Asked: Real money/)).toBeTruthy();
    expect(sent(2)).toEqual({ mode: "live", period: "day", date: "2026-12-18", question: "Why?" });

    await user.click(screen.getByRole("button", { name: "Start over" }));
    expect(screen.queryByText("Summary")).toBeNull();
    await ask();
    expect(await screen.findByText("Asked: Real money · Day, no date chosen")).toBeTruthy();
    expect(sent(3)).toEqual({ mode: "live", period: "day" });
  });
});

describe("compare with previous period", () => {
  type Ask = Record<string, string>;
  const COMPARE = "Compare with previous period";
  const answer = (summary: string, settled: number, extra: object = {}) => ({
    summary, trades: [], card: { title: "Facts", as_of: NOW, source: "Journal", warnings: [], rows: [] },
    evidence: { settled, wins: settled, losses: 0, flat: 0, small_sample: false, excluded: { open: 1 }, counter_basis: "Losing trades", counterexamples: null, comparison: null },
    ...extra,
  });
  const failed = () => Promise.resolve(new Response(JSON.stringify({ detail: "Journal is busy" }), { status: 503 }));
  /** The window a newer server states: whole days unless told otherwise. */
  const covers = (from: string, to = from, extra: object = {}) => ({
    period_scope: { mode: "paper", from_date: from, to_date: to, through: `${to}T23:59:59.999999+05:30`, partial: false, ...extra },
  });
  const until = (day: string, time: string) => covers(day, day, { through: `${day}T${time}+05:30`, partial: true });

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2027-01-10T05:00:00Z")); // after every period below
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  /** Asks the first question; `route` answers every request from its body and number. */
  async function ask(initial: object, route: (req: Ask, n: number) => Promise<Response>, mode: "live" | "paper" = "paper") {
    const sent: Ask[] = [];
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      expect(url).toBe("/api/assistant/journal");
      sent.push(JSON.parse(init!.body as string));
      return route(sent.at(-1)!, sent.length);
    });
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<AskJournal defaultMode={mode} initial={initial} />);
    await user.click(screen.getByRole("button", { name: "Ask Journal" }));
    await screen.findByRole("region", { name: "Answer" });
    return { user, sent };
  }

  it("asks for the equal range just before it only on a press, and shows both answers with dates and coverage", async () => {
    const range = { period: "range", from_date: "2026-12-14", date: "2026-12-18", strategy: "iron", question: "Which exits worked?" };
    const { user, sent } = await ask(range, (_, n) => reply(n === 1 ? answer("Later answer", 3) : answer("Earlier answer", 2)));
    expect(sent).toHaveLength(1);
    expect(screen.getByText(/Previous: .*9 Dec 2026 to .*13 Dec 2026 \(5 days\).*not trading days/)).toBeTruthy();
    // Monday to Friday against Wednesday to Sunday, said before and after the press.
    const uneven = /Uneven weekdays: 5 in the period you asked about, 3 in the previous one/;
    expect(screen.getByText(uneven)).toBeTruthy();

    await user.click(screen.getByRole("button", { name: COMPARE }));
    const earlier = await screen.findByRole("region", { name: "Previous period answer" });
    expect(sent[1]).toEqual({ ...sent[0], from_date: "2026-12-09", date: "2026-12-13" });
    expect(earlier.textContent).toMatch(/Practice · .*9 Dec 2026 to .*13 Dec 2026 \(5 days\)/);
    expect(earlier.textContent).toContain("Coverage: 2 settled, excluded 1 open");
    expect(screen.getByText(uneven)).toBeTruthy();
    expect(within(earlier).getByText("Earlier answer")).toBeTruthy();
    const later = screen.getByRole("region", { name: "Answer" });
    expect(later.textContent).toMatch(/Practice · .*14 Dec 2026 to .*18 Dec 2026 \(5 days\)/);
    expect(later.textContent).toContain("Coverage: 3 settled, excluded 1 open");
    expect(within(later).getByText("Later answer")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Hide previous period" }));
    expect(screen.queryByText("Earlier answer")).toBeNull();
    expect(screen.getByText("Later answer")).toBeTruthy();
    expect(sent).toHaveLength(2);
  });

  it.each([
    ["day", "2027-01-01", "2026-12-31"],
    ["week", "2027-01-04", "2026-12-28"],
  ])("moves a %s back over the year in the same real-money mode", async (period, date, expected) => {
    const { user, sent } = await ask({ period, date }, () => reply(answer("Same", 1)), "live");
    await user.click(screen.getByRole("button", { name: COMPARE }));
    expect((await screen.findByRole("region", { name: "Previous period answer" })).textContent).toContain("Real money");
    expect(sent[1]).toEqual({ mode: "live", period, date: expected });
  });

  it.each([
    ["no date was chosen", {}, {}, /choose the dates and ask again/],
    ["the question sets its own dates", { date: "2026-12-18", question: "How was last month?" }, {}, /sets its own dates/],
    ["the last day was not over", { date: "2026-12-18" }, until("2026-12-18", "16:00:05.123456"), /last day is not complete/],
    ["the server used other dates", { date: "2026-12-18" }, covers("2026-12-01", "2026-12-18"), /covers other dates/],
    ["the server used another mode", { date: "2026-12-18" }, covers("2026-12-18", "2026-12-18", { mode: "live" }), /not for practice/],
    ["the answer covers other dates", { date: "2026-12-18" }, { trades: [{ id: "a", label: "Trade A", date: "2026-12-02", url: "" }] }, /trades from other dates/],
    ["it is about one trade", { date: "2026-12-18", trade_id: "t1" }, {}, null],
  ])("is not offered when %s", async (_, initial, extra, reason) => {
    await ask(initial, () => reply(answer("Summary", 1, extra)));
    expect(screen.queryByRole("button", { name: COMPARE })).toBeNull();
    if (reason) expect(screen.getByText(reason)).toBeTruthy();
  });

  it("keeps the first answer when the earlier period fails, and says when that period had no settled trades", async () => {
    const { user } = await ask({ date: "2026-12-18" }, (_, n) => (n === 2 ? failed() : reply(answer(n === 1 ? "Later answer" : "Nothing closed", n === 1 ? 3 : 0))));
    await user.click(screen.getByRole("button", { name: COMPARE }));
    expect((await screen.findByRole("alert")).textContent).toContain("Could not read the previous period: Journal is busy");
    expect(screen.getByText("Later answer")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Try previous period again" }));
    const earlier = await screen.findByRole("region", { name: "Previous period answer" });
    expect(earlier.textContent).toContain("No settled trades in this period");
    expect(earlier.textContent).not.toContain("₹0");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each([
    ["once when that is all there is", "No settled trades · 1 excluded", null],
    ["beside anything else the answer says", "No settled trades · 1 excluded · Review proposals (2 missing)", { label: "Other trades", settled: 2, wins: 1, net: 40, excluded: 0 }],
  ])("says a compared period had nothing settled %s", async (_, summary, comparison) => {
    const base = answer(summary, 0);
    const empty = {
      ...base, evidence: { ...base.evidence, counter_basis: "No majority or settled outcome to test against", comparison },
      metrics: { trades: 0, net: 0, excluded: 1 }, card: { ...base.card, warnings: ["Current ledger including corrections."] },
      trades: [{ id: "a", label: "Open trade", date: "2026-12-17", url: "" }],
    };
    const { user } = await ask({ date: "2026-12-18" }, (_req, n) => reply(n === 1 ? answer("Later answer", 3) : empty));
    await user.click(screen.getByRole("button", { name: COMPARE }));
    const earlier = await screen.findByRole("region", { name: "Previous period answer" });
    const text = earlier.textContent ?? "";
    expect(text).toContain("Coverage: 0 settled, excluded 1 open");
    expect(text).toContain("No settled trades in this period, so it has no result to compare.");
    expect(text.match(/No settled trades/g)).toHaveLength(comparison ? 2 : 1);
    expect(text.includes("Review proposals")).toBe(comparison !== null);
    expect(text.includes("Other trades: 2 settled")).toBe(comparison !== null);
    expect(text.includes("No majority")).toBe(comparison !== null);
    expect(within(earlier).queryByRole("region", { name: "Results" })).toBeNull();
    expect(within(earlier).getByText("Current ledger including corrections.")).toBeTruthy();
    expect(within(earlier).getByText("Open trade")).toBeTruthy();
    expect(within(screen.getByRole("region", { name: "Answer" })).getByText("Later answer")).toBeTruthy();
  });

  it("does not show an earlier answer that strays outside its dates", async () => {
    const stray = { trades: [{ id: "a", label: "Trade A", date: "2026-12-18", url: "" }] };
    const { user } = await ask({ date: "2026-12-18" }, (_, n) => reply(answer(n === 1 ? "Later answer" : "Stray answer", 1, stray)));
    await user.click(screen.getByRole("button", { name: COMPARE }));
    expect((await screen.findByRole("alert")).textContent).toContain("not like for like");
    expect(screen.queryByText("Stray answer")).toBeNull();
  });

  it("asks again before comparing a changed form, and drops a late reply after a new question", async () => {
    let late!: (response: Response) => void;
    const { user, sent } = await ask({ date: "2026-12-18" }, (_, n) =>
      n === 2 ? new Promise<Response>((resolve) => { late = resolve; }) : reply(answer(n === 1 ? "First answer" : "New answer", 1)),
    );
    await user.click(screen.getByRole("button", { name: COMPARE }));
    await user.type(screen.getByRole("textbox", { name: /^Strategy/ }), "iron");
    await user.click(screen.getByRole("button", { name: "Ask Journal" }));
    expect(await screen.findByText("New answer")).toBeTruthy();
    await act(async () => late(new Response(JSON.stringify(answer("Late answer", 1)))));
    expect(screen.queryByText("Late answer")).toBeNull();
    expect(screen.queryByRole("region", { name: "Previous period answer" })).toBeNull();

    await user.click(screen.getByRole("radio", { name: "live" }));
    expect((screen.getByRole("button", { name: COMPARE }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Ask again before comparing.")).toBeTruthy();
    expect(sent).toHaveLength(3);
  });

  it("does not compare today when an older server cannot say whether the day was over", async () => {
    vi.setSystemTime(new Date("2026-12-17T19:00:00Z")); // 00:30 IST on the 18th
    await ask({ date: "2026-12-18" }, () => reply(answer("Same", 1)));
    expect(screen.getByText(/last day may not be complete/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: COMPARE })).toBeNull();
  });

  it("shows the period the server used, and compares two confirmed weeks until the form changes", async () => {
    // An open trade can be older than the period, and "before" does not move the dates.
    const open = { trades: [{ id: "a", label: "Trade A", date: "2026-12-02", url: "" }] };
    const { user, sent } = await ask(
      { period: "week", date: "2026-12-18", question: "What happened when I took this setup before?" },
      (_, n) => reply(n === 1 ? answer("Later answer", 3, { ...open, ...covers("2026-12-12", "2026-12-18") }) : answer("Earlier answer", 2, covers("2026-12-05", "2026-12-11"))),
    );
    const later = screen.getByRole("region", { name: "Answer" });
    expect(later.textContent).toMatch(/Period covered: Practice · .*12 Dec 2026 to .*18 Dec 2026 \(7 days\)/);
    expect(later.textContent).not.toContain("Stops at");
    expect(later.textContent).not.toContain("Uneven weekdays"); // any seven days hold five

    await user.click(screen.getByRole("button", { name: COMPARE }));
    const earlier = await screen.findByRole("region", { name: "Previous period answer" });
    expect(earlier.textContent).toMatch(/Period covered: Practice · .*5 Dec 2026 to .*11 Dec 2026 \(7 days\)/);

    await user.click(screen.getByRole("radio", { name: "live" }));
    expect(screen.queryByText("Earlier answer")).toBeNull();
    expect(screen.getByText("Later answer")).toBeTruthy();
    expect(screen.getByText(/You have changed the form since/)).toBeTruthy();
    expect(sent).toHaveLength(2);
  });

  it.each([
    ["other dates", covers("2026-12-16"), /covers other dates/],
    ["another mode", covers("2026-12-17", "2026-12-17", { mode: "live" }), /not for practice/],
    ["an unfinished day", until("2026-12-17", "11:00:00"), /last day is not complete/],
    ["an end that does not match its dates", covers("2026-12-17", "2026-12-17", { through: "2026-12-18T23:59:59+05:30" }), /unexpected time/],
    ["no stated period", {}, /only one of the two answers/],
    ["no trade results", { ...covers("2026-12-17"), evidence: null }, /it has no trade results/],
  ])("does not show a previous answer with %s", async (_, extra, reason) => {
    const { user } = await ask({ date: "2026-12-18" }, (_req, n) => reply(n === 1 ? answer("Later answer", 3, covers("2026-12-18")) : answer("Wrong answer", 2, extra)));
    await user.click(screen.getByRole("button", { name: COMPARE }));
    expect((await screen.findByRole("alert")).textContent).toMatch(reason);
    expect(screen.queryByText("Wrong answer")).toBeNull();
    expect(screen.getByText("Later answer")).toBeTruthy();
  });

  it.each([
    ["the form", { as_of: "10:15" }],
    ["the question", { question: "What did I know at 10:15?" }],
  ])("does not compare context at a cutoff from %s, which has no trade results", async (_, cutoff) => {
    const context = { ...until("2026-12-18", "10:15:00"), evidence: null, metrics: null };
    const { sent } = await ask({ date: "2026-12-18", ...cutoff }, () => reply(answer("Market context", 0, context)));
    expect(screen.getByText(/^Stops at 10:15:00 IST on .*18 Dec 2026/)).toBeTruthy();
    expect(screen.getByText(/it has no trade results/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: COMPARE })).toBeNull();
    expect(sent).toHaveLength(1);
  });

  it("counts weekdays up to the last date a form can hold", async () => {
    // A Friday after a Thursday. The next date has five digits in its year.
    await ask({ date: "9999-12-31" }, () => reply(answer("Last day", 1, covers("9999-12-31"))));
    expect(screen.getByRole("button", { name: COMPARE })).toBeTruthy();
    expect(screen.queryByText(/Uneven weekdays/)).toBeNull();
  });

  it("warns before comparing a Monday with a Sunday", async () => {
    await ask({ date: "2026-12-21" }, () => reply(answer("Monday", 1, covers("2026-12-21"))));
    expect(screen.getByText(/Uneven weekdays: 1 in the period you asked about, 0 in the previous one/)).toBeTruthy();
    expect(screen.getByRole("button", { name: COMPARE })).toBeTruthy();
  });
});

describe("journal evidence", () => {
  it("shows no sample callout and no zero amounts when nothing settled", async () => {
    const empty = { trades: 0, wins: 0, net: 0, gross: 0, charges: 0, max_drawdown: 0, slippage: null, excluded: 1 };
    vi.stubGlobal("fetch", vi.fn(() => reply({
      summary: "No settled trades · 1 excluded", trades: [], card: { title: "Facts", as_of: NOW, source: "Journal", warnings: [], rows: [] },
      evidence: {
        settled: 0, wins: 0, losses: 0, flat: 0, small_sample: true, excluded: { open: 1 },
        counter_basis: "No majority or settled outcome to test against", counterexamples: null, comparison: null,
      },
      metrics: empty, previous: { ...empty, trades: 2, wins: 1, net: 0 },
    })));
    const user = userEvent.setup();
    render(<AskJournal defaultMode="paper" />);
    await user.click(screen.getByRole("button", { name: "Ask Journal" }));

    const results = await screen.findByRole("region", { name: "Results" });
    expect(results.textContent).toBe("ResultsNo settled trades.");
    expect(screen.queryByText(/Small sample/)).toBeNull();
    // Two settled trades that net to zero are a real zero.
    expect(screen.getByRole("region", { name: "Previous period" }).textContent).toContain("net0");
  });

  it("shows sample, exclusions, comparison and local counterexample links", async () => {
    const answer = {
      summary: "Summary", trades: [], card: { title: "Facts", as_of: NOW, source: "Journal", warnings: [], rows: [] },
      evidence: {
        settled: 3, wins: 2, losses: 1, flat: 0, small_sample: true, excluded: { open: 1 },
        counter_basis: "Trades that ended against the majority outcome",
        counterexamples: [{ id: "c", label: "Losing trade", date: "2026-12-18", url: "/journal?date=2026-12-18&trade_id=c", net: -50 }],
        comparison: { label: "Other trades", settled: 0, wins: 0, net: null, excluded: 0 },
      },
    };
    vi.stubGlobal("fetch", vi.fn(() => reply(answer)));
    const user = userEvent.setup();
    render(<AskJournal defaultMode="paper" />);
    await user.click(screen.getByRole("button", { name: "Ask Journal" }));

    const support = await screen.findByRole("region", { name: "What this rests on" });
    expect(support.textContent).toContain("3 settled · 2 won · 1 lost · 0 flat. Excluded: 1 open.");
    expect(support.textContent).toContain("Small sample");
    expect(support.textContent).toContain("Other trades: 0 settled, 0 won, net unknown");
    expect(within(support).getByRole("link", { name: "Losing trade" }).getAttribute("href")).toBe("/journal?date=2026-12-18&trade_id=c");
  });
});

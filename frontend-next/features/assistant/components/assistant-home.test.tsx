import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AssistantHome } from "@/features/assistant/components/assistant-home";
import { AssistantProvider } from "@/features/assistant/components/assistant-provider";

const nav = vi.hoisted(() => ({ params: new URLSearchParams(), push: vi.fn() }));
vi.mock("next/navigation", () => ({ useSearchParams: () => nav.params, usePathname: () => "/assistant", useRouter: () => ({ push: nav.push }) }));

const NOW = "2026-12-21T04:42:00Z";
const ON = { enabled: true, chat: true, jev: false, watches: true, memory: true };
const reply = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status }));
type Route = (url: string, init: RequestInit) => Promise<Response> | undefined;

function mockApi(status: object, route: Route = () => undefined) {
  const fetchMock = vi.fn((url: string, init: RequestInit = {}) => {
    if (url.endsWith("/status")) return reply(status);
    if (url.endsWith("/history")) return reply({ turns: [] });
    const answer = route(url, init);
    if (answer) return answer;
    if (url.endsWith("/threads") && !init.method) return reply({ threads: [] });
    if (url.endsWith("/workflows") && !init.method) return reply({ workflows: [], notices: [] });
    return reply({});
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}
type Fetch = ReturnType<typeof mockApi>;
const calls = (f: Fetch, suffix: string, method?: string) => f.mock.calls.filter(([url, init]) => url.endsWith(suffix) && init?.method === method);
const body = (call: Fetch["mock"]["calls"][number]) => JSON.parse(call[1]!.body as string);

function renderHome(search: string) {
  nav.params = new URLSearchParams(search);
  const user = userEvent.setup();
  render(
    <AssistantProvider>
      <AssistantHome />
    </AssistantProvider>,
  );
  return user;
}

afterEach(() => {
  cleanup();
  nav.push.mockClear();
  vi.unstubAllGlobals();
});

describe("assistant page states", () => {
  it("says so when the assistant is disabled or unreachable", async () => {
    mockApi({ ...ON, enabled: false });
    renderHome("");
    expect(await screen.findByText(/not enabled/)).toBeTruthy();
    cleanup();
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("down"))));
    renderHome("");
    expect(await screen.findByText(/could not be reached/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });

  it("only offers the sections the server enables", async () => {
    mockApi({ ...ON, watches: false, memory: false });
    const user = renderHome("tab=memory");
    await user.click(await screen.findByRole("button", { name: "More" }));
    expect(screen.getByRole("link", { name: "Tools" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Today" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: /^(Reports & rules|Updates)$/ })).toBeNull();
    expect(screen.queryByRole("link", { name: "Memory" })).toBeNull();
    expect(screen.getByRole("link", { name: "Chat" }).getAttribute("aria-current")).toBe("page"); // unknown tab falls back
  });

  it("lands on the conversation, with the other sections behind More", async () => {
    mockApi(ON);
    const user = renderHome("");
    expect(await screen.findByRole("textbox", { name: "Message" })).toBeTruthy();
    const nav = within(screen.getByRole("navigation", { name: "Assistant sections" }));
    expect(nav.getAllByRole("link").map((l) => l.textContent)).toEqual(["Chat", "Today"]);
    expect(nav.getByRole("link", { name: "Chat" }).getAttribute("aria-current")).toBe("page");
    await user.click(nav.getByRole("button", { name: "More" }));
    expect(nav.getAllByRole("link").map((l) => l.textContent)).toEqual(["Chat", "Today", "Research", "Screeners", "Reports & rules", "Tools", "Memory"]);
  });

  it("links to the one management place and keeps the old address as links only", async () => {
    const f = mockApi({ ...ON, delivery: true });
    const user = renderHome("tab=workflows");
    expect((await screen.findByRole("link", { name: "Reports & rules" })).getAttribute("href")).toBe("/alerts#updates");
    await user.click(screen.getByRole("button", { name: "More" }));
    expect(screen.getByRole("link", { name: "Reports, rules and follows" }).getAttribute("href")).toBe("/alerts#updates");
    expect(screen.getByRole("link", { name: "Rankings" }).getAttribute("href")).toBe("/alerts/screeners?view=rankings");
    expect(screen.getByRole("link", { name: "Screeners" }).getAttribute("href")).toBe("/alerts/screeners");
    expect(screen.getByRole("link", { name: "Saved screeners" }).getAttribute("href")).toBe("/alerts/screeners");
    expect(f.mock.calls.some(([url]) => /\/(workflows|watches|delivery)$/.test(url))).toBe(false);
  });

  it("offers only updates when delivery is on without watches", async () => {
    mockApi({ ...ON, watches: false, delivery: true });
    renderHome("tab=workflows");
    expect((await screen.findByRole("link", { name: "Updates and delivery" })).getAttribute("href")).toBe("/alerts#updates");
    expect(screen.queryByRole("link", { name: "Rankings" })).toBeNull();
  });
});

describe("Today", () => {
  const today = {
    summary: "NIFTY is broadly higher.", as_of: NOW, previous_visit: "2026-12-20T10:00:00Z", changes: ["INFY newly qualified"],
    warnings: ["Weights are stale for 2 members"], notices: [{ id: "w1", kind: "workflow", summary: "Morning report ready", logical_at: NOW }],
    next_runs: [{ id: "n1", title: "Friday bank ranking", next_run: NOW }],
  };

  it("shows the overview, marks it seen after display and keeps it when a refresh fails", async () => {
    let fail = false;
    const f = mockApi(ON, (url, init) =>
      url.endsWith("/today") ? (fail ? reply({ detail: "Source unavailable" }, 503) : reply(today))
      : url.endsWith("/workflows/runs/w1") ? reply({ id: "w1", workflow_id: "x", version: 1, logical_at: NOW, summary: "s", recipe: { title: "t" }, result: { summary: "Full morning report" } })
      : url.endsWith("/today/seen") && init.method === "POST" ? reply({ ok: true })
      : undefined,
    );
    const user = renderHome("tab=today");
    expect(await screen.findByText("NIFTY is broadly higher.")).toBeTruthy();
    expect(screen.getByText("INFY newly qualified")).toBeTruthy();
    expect(screen.getByText("Weights are stale for 2 members")).toBeTruthy();
    expect(screen.getByText("Data gaps (partial)")).toBeTruthy();
    expect(screen.getByText(/Friday bank ranking/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Manage reports and rules" }).getAttribute("href")).toBe("/alerts#updates");
    expect(screen.getByRole("link", { name: "Manage screeners" }).getAttribute("href")).toBe("/alerts/screeners");
    await waitFor(() => expect(calls(f, "/today/seen", "POST")).toHaveLength(1));
    expect(body(calls(f, "/today/seen", "POST")[0])).toEqual({ as_of: NOW });

    await user.click(screen.getByRole("button", { name: "Full result" }));
    expect(await screen.findByText("Full morning report")).toBeTruthy();

    fail = true;
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/Could not refresh: Source unavailable/);
    expect(screen.getByText("NIFTY is broadly higher.")).toBeTruthy();
    expect(screen.getByText("Stale")).toBeTruthy();
  });

  // A current as_of, so these cases do not turn stale with the calendar.
  const fresh = new Date().toISOString();
  const quiet = { ...today, as_of: fresh, changes: [], warnings: [], notices: [], next_runs: [] };
  const serve = (value: object) => (url: string) => (url.endsWith("/today") ? reply(value) : undefined);

  it.each([
    ["Quiet", ON, quiet, /Nothing new since your last visit/],
    ["Unknown", ON, { ...quiet, warnings: ["No saved close yet."] }, /not an all-clear/],
    ["Unknown", ON, { summary: "Partial", as_of: fresh, previous_visit: NOW }, /not an all-clear/],
    ["Paused", { ...ON, watches: false }, quiet, /no new watch or workflow results/],
  ])("says %s rather than guessing", async (state, status, value, text) => {
    mockApi(status, serve(value));
    renderHome("tab=today");
    expect(await screen.findByText(text)).toBeTruthy();
    expect(screen.getByText(state)).toBeTruthy();
    if (state !== "Quiet") expect(screen.queryByText(/Nothing new since/)).toBeNull();
  });

  it("does not present an already seen result as new", async () => {
    mockApi(ON, serve({ ...quiet, notices: [{ id: "old", kind: "watch", summary: "Old result", logical_at: "2026-12-19T10:00:00Z" }] }));
    renderHome("tab=today");
    const finding = await screen.findByRole("region", { name: "Latest finding" });
    expect(within(finding).getByText(/Nothing new since/)).toBeTruthy();
    expect(within(finding).queryByText(/Old result/)).toBeNull();
    expect(screen.getByText("More updates (1)")).toBeTruthy();
  });

  it("leads with one finding and keeps the rest folded", async () => {
    mockApi(ON, serve({ ...today, as_of: fresh, notices: [...today.notices, { id: "w2", kind: "watch", summary: "Second result", logical_at: NOW }] }));
    renderHome("tab=today");
    const finding = await screen.findByRole("region", { name: "Latest finding" });
    expect(within(finding).getByText(/Morning report ready/)).toBeTruthy();
    expect(within(finding).queryByText(/Second result|INFY newly qualified/)).toBeNull();
    expect(screen.getByText("More updates (2)").closest("details")!.open).toBe(false);
  });

  it("reads events and broker notices only when that section is opened", async () => {
    const context = { title: "Market context", as_of: fresh, source: "Synthetic", warnings: [], rows: [{ kind: "event", day: "2026-12-21", label: "High · 21 Dec", value: "Policy decision", url: null }] };
    const f = mockApi(ON, (url) => (url.endsWith("/today") ? reply(quiet) : url.endsWith("/market-context") ? reply(context) : undefined));
    const user = renderHome("tab=today");
    const section = await screen.findByRole("button", { name: "India events and broker notices" });
    expect(calls(f, "/market-context")).toHaveLength(0);
    await user.click(section);
    expect(await screen.findByText("Policy decision")).toBeTruthy();
    expect(calls(f, "/market-context")).toHaveLength(1);
  });

  it("has one question box, which sends and opens the conversation", async () => {
    const f = mockApi(ON, (url, init) =>
      url.endsWith("/today") ? reply(quiet)
      : url.endsWith("/turn") ? reply({ ...JSON.parse(init.body as string), answer: "ok", created_at: NOW, skill: "news" })
      : undefined,
    );
    const user = renderHome("tab=today");
    await screen.findByText(/Nothing new since/);
    expect(screen.getAllByRole("textbox")).toHaveLength(1);
    await user.type(screen.getByRole("textbox", { name: "Message" }), "Is it broad?{Enter}");
    await waitFor(() => expect(calls(f, "/turn", "POST")).toHaveLength(1));
    expect(body(calls(f, "/turn", "POST")[0])).toMatchObject({ text: "Is it broad?", scope: "NIFTY" });
    expect(nav.push).toHaveBeenCalledWith("/assistant?tab=chat");
  });

  it("offers a retry when there is nothing to show yet", async () => {
    mockApi(ON, (url) => (url.endsWith("/today") ? reply({}, 500) : undefined));
    renderHome("tab=today");
    expect((await screen.findByText(/Could not load the overview/)).textContent).toMatch(/500/);
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });
});

describe("Chat", () => {
  const t1 = { id: "t1", title: "Morning check", scope: "NIFTY", updated_at: NOW };
  const turn = { message_id: "m1", thread_id: "t1", text: "Is it broad?", scope: "NIFTY", answer: "32 of 48 are up.", created_at: NOW, skill: "breadth" };

  it("resumes a thread, sends into it, renames and deletes it", async () => {
    const f = mockApi(ON, (url, init) =>
      url.endsWith("/threads") && !init.method ? reply({ threads: [t1] })
      : url.endsWith("/threads/t1") && !init.method ? reply({ turns: [turn] })
      : url.endsWith("/threads/t1") ? reply({ ok: true })
      : url.endsWith("/turn") ? reply({ ...JSON.parse(init.body as string), answer: "ok", created_at: NOW, skill: "news" })
      : undefined,
    );
    const user = renderHome("tab=chat");
    await user.click(await screen.findByRole("button", { name: /^Morning check/ }));
    expect(await screen.findByText("32 of 48 are up.")).toBeTruthy();

    await user.type(screen.getByRole("textbox", { name: "Message" }), "And banks?{Enter}");
    await waitFor(() => expect(calls(f, "/turn", "POST")).toHaveLength(1));
    expect(body(calls(f, "/turn", "POST")[0])).toMatchObject({ thread_id: "t1", text: "And banks?" });

    await user.click(screen.getByRole("button", { name: "Rename Morning check" }));
    const field = screen.getByRole("textbox", { name: "Thread name" });
    await user.clear(field);
    await user.type(field, "Banks{Enter}");
    await waitFor(() => expect(calls(f, "/threads/t1", "PATCH")).toHaveLength(1));
    expect(body(calls(f, "/threads/t1", "PATCH")[0])).toEqual({ title: "Banks" });

    await user.click(screen.getByRole("button", { name: "Delete Morning check" }));
    expect(calls(f, "/threads/t1", "DELETE")).toHaveLength(0); // needs a second press
    await user.click(screen.getByRole("button", { name: "Confirm delete Morning check" }));
    await waitFor(() => expect(calls(f, "/threads/t1", "DELETE")).toHaveLength(1));
    await waitFor(() => expect(screen.queryByText("32 of 48 are up.")).toBeNull());
  });
});

describe("Thread search", () => {
  const thread = (id: string, title: string, scope: string, updated_at = NOW) => ({ id, title, scope, updated_at });
  const MANY = [
    thread("t1", "Morning check", "NIFTY"), thread("t2", "Bank movers", "BANKNIFTY"), thread("t3", "Results", "INFY", "2026-12-18T05:00:00Z"),
    thread("t4", "Morning gap", "INFY"), thread("t5", "", "TCS"),
  ];
  const listed = () => within(screen.getByRole("region", { name: "Threads" })).queryAllByRole("button", { name: /^Rename / }).map((b) => b.getAttribute("aria-label")!.slice(7));
  const box = () => screen.getByRole("searchbox", { name: "Search threads" }) as HTMLInputElement;

  /** Serves the list and drops a thread once it is deleted. */
  async function open(threads = MANY) {
    let left = threads;
    const f = mockApi(ON, (url, init) => {
      if (url.endsWith("/threads") && !init.method) return reply({ threads: left });
      const id = url.split("/threads/")[1];
      if (!id) return undefined;
      if (init.method === "DELETE") left = left.filter((t) => t.id !== id);
      return reply(init.method ? { ok: true } : { turns: [{ message_id: "m1", thread_id: id, text: "Q", scope: "INFY", answer: "Saved answer", created_at: NOW, skill: "breadth" }] });
    });
    const user = renderHome("tab=chat");
    if (threads.length) await screen.findByRole("button", { name: `Rename ${threads[0].title}` });
    else await screen.findByText(/No saved threads yet/);
    return { f, user };
  }

  it("is offered only once the list is long enough", async () => {
    await open([]);
    expect(screen.queryByRole("searchbox")).toBeNull();
    cleanup();
    await open(MANY.slice(0, 4));
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(listed()).toHaveLength(4);
  });

  it.each([
    ["morning", ["Morning check", "Morning gap"]],
    ["infy MORNING", ["Morning gap"]],
    ["18 dec", ["Results"]],
    ["untitled", ["Untitled"]],
  ])("finds “%s” by what the rows show, without a request", async (text, expected) => {
    const { f, user } = await open();
    const before = f.mock.calls.length;
    await user.type(box(), text);
    expect(listed()).toEqual(expected);
    expect(screen.getByText(`${expected.length} of 5 threads`)).toBeTruthy();
    expect(f.mock.calls).toHaveLength(before);
  });

  it("tells no match from an empty list, and clears by button or Escape", async () => {
    const { user } = await open();
    await user.type(box(), "zzz");
    expect(listed()).toEqual([]);
    expect(screen.getByText(/No thread matches “zzz”/)).toBeTruthy();
    expect(screen.queryByText(/No saved threads yet/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Clear search" }));
    expect(listed()).toHaveLength(5);
    expect(document.activeElement).toBe(box());
    await user.type(box(), "zzz{Escape}");
    expect(box().value).toBe("");
    expect(listed()).toHaveLength(5);
  });

  it("opens a found thread and keeps the conversation when the search moves on", async () => {
    const { user } = await open();
    await user.type(box(), "results");
    await user.click(screen.getByRole("button", { name: /^Results/ }));
    expect(await screen.findByText("Saved answer")).toBeTruthy();
    await user.clear(box());
    await user.type(box(), "bank");
    expect(listed()).toEqual(["Bank movers"]);
    expect(screen.getByText("Saved answer")).toBeTruthy();
  });

  it("keeps a name being edited, and hides nothing once the box is gone", async () => {
    const { user } = await open();
    await user.click(screen.getByRole("button", { name: "Rename Bank movers" }));
    await user.type(screen.getByRole("textbox", { name: "Thread name" }), " today");
    await user.type(box(), "results");
    expect((screen.getByRole("textbox", { name: "Thread name" }) as HTMLInputElement).value).toBe("Bank movers today");
    expect(screen.getByText("1 of 5 threads")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(listed()).toEqual(["Results"]);

    await user.click(screen.getByRole("button", { name: "Delete Results" }));
    await user.click(screen.getByRole("button", { name: "Confirm delete Results" }));
    await waitFor(() => expect(screen.queryByRole("searchbox")).toBeNull());
    expect(listed()).toEqual(["Morning check", "Bank movers", "Morning gap", "Untitled"]);
  });
});

describe("Save to Screeners", () => {
  const recipe = { kind: "analysis", title: "Banks & IT > 50%" };

  async function askWith(status: object, value: object) {
    mockApi(status, (url, init) =>
      url.endsWith("/turn") ? reply({ ...JSON.parse(init.body as string), answer: "Ranked.", created_at: NOW, skill: "news", recipe: value }) : undefined,
    );
    const user = renderHome("tab=chat");
    await user.type(await screen.findByRole("textbox", { name: "Message" }), "rank{Enter}");
    await screen.findByText("Ranked.");
  }

  it("links an analysis answer to a screener draft", async () => {
    await askWith(ON, recipe);
    const href = screen.getByRole("link", { name: "Save to Screeners" }).getAttribute("href")!;
    expect(href).toBe(`/alerts/screeners?draft=${encodeURIComponent(JSON.stringify(recipe))}`);
  });

  it.each([
    ["workflows are off", { ...ON, watches: false }, recipe],
    ["the recipe is not an analysis", ON, { kind: "screen", title: "Screen" }],
  ])("is absent when %s", async (_, status, value) => {
    await askWith(status, value);
    expect(screen.queryByRole("link", { name: "Save to Screeners" })).toBeNull();
  });
});

describe("Tools", () => {
  it("uses the saved journal mode outside the journal layout unless the link specifies a mode", async () => {
    window.sessionStorage.setItem("workspace.v1.mode", "paper");
    try {
      mockApi(ON);
      renderHome("tab=tools");
      expect((await screen.findByRole("radio", { name: "paper" }) as HTMLInputElement).checked).toBe(true);
      cleanup();
      renderHome("tab=tools&mode=live");
      expect((await screen.findByRole("radio", { name: "live" }) as HTMLInputElement).checked).toBe(true);
    } finally {
      window.sessionStorage.removeItem("workspace.v1.mode");
    }
  });

  it("asks the journal locally with the link's prefill, never touching /turn, and saves a lesson only on confirmation", async () => {
    const answer = {
      summary: "Three trades, net positive after charges.", card: { title: "Sampled trades", as_of: NOW, source: "Journal", warnings: [], rows: [{ label: "Sample", value: "3" }] },
      trades: [
        { id: "a", label: "Trade A", date: "2026-12-18", url: "/journal?date=2026-12-18&trade_id=a", chart_url: "/dashboard?symbol=NIFTY" },
        { id: "b", label: "Trade B", date: "2026-12-18", url: "https://evil.example/x" },
      ],
      metrics: { net: 120.5, sample_size: 3, nested: { x: 1 } }, previous: { net: null }, watch_request: "Tell me when this setup repeats",
    };
    const f = mockApi(ON, (url, init) => (url.endsWith("/journal") && init.method === "POST" ? reply(answer) : url.endsWith("/memory") && init.method === "POST" ? reply({ items: [], pending_cleanup: 0, remote_enabled: false, warning: null }) : undefined));
    const user = renderHome("tab=tools&mode=paper&date=2026-12-18&trade_id=abc-123&strategy=iron");
    expect((await screen.findByRole("radio", { name: "paper" }) as HTMLInputElement).checked).toBe(true);
    await user.click(screen.getByRole("button", { name: "Ask Journal" }));

    expect(await screen.findByText(answer.summary)).toBeTruthy();
    expect(body(calls(f, "/journal", "POST")[0])).toEqual({ mode: "paper", period: "day", date: "2026-12-18", strategy: "iron", trade_id: "abc-123" });
    expect(f.mock.calls.some(([url]) => url.endsWith("/turn"))).toBe(false);
    expect(screen.getByRole("link", { name: "Trade A" }).getAttribute("href")).toBe("/journal?date=2026-12-18&trade_id=a");
    expect(screen.getByRole("link", { name: "Current 5m chart" }).getAttribute("href")).toBe("/dashboard?symbol=NIFTY");
    expect(screen.getByText("Trade B")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Trade B" })).toBeNull(); // not a local link
    expect(screen.getByText("Unknown")).toBeTruthy(); // a null metric
    expect(screen.queryByText(/nested/i)).toBeNull();

    await user.click(screen.getByRole("button", { name: "Save lesson…" }));
    expect(calls(f, "/memory", "POST")).toHaveLength(0);
    const lesson = screen.getByRole("textbox", { name: "Lesson to remember" }) as HTMLTextAreaElement;
    expect(lesson.value).toContain("Three trades");
    await user.clear(lesson);
    await user.type(lesson, "Wait for the second hour");
    await user.click(screen.getByRole("button", { name: "Save lesson" }));
    expect(await screen.findByText(/Lesson saved/)).toBeTruthy();
    expect(body(calls(f, "/memory", "POST")[0])).toEqual({ kind: "lesson", text: "Wait for the second hour", scope: "iron", source_id: "abc-123", approved: true });

    await user.click(screen.getByRole("button", { name: "Watch this next time" }));
    expect((screen.getByRole("textbox", { name: "Describe a report or rule" }) as HTMLTextAreaElement).value).toBe("Tell me when this setup repeats");
  });

  it("validates before asking, and a range needs its first day", async () => {
    const f = mockApi(ON);
    const user = renderHome("tab=tools");
    await user.selectOptions(await screen.findByLabelText("Period"), "range");
    await user.click(screen.getByRole("button", { name: "Ask Journal" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/first day/);
    expect(calls(f, "/journal", "POST")).toHaveLength(0);
  });

  it("runs company, exposure and derivatives research with fixed pairs and workflow entries", async () => {
    const f = mockApi(ON, (url, init) => {
      if (!url.endsWith("/research")) return undefined;
      const req = JSON.parse(init.body as string);
      return reply(req.kind === "derivatives" ? { summary: "Straddle summary", warnings: ["Thin history"], expiry: "2026-12-31", strike: 24500 } : { summary: `${req.kind} summary` });
    });
    const user = renderHome("tab=tools");
    const company = await screen.findByRole("region", { name: "Company report" });

    await user.type(within(company).getByLabelText("Symbol"), "nifty");
    await user.click(within(company).getByRole("button", { name: "Run report" }));
    expect((await within(company).findByRole("alert")).textContent).toMatch(/ordinary share/);
    expect(calls(f, "/research", "POST")).toHaveLength(0);

    await user.clear(within(company).getByLabelText("Symbol"));
    await user.type(within(company).getByLabelText("Symbol"), "infy");
    await user.click(within(company).getByRole("button", { name: "Run report" }));
    expect(await within(company).findByText("company summary")).toBeTruthy();
    expect(body(calls(f, "/research", "POST")[0])).toEqual({ kind: "company", symbol: "INFY" });
    await user.click(within(company).getByRole("button", { name: "Schedule: INFY company report every morning" }));
    expect((within(company).getByRole("textbox", { name: "Describe a report or rule" }) as HTMLTextAreaElement).value).toBe("INFY company report every morning");

    const exposure = screen.getByRole("region", { name: "Portfolio exposure" });
    await user.click(within(exposure).getByRole("button", { name: "Check exposure" }));
    expect(await within(exposure).findByRole("button", { name: "Schedule: Portfolio events every morning" })).toBeTruthy();

    const straddle = screen.getByRole("region", { name: "NIFTY straddle" });
    await user.click(within(straddle).getByRole("button", { name: "Start snapshot" }));
    expect(await within(straddle).findByText("Fixed pair: expiry 2026-12-31, strike 24500.")).toBeTruthy();
    expect(within(straddle).getByText("Thin history")).toBeTruthy();
    expect(within(straddle).getByRole("button", { name: "Schedule: NIFTY straddle 2026-12-31 24500 after close" })).toBeTruthy();

    await user.click(within(straddle).getByRole("button", { name: "Refresh same contracts" }));
    await waitFor(() => expect(calls(f, "/research", "POST")).toHaveLength(4));
    expect(body(calls(f, "/research", "POST")[3])).toEqual({ kind: "derivatives", expiry: "2026-12-31", strike: 24500 });
    await user.click(within(straddle).getByRole("button", { name: "Use new ATM" }));
    await waitFor(() => expect(calls(f, "/research", "POST")).toHaveLength(5));
    expect(body(calls(f, "/research", "POST")[4])).toEqual({ kind: "derivatives" });
  });

  it("keeps a user's own levels out of workflows", async () => {
    const f = mockApi(ON, (url) => (url.endsWith("/research") ? reply({ summary: "Straddle summary", expiry: "2026-12-31", strike: 24500 }) : undefined));
    const user = renderHome("tab=tools");
    const straddle = await screen.findByRole("region", { name: "NIFTY straddle" });
    await user.type(within(straddle).getByLabelText("Your stop (optional)"), "180");
    await user.click(within(straddle).getByRole("button", { name: "Start snapshot" }));
    expect(await within(straddle).findByText(/cannot include your own levels/)).toBeTruthy();
    expect(within(straddle).queryByRole("button", { name: /^Schedule:/ })).toBeNull();
    await user.click(within(straddle).getByRole("button", { name: "Refresh same contracts" }));
    await waitFor(() => expect(calls(f, "/research", "POST")).toHaveLength(2));
    expect(body(calls(f, "/research", "POST")[1])).toEqual({ kind: "derivatives", expiry: "2026-12-31", strike: 24500, stop: 180 });
  });
});

describe("Memory", () => {
  const item = (id: string, status: "saved" | "suggested", text: string) => ({ id, kind: "lesson", text, scope: "iron", source_id: "s", created_at: NOW, status, citations: ["trade 1"], synced: false });
  const memory = (items: object[]) => ({ items, pending_cleanup: 2, remote_enabled: true, warning: "Remote cleanup is delayed." });

  it("shows pending cleanup, and approves, edits, reflects and forgets only on explicit actions", async () => {
    const f = mockApi(ON, (url, init) => {
      if (!url.includes("/memory")) return undefined;
      if (!init.method) return reply(memory([item("s1", "suggested", "Skip the first 15 minutes"), item("m1", "saved", "Size down on expiry day")]));
      if (url.endsWith("/s1/approve")) return reply(memory([item("s1", "saved", "Skip the first 15 minutes"), item("m1", "saved", "Size down on expiry day")]));
      if (url.endsWith("/m1/edit")) return reply(memory([item("m1", "saved", "Size down on expiry days")]));
      if (url.endsWith("/m1/forget")) return reply(memory([]));
      return reply(memory([]));
    });
    const user = renderHome("tab=memory");
    expect(await screen.findByText("Skip the first 15 minutes")).toBeTruthy();
    expect(screen.getByText(/2 removals are waiting/)).toBeTruthy();
    expect(screen.getByText("Remote cleanup is delayed.")).toBeTruthy();
    expect(calls(f, "/memory/s1/approve", "POST")).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: "Approve and save" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Approve and save" })).toBeNull());
    expect(body(calls(f, "/memory/s1/approve", "POST")[0])).toEqual({});

    await user.click(screen.getAllByRole("button", { name: "Edit" })[1]);
    const field = screen.getByRole("textbox", { name: "Text" });
    await user.clear(field);
    await user.type(field, "Size down on expiry days");
    await user.click(screen.getByRole("button", { name: "Save edit" }));
    await waitFor(() => expect(calls(f, "/memory/m1/edit", "POST")).toHaveLength(1));
    expect(body(calls(f, "/memory/m1/edit", "POST")[0])).toEqual({ text: "Size down on expiry days", approved: true });

    await user.click(screen.getByRole("button", { name: "Forget" }));
    expect(calls(f, "/memory/m1/forget", "POST")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Confirm forget" }));
    await waitFor(() => expect(calls(f, "/memory/m1/forget", "POST")).toHaveLength(1));

    await user.click(screen.getByRole("button", { name: "Suggest from this week" }));
    await waitFor(() => expect(calls(f, "/memory/reflect", "POST")).toHaveLength(1));
  });
});

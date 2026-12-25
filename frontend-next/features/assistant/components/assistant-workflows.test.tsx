import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AskButton } from "@/features/assistant/components/ask-button";
import { AssistantPanel } from "@/features/assistant/components/assistant-panel";
import { AssistantProvider } from "@/features/assistant/components/assistant-provider";
import { AssistantWatches } from "@/features/assistant/components/assistant-watches";
import { AssistantWorkflows } from "@/features/assistant/components/workflows";

vi.mock("@/features/ideas/components/run-drawer", () => ({ useRunDrawer: () => ({ openRun: () => undefined, active: false }) }));

const NOW = "2026-12-21T04:42:00Z";
const ON = { enabled: true, chat: true, jev: false, watches: true };
const reply = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status }));
type Route = (url: string, init: RequestInit) => Promise<Response> | undefined;

function mockApi(status: object, route: Route) {
  const fetchMock = vi.fn((url: string, init: RequestInit = {}) => {
    if (url.endsWith("/status")) return reply(status);
    if (url.endsWith("/history")) return reply({ turns: [] });
    const answer = route(url, init);
    if (answer) return answer;
    if (url.endsWith("/workflows") && !init.method) return reply({ workflows: [], notices: [] });
    if (url.endsWith("/watches") && !init.method) return reply({ watches: [], notifications: [] });
    return reply({});
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}
const body = (init?: RequestInit) => JSON.parse(init!.body as string);
const calls = (f: ReturnType<typeof mockApi>, suffix: string, method?: string) =>
  f.mock.calls.filter(([url, init]) => url.endsWith(suffix) && init?.method === method);
const turn = (init: RequestInit, extra: object) => reply({ ...body(init), answer: "Done.", created_at: NOW, skill: "nifty", ...extra });

const app = () => (
  <AssistantProvider>
    <AskButton scope="INFY" />
    <AssistantPanel />
    <AssistantWatches />
  </AssistantProvider>
);
const member = (symbol: string, sector: string, extra = {}) => ({
  symbol, sector, weight_pct: 5, close: 100, net_profit: 10, profit_yoy_pct: 5, profitable: true, ema20: 1, ema50: 1, ema20_rising: true,
  rsi14: 55, relative_20d_pct: 1, above_low_40d_pct: 2, above_low_60d_pct: 3, strong: true, qualified: true, near_miss: false,
  weight_as_of: "2026-12-19", earnings_as_of: "2026-09-30", earnings_observed_at: NOW, ema20_5d_ago: 0.9, change_pct: 0.4,
  checks: { profitable: true, ema20_rising: null }, points: { "30": 1.5, "40": null, "50": 2 }, ...extra,
});
const report = {
  as_of: "2026-12-19",
  members: [member("INFY", "IT"), member("HDFCBANK", "Banks", { close: null, qualified: null, near_miss: true, earnings_as_of: null })],
  breadth: { advancing: { count: 30, known: 49, weight_pct: 60, covered_weight_pct: 98 }, profitable: { count: 2, known: 2, weight_pct: 10, covered_weight_pct: 10 }, strong: null, qualified: { count: 1, known: null, weight_pct: 5, covered_weight_pct: null } },
  attribution: { "30": { status: "ok", covered_sessions: 28, index_move: 12.3, residual: null, leaders: [{ symbol: "INFY", points: 4.2 }], laggards: null } },
  changes: { "1": { added: [], removed: null, newly_qualified: ["INFY"], dropped: [] } },
  sectors: null,
};
const preview = {
  recipe: { title: "Friday bank ranking", schedule: "weekly" }, sample: { summary: "3 banks ranked" }, description: "Every Friday after close, rank profitable bank members.",
  historical_matches: null, preview_id: "p1", next_run: "2026-12-25T10:30:00Z", expires_at: "2999-01-01T00:00:00Z",
};
const workflow = { id: "wf1", version: 3, recipe: { title: "Morning report", request: "NIFTY 50 report every morning", schedule: "morning" }, paused: false, next_run: NOW, last_run: null, last_status: null };

async function ask(text: string) {
  const user = userEvent.setup();
  render(app());
  await user.click(await screen.findByRole("button", { name: "Ask about INFY" }));
  await user.type(screen.getByRole("textbox", { name: "Message" }), text);
  await user.click(screen.getByRole("button", { name: "Send" }));
  return user;
}

afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
  delete (HTMLElement.prototype as { scrollIntoView?: unknown }).scrollIntoView;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("NIFTY brief", () => {
  it("works without chat, always asks about NIFTY, and shows unknowns explicitly", async () => {
    const f = mockApi({ ...ON, chat: false }, (url, init) => (url.endsWith("/turn") ? turn(init, { report }) : undefined));
    const user = userEvent.setup();
    render(app());
    await user.click(await screen.findByRole("button", { name: "Ask about INFY" }));
    await user.click(screen.getByRole("button", { name: "NIFTY brief" }));

    expect(await screen.findByText(/^NIFTY 50 · 19 Dec.* close$/)).toBeTruthy();
    expect(body(calls(f, "/turn", "POST")[0][1])).toMatchObject({ skill: "nifty", scope: "NIFTY" });
    // Qualified has a count but no total: the count stays, and the gap is named once.
    expect(screen.getByText("1 stock · 5.00% weight")).toBeTruthy();
    expect(screen.getByText("Number of stocks checked is unknown: qualified.")).toBeTruthy();
    expect(screen.getByText("Not in this report: strong.")).toBeTruthy();
    expect(screen.queryByText(/\b0 of |Unknown of/)).toBeNull(); // missing coverage is not zero
    expect(screen.getByText("30 of 49 checked · 60.00% of 98.00% weight checked")).toBeTruthy(); // advancing, with units
    expect(screen.getByText("Weights are estimates. Earnings may be from a later date.")).toBeTruthy();
    expect(screen.getAllByText("Net profit (source units)")).toHaveLength(2);
    expect(screen.getByText("Missing data (1)")).toBeTruthy();
    expect(screen.getByText("Closing price").parentElement!.textContent).toBe("Closing price (1): HDFCBANK");
    expect(screen.getByText("Earnings quarter").parentElement!.textContent).toBe("Earnings quarter (1): HDFCBANK");
    expect(screen.getByText("Not available: Closing price, Earnings quarter.")).toBeTruthy();
    expect(screen.getByText("Not assessed")).toBeTruthy(); // its unknown result, on its own row
    expect(screen.getByText("30 sessions · ok")).toBeTruthy();
    expect(screen.getByText("40 sessions · not in this report")).toBeTruthy();
    expect(screen.getByText(/Covered 28 of 30 sessions/)).toBeTruthy();
    expect(screen.getByText("Over 1 session")).toBeTruthy();
    expect(screen.getAllByText("10").length).toBeGreaterThan(0);
    expect(screen.getAllByText("5.00%").length).toBeGreaterThan(0);
    expect(screen.getByText(/Newly qualified: INFY/)).toBeTruthy();

    expect(screen.getByText("Showing 2 of 2")).toBeTruthy();
    await user.selectOptions(screen.getByLabelText("Filter members by sector"), "Banks");
    expect(screen.getByText("Showing 1 of 2")).toBeTruthy();
    await user.selectOptions(screen.getByLabelText("Filter members by sector"), "");
    await user.selectOptions(screen.getByLabelText("Filter members by status"), "Near miss");
    expect(screen.getByText("Showing 1 of 2")).toBeTruthy();
  });

  it("offers Schedule, which only prefills", async () => {
    const f = mockApi(ON, (url, init) => (url.endsWith("/turn") ? turn(init, { report }) : undefined));
    const user = await ask("brief");
    await user.click(await screen.findByRole("button", { name: /^Schedule:/ }));
    expect((screen.getByRole("textbox", { name: "Describe a report or rule" }) as HTMLTextAreaElement).value).toBe("NIFTY 50 report every morning");
    expect(calls(f, "/workflows/preview", "POST")).toHaveLength(0);
  });
});

describe("workflows", () => {
  it("previews a suggested workflow on demand and saves only on Confirm", async () => {
    const f = mockApi(ON, (url, init) =>
      url.endsWith("/turn") ? turn(init, { skill: "news", workflow_request: "Every Friday after close rank bank members" })
      : url.endsWith("/workflows/preview") ? reply(preview)
      : url.endsWith("/workflows/confirm") ? reply({ ...workflow, recipe: preview.recipe })
      : undefined,
    );
    const user = await ask("banks");
    await user.click(await screen.findByRole("button", { name: /^Preview schedule:/ }));
    expect(calls(f, "/workflows/preview", "POST")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Preview" }));

    expect(await screen.findByText(preview.description)).toBeTruthy();
    expect(screen.getByText(/Saved-close history unavailable/)).toBeTruthy();
    expect(screen.getByText(/next run .*IST/)).toBeTruthy();
    expect(body(calls(f, "/workflows/preview", "POST")[0][1])).toEqual({ text: "Every Friday after close rank bank members" });
    expect(calls(f, "/workflows/confirm", "POST")).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: "Confirm and save" }));
    expect(await screen.findByText(/Saved “Friday bank ranking”/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Reports and rules" }).getAttribute("href")).toBe("/alerts#updates");
    expect(body(calls(f, "/workflows/confirm", "POST")[0][1])).toEqual({ preview_id: "p1" });
  });

  it("shows a 422 detail and offers no Confirm; editing the text drops the preview", async () => {
    let refuse = true;
    mockApi(ON, (url) => (url.endsWith("/workflows/preview") ? (refuse ? reply({ detail: "Unsupported schedule" }, 422) : reply({ ...preview, historical_matches: 4, historical_sessions: 20 })) : undefined));
    const user = userEvent.setup();
    render(app());
    await user.click(await screen.findByRole("button", { name: "Ask about INFY" }));
    await user.click(screen.getByRole("button", { name: "More options" }));
    await user.click(screen.getByRole("button", { name: "New schedule" }));
    await user.type(screen.getByRole("textbox", { name: "Describe a report or rule" }), "sometimes");
    await user.click(screen.getByRole("button", { name: "Preview" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Unsupported schedule");
    expect(screen.queryByRole("button", { name: "Confirm and save" })).toBeNull();

    refuse = false;
    await user.click(screen.getByRole("button", { name: "Preview" }));
    await screen.findByRole("button", { name: "Confirm and save" });
    expect(screen.getByText(/matched in 4 of 20 complete sessions among the saved closes \(not all market history\)/)).toBeTruthy();
    await user.type(screen.getByRole("textbox", { name: "Describe a report or rule" }), "!");
    expect(screen.queryByRole("button", { name: "Confirm and save" })).toBeNull();
  });

  it("manages workflows in Alerts and reports a stale version", async () => {
    const f = mockApi(ON, (url, init) =>
      url.endsWith("/workflows") && !init.method ? reply({ workflows: [workflow], notices: [{ id: "r1", workflow_id: "wf1", version: 3, logical_at: NOW, summary: "Morning report ready" }] })
      : url.endsWith("/workflows/wf1/pause") ? reply({ detail: "Workflow changed elsewhere." }, 409)
      : url.endsWith("/workflows/wf1/run") ? reply({ result: { summary: "Ran just now" } })
      : url.endsWith("/workflows/runs/r1") ? reply({ id: "r1", workflow_id: "wf1", version: 3, logical_at: NOW, summary: "s", recipe: workflow.recipe, result: { summary: "Report body" } })
      : undefined,
    );
    const user = userEvent.setup();
    render(app());
    await user.click(await screen.findByText("Reports, rules and follows"));
    await user.click(await screen.findByRole("button", { name: "Pause" }));
    expect(body(calls(f, "/workflows/wf1/pause", "POST")[0][1])).toEqual({ version: 3 });
    expect((await screen.findByText(/Workflow changed elsewhere/)).textContent).toMatch(/list was refreshed/);
    await waitFor(() => expect(f.mock.calls.filter(([url, init]) => url.endsWith("/workflows") && !init?.method).length).toBeGreaterThan(1));

    await user.click(screen.getByRole("button", { name: "View" }));
    expect(await screen.findByText("Report body")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Run now" }));
    expect(await screen.findByText("Ran just now")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Edit" }));
    expect((screen.getByRole("textbox", { name: "Describe a report or rule" }) as HTMLTextAreaElement).value).toBe("NIFTY 50 report every morning");
  });
});

describe("one place per kind", () => {
  const of = (id: string, title: string, kind: string) => ({ ...workflow, id, recipe: { ...workflow.recipe, title, kind } });
  const lists = {
    workflows: [of("a", "Daily report", "report"), of("b", "Bank ranking", "screen"), of("c", "Saved screener", "analysis")],
    notices: ["a", "b", "c"].map((id) => ({ id: `r-${id}`, workflow_id: id, version: 3, logical_at: NOW, summary: `Result ${id}` })),
  };

  it.each([
    ["rankings", "Bank ranking", "Result b"],
    ["updates", "Daily report", "Result a"],
  ] as const)("shows only %s with their results", async (section, title, result) => {
    mockApi(ON, (url) => (url.endsWith("/workflows") ? reply(lists) : undefined));
    render(<AssistantWorkflows section={section} />);
    expect(await screen.findByText(title)).toBeTruthy();
    expect(screen.getByText(result)).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Run now" })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "View" })).toHaveLength(1);
  });

  it("opens and scrolls to the records for a link, after the status loads", async () => {
    const scroll = vi.fn();
    HTMLElement.prototype.scrollIntoView = scroll;
    window.history.replaceState(null, "", "/alerts#updates");
    mockApi(ON, (url) => (url.endsWith("/workflows") ? reply(lists) : undefined));
    render(<AssistantProvider><AssistantWatches /></AssistantProvider>);
    expect(await screen.findByText("Daily report")).toBeTruthy();
    const section = document.getElementById("updates") as HTMLDetailsElement;
    expect(section.open).toBe(true);
    expect(scroll).toHaveBeenCalled();
  });

  it("keeps delivery when watches are off, without follow or schedule requests", async () => {
    const f = mockApi({ ...ON, watches: false, delivery: true }, (url) =>
      url.endsWith("/delivery") ? reply({ active: false, status: "Off", settings: null, channels: [], unread: 0, events: [], digests: [] }) : undefined,
    );
    render(<AssistantProvider><AssistantWatches /></AssistantProvider>);
    expect(await screen.findByText("Updates and delivery")).toBeTruthy();
    expect(await screen.findByText("Updates and digests")).toBeTruthy();
    expect(f.mock.calls.some(([url]) => url.endsWith("/watches") || url.endsWith("/workflows"))).toBe(false);
  });
});

describe("answer extras", () => {
  const card = { title: "Breadth", as_of: NOW, source: "Synthetic", warnings: [], rows: [{ label: "Up", value: "32" }] };

  it.each([
    [{ open: "rankings", explained_by: "deepseek" }, "Open rankings", "/alerts/screeners?view=rankings", "Facts selected by DeepSeek"],
    [{ open: "updates", explained_by: "local" }, "Open reports and rules", "/alerts#updates", "Local summary"],
  ])("links to a fixed page and names the summary %#", async (extra, name, href, label) => {
    const f = mockApi(ON, (url, init) => (url.endsWith("/turn") ? turn(init, extra) : undefined));
    await ask("where");
    expect((await screen.findByRole("link", { name })).getAttribute("href")).toBe(href);
    expect(screen.getByText(label)).toBeTruthy();
    expect(f.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1); // only the question
  });

  it("ignores an unknown destination and claims no provider", async () => {
    mockApi(ON, (url, init) => (url.endsWith("/turn") ? turn(init, { open: "https://evil.example" }) : undefined));
    await ask("where");
    await screen.findByText("Done.");
    expect(screen.getByText("Done.").closest("li")!.querySelector("a")).toBeNull();
    expect(screen.queryByText(/verified figures|Local summary/)).toBeNull();
  });

  it("fills Summarise this for a market card without sending it", async () => {
    const f = mockApi(ON, (url, init) => (url.endsWith("/turn") ? turn(init, { skill: "breadth", scope: "INFY", card }) : undefined));
    const user = await ask("breadth");
    await user.click(await screen.findByRole("button", { name: "Summarise this" }));
    expect((screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement).value).toBe("Summarise this");
    expect(calls(f, "/turn", "POST")).toHaveLength(1);
  });
});

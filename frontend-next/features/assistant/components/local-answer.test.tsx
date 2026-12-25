import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AssistantProvider } from "@/features/assistant/components/assistant-provider";
import { AssistantChat } from "@/features/assistant/components/chat";
import type { LocalTool } from "@/features/assistant/lib/api";

const NOW = "2026-12-21T04:42:00Z";
const MODEL = "example-chat-1";
const ON = { enabled: true, chat: true, jev: false, watches: true, models: [MODEL], default_model: MODEL };
const card = { title: "Facts", as_of: NOW, source: "Synthetic", warnings: [], rows: [] };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

type Call = { path: string; method: string; body: Record<string, unknown> };
type Setup = { status?: object; history?: object[]; routes?: Record<string, (call: Call, n: number) => Response>; extra?: object };

const ROUTES: NonNullable<Setup["routes"]> = {
  "strategy-choices": () => json({ strategies: [{ id: "s1", name: "First setup" }, { id: "s2", name: "Second setup" }] }),
  "strategies/s1/chat": ({ body }) => json({ id: body.message_id, question: body.question, answer: "**Two** runs finished.", as_of: NOW, sources: ["run log"], engine: "ai", preview: { kind: "monitor", label: "Watch failures", action: "x" } }),
  "strategies/s2/chat": ({ body }) => json({ id: body.message_id, question: body.question, answer: `Second in ${body.mode}`, as_of: NOW, sources: [], engine: "local" }),
  journal: () => json({ summary: "Three settled trades.", trades: [], card }),
  research: () => json({ summary: "Two holdings have events.", card, warnings: ["One holding was not matched"] }),
  watches: () => json({ watches: [{ id: "w1", skill: "breadth", scope: "NIFTY", below: 12, results_only: false, paused: true, last_check: null, next_check: NOW, status: "ok" }], notifications: [] }),
  workflows: () => json({ workflows: [{ id: "f1", version: 1, recipe: { title: "Morning report", schedule: "morning" }, paused: false, next_run: NOW, last_run: null, last_status: null }], notices: [] }),
};

/** Answers each question with the next tool. `calls` holds only the private reads, `turns` what the general chat was sent. */
function open(tools: (LocalTool | null)[], { status = ON, history = [], routes = {}, extra = {} }: Setup = {}) {
  const calls: Call[] = [];
  const turns: Call["body"][] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
    const path = url.replace("/api/assistant/", "");
    const body = init.body ? JSON.parse(init.body as string) : {};
    if (path === "status") return json(status);
    if (path === "history") return json({ turns: history });
    if (path === "turn") {
      turns.push(body);
      return json({ ...body, answer: `Reply ${turns.length}`, created_at: NOW, skill: "conversation", local_tool: tools[turns.length - 1], ...extra });
    }
    const call = { path, method: init.method ?? "GET", body };
    calls.push(call);
    const route = { ...ROUTES, ...routes }[path];
    return route ? route(call, calls.filter((c) => c.path === path).length) : json({ detail: "Unexpected request" }, 404);
  }));
  const ui = (chat: boolean) => <AssistantProvider>{chat ? <AssistantChat /> : null}</AssistantProvider>;
  const user = userEvent.setup();
  const view = render(ui(true));
  const ask = async (text: string) => {
    const reply = `Reply ${turns.length + 1}`;
    await user.type(await screen.findByRole("textbox", { name: "Message" }), `${text}{Enter}`);
    await screen.findByText(reply);
  };
  return { user, calls, turns, ask, show: (chat: boolean) => view.rerender(ui(chat)) };
}
const panel = async () => within(await screen.findByRole("region", { name: "Private answer" }));

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("strategy", () => {
  it("asks the named strategy in the given mode once, with plain text, sources and no confirm", async () => {
    const { calls, ask } = open([{ agent: "strategy", mode: "paper", strategy_id: "s1" }], { extra: { open: "strategies", strategy_id: "s1", agents: ["strategy"] } });
    await ask("what happened in the last run");
    const p = await panel();
    expect(await p.findByText("**Two** runs finished.")).toBeTruthy(); // literal, not bold
    expect(p.getByText(/AI read the question.*Evidence: run log/)).toBeTruthy();
    expect(p.getByText("Practice")).toBeTruthy();
    expect(p.getByText(/Watch failures\. Nothing has changed/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Confirm/ })).toBeNull();
    expect(calls).toHaveLength(1);
    expect(calls[0]).toMatchObject({ path: "strategies/s1/chat", method: "POST", body: { mode: "paper", question: "what happened in the last run", model: MODEL } });
    // One link, from the panel.
    expect(screen.getAllByRole("link", { name: "Ask about this strategy" })).toHaveLength(1);
    expect(screen.queryByRole("link", { name: "Open Strategies" })).toBeNull();
    expect(screen.queryByText(/Checked with/)).toBeNull();
  });

  it("asks nothing until a strategy and a mode are chosen, and uses a new message for each choice", async () => {
    const { user, calls, ask } = open([{ agent: "strategy" }]);
    await ask("why was there no trade");
    const p = await panel();
    const select = await p.findByRole("combobox", { name: "Strategy" });
    expect(p.getByRole<HTMLButtonElement>("button", { name: "Real money" }).disabled).toBe(true);
    await user.selectOptions(select, "s2");
    expect(calls.map((c) => c.path)).toEqual(["strategy-choices"]);

    await user.click(p.getByRole("button", { name: "Dry run" }));
    expect(await p.findByText("Second in dry_run")).toBeTruthy();
    await user.click(p.getByRole("button", { name: "Practice" }));
    expect(await p.findByText("Second in paper")).toBeTruthy();
    expect(p.queryByText("Second in dry_run")).toBeNull();
    const [, first, second] = calls;
    expect(first.body.message_id).not.toBe(second.body.message_id);

    // Another strategy drops the answer that belongs to this one.
    await user.selectOptions(select, "s1");
    expect(p.queryByText("Second in paper")).toBeNull();
    expect(calls).toHaveLength(3);
  });

  it("uses a local choice only for a linked follow-up, without sending it to the general model", async () => {
    const extra: { local_origin?: unknown } = {};
    const { calls, user, ask, turns } = open([{ agent: "strategy" }, { agent: "strategy" }], { extra });
    await ask("Why did my strategy skip?");
    const p = await panel();
    await user.selectOptions(await p.findByRole("combobox", { name: "Strategy" }), "s2");
    await user.click(p.getByRole("button", { name: "Practice" }));
    await p.findByText("Second in paper");
    extra.local_origin = turns[0].message_id;
    await ask("And the fills?");
    await waitFor(() => expect(screen.getAllByText("Second in paper")).toHaveLength(2));
    expect(calls.map((c) => c.path)).toEqual(["strategy-choices", "strategies/s2/chat", "strategies/s2/chat"]);
    expect(JSON.stringify(turns)).not.toMatch(/s2|paper|Second in/);
  });

  it("retries a failed question under the same message", async () => {
    const { user, calls, ask } = open([{ agent: "strategy", mode: "live", strategy_id: "s1" }], {
      routes: { "strategies/s1/chat": (call, n) => (n === 1 ? json({ detail: "Records are busy" }, 503) : ROUTES["strategies/s1/chat"](call, n)) },
    });
    await ask("status");
    const p = await panel();
    expect((await p.findByRole("alert")).textContent).toContain("Records are busy");
    await user.click(p.getByRole("button", { name: "Try again" }));
    expect(await p.findByText("**Two** runs finished.")).toBeTruthy();
    expect(calls[1].body).toEqual(calls[0].body);
  });
});

describe("journal", () => {
  it("passes the question, mode and window as given, and states the period covered", async () => {
    const period_scope = { mode: "live", from_date: "2026-12-14", to_date: "2026-12-18", through: "2026-12-18T23:59:59+05:30", partial: false };
    const { calls, ask } = open([{ agent: "journal", mode: "live", journal: { period: "range", from_date: "2026-12-14", date: "2026-12-18" } }], {
      routes: { journal: () => json({ summary: "Three settled trades.", trades: [], card, period_scope }) },
    });
    await ask("how did my trades go");
    const p = await panel();
    expect(await p.findByText("Three settled trades.")).toBeTruthy();
    expect(p.getByText(/Period covered:/).textContent).toMatch(/Real money.*14 Dec 2026 to .*18 Dec 2026/);
    expect(calls).toEqual([{ path: "journal", method: "POST", body: { mode: "live", period: "range", from_date: "2026-12-14", date: "2026-12-18", question: "how did my trades go" } }]);
  });

  it.each([undefined, "dry_run"] as const)("lets the user pick when the mode is %s", async (mode) => {
    const { user, calls, ask } = open([{ agent: "journal", mode }]);
    await ask("my week");
    const p = await panel();
    expect(calls).toHaveLength(0);
    expect(p.queryByRole("button", { name: "Dry run" })).toBeNull();
    await user.click(p.getByRole("button", { name: "Practice" }));
    expect(await p.findByText("Three settled trades.")).toBeTruthy();
    expect(calls.map((c) => c.body)).toEqual([{ mode: "paper", question: "my week" }]);
  });
});

describe("portfolio", () => {
  it("checks live holdings and says what that covers", async () => {
    const { calls, ask } = open([{ agent: "portfolio", mode: "live" }]);
    await ask("any events for my holdings");
    const p = await panel();
    expect(await p.findByText("Two holdings have events.")).toBeTruthy();
    expect(p.getByText("Real money")).toBeTruthy();
    expect(p.getByText(/Practice positions, value and profit are not included/)).toBeTruthy();
    expect(p.getByText("One holding was not matched")).toBeTruthy();
    expect(calls.map((c) => c.body)).toEqual([{ kind: "exposure" }]);
  });

  it("does not turn a practice question into a live one", async () => {
    const { user, calls, ask } = open([{ agent: "portfolio", mode: "paper" }]);
    await ask("my practice positions");
    const p = await panel();
    expect(p.getByText(/Practice positions are not covered/)).toBeTruthy();
    expect(calls).toHaveLength(0);
    await user.click(p.getByRole("button", { name: "Check live holdings" }));
    expect(await p.findByText("Two holdings have events.")).toBeTruthy();
  });
});

describe("automation", () => {
  it("lists current follows and schedules without changing them", async () => {
    const { calls, ask } = open([{ agent: "automation", action: "list" }]);
    await ask("what is scheduled");
    const p = await panel();
    expect((await p.findByRole("list", { name: "Follows" })).textContent).toMatch(/NIFTY breadth · fewer than 12 advancing.*Paused/);
    expect(p.getByRole("list", { name: "Schedules" }).textContent).toMatch(/Morning report.*Every morning/);
    expect(calls.map((c) => [c.path, c.method])).toEqual([["watches", "GET"], ["workflows", "GET"]]);
  });

  it("says which list is missing when only one loads", async () => {
    const { ask } = open([{ agent: "automation" }], { routes: { watches: () => json({}, 500) } });
    await ask("what is scheduled");
    const p = await panel();
    expect(await p.findByText("Follows could not be loaded.")).toBeTruthy();
    expect(p.getByText("Morning report")).toBeTruthy();
  });

  it("opens one draft and sends nothing before Preview", async () => {
    const { calls, ask } = open([{ agent: "automation", action: "draft" }], { extra: { workflow_request: "NIFTY 50 report every morning" } });
    await ask("send me a report");
    const field = await screen.findByRole<HTMLTextAreaElement>("textbox", { name: "Describe a report or rule" });
    expect(field.value).toBe("NIFTY 50 report every morning");
    expect(screen.queryByRole("button", { name: /^Preview schedule/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Confirm and save" })).toBeNull();
    expect(calls).toHaveLength(0);
  });

  it("reads nothing while schedules are turned off", async () => {
    const { calls, ask } = open([{ agent: "automation", action: "list" }], { status: { ...ON, watches: false } });
    await ask("what is scheduled");
    expect(await screen.findByText(/turned off on this server/)).toBeTruthy();
    expect(calls).toHaveLength(0);
  });
});

describe("alert", () => {
  const infy = { instrument: "NSE:INFY", metric: "price", value: 1600 } as const;
  const target = (name: string) => new URL(screen.getByRole<HTMLAnchorElement>("link", { name }).href);
  const draft = (name: string) => JSON.parse(target(name).searchParams.get("draft") ?? "null");

  it("offers both directions when none was stated, and saves nothing", async () => {
    // Alerts are separate from schedules, so they work while those are off.
    const { calls, ask } = open([{ agent: "alert", action: "draft", alert: infy }], { status: { ...ON, watches: false }, extra: { open: "alerts" } });
    await ask("alert me when INFY crosses 1600");
    expect(target("Crosses above 1,600").pathname).toBe("/alerts/new");
    expect(draft("Crosses above 1,600")).toEqual({ ...infy, op: "crosses_above" });
    expect(draft("Crosses below 1,600")).toEqual({ ...infy, op: "crosses_below" });
    expect(calls).toHaveLength(0);
  });

  it("opens a saved turn's RSI draft with its visible defaults", async () => {
    const alert = { instrument: "NSE:RELIANCE", metric: "rsi", op: "crosses_below", value: 30, period: 14, timeframe: "day" };
    const turn = { message_id: "m1", thread_id: "t1", text: "tell me", scope: "NIFTY", answer: "See below.", created_at: NOW, skill: "unsupported", open: "alerts", local_tool: { agent: "alert", action: "draft", alert } };
    const { calls } = open([], { history: [turn] });
    await screen.findByRole("link", { name: "Review alert" });
    expect(draft("Review alert")).toEqual(alert);
    expect(calls).toHaveLength(0);
  });

  it("keeps both EMA periods and asks for the crossing direction", async () => {
    const alert = { instrument: "NSE:INFY", metric: "ema", period: 9, than: 18, timeframe: "day" } as const;
    const { ask, calls } = open([{ agent: "alert", action: "draft", alert }], { extra: { open: "alerts" } });
    await ask("alert me when INFY EMA 9 crosses EMA 18");
    expect(draft("Crosses above EMA 18")).toEqual({ ...alert, op: "crosses_above" });
    expect(draft("Crosses below EMA 18")).toEqual({ ...alert, op: "crosses_below" });
    expect(calls).toHaveLength(0);
  });

  it("passes a candle percentage to the editor without interpreting it as a price", async () => {
    const alert = { instrument: "NSE:INFY", metric: "change", value: 2, op: "falls_pct", timeframe: "5minute" } as const;
    const { ask } = open([{ agent: "alert", action: "draft", alert }], { extra: { open: "alerts" } });
    await ask("alert me when INFY falls 2% on 5m");
    expect(draft("Review alert")).toEqual(alert);
  });

  it("only searches Alerts for one to change", async () => {
    const { calls, ask } = open([{ agent: "alert", action: "find", query: "M&M" }], { extra: { open: "alerts" } });
    await ask("pause my alert");
    const { pathname, searchParams } = target("Find “M&M” in Alerts");
    expect([pathname, searchParams.get("q"), searchParams.get("filter")]).toEqual(["/alerts", "M&M", "all"]);
    expect(calls).toHaveLength(0);
  });

  it("falls back to Alerts when the fields are not understood", async () => {
    const { ask } = open([{ agent: "alert", action: "draft", alert: { ...infy, value: -1 } }], { extra: { open: "alerts" } });
    await ask("alert me");
    expect(screen.queryByRole("link", { name: /Crosses|Review alert/ })).toBeNull();
    expect(screen.getAllByRole("link").some((link) => /^\/alerts\b(?!.*draft)/.test(link.getAttribute("href") ?? ""))).toBe(true);
  });
});

describe("staying private and not repeating", () => {
  it("reads nothing when the question must be refined first", async () => {
    const { calls, ask } = open([{ agent: "journal", mode: "live", clarify: true }]);
    await ask("everything ever");
    expect(screen.getByRole("link", { name: "Open private tools" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Show private answer" })).toBeNull();
    expect(calls).toHaveLength(0);
  });

  it("does not read by itself for history, only on a press", async () => {
    const turn = { message_id: "m1", thread_id: "t1", text: "what happened", scope: "NIFTY", answer: "See below.", created_at: NOW, skill: "conversation", local_tool: { agent: "strategy", mode: "live", strategy_id: "s1" } };
    const { user, calls } = open([], { history: [turn] });
    const button = await screen.findByRole("button", { name: "Show private answer" });
    expect(calls).toHaveLength(0);
    await user.click(button);
    expect(await screen.findByText("**Two** runs finished.")).toBeTruthy();
    expect(calls).toHaveLength(1);
  });

  it("does not read again when the chat is closed and reopened", async () => {
    const { calls, ask, show } = open([{ agent: "portfolio", mode: "live" }]);
    await ask("my holdings");
    await screen.findByText("Two holdings have events.");
    show(false);
    show(true);
    expect(await screen.findByRole("button", { name: "Show private answer" })).toBeTruthy();
    expect(screen.queryByText("Two holdings have events.")).toBeNull();
    expect(calls).toHaveLength(1);
  });

  it("keeps the private answer out of the next question, and in view above it", async () => {
    const { calls, turns, ask } = open([{ agent: "portfolio", mode: "live" }, null]);
    await ask("my holdings");
    await screen.findByText("Two holdings have events.");
    await ask("what is breadth");
    await waitFor(() => expect(turns).toHaveLength(2));
    expect(JSON.stringify(turns)).not.toMatch(/Two holdings|not matched/);
    expect(screen.getByText("Two holdings have events.")).toBeTruthy();
    expect(calls).toHaveLength(1);
  });
});

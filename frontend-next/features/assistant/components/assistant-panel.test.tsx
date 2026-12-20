import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AskButton } from "@/features/assistant/components/ask-button";
import { AssistantPanel } from "@/features/assistant/components/assistant-panel";
import { AssistantProvider } from "@/features/assistant/components/assistant-provider";
import { AssistantWatches, REFRESH_MS } from "@/features/assistant/components/assistant-watches";

const drawer = vi.hoisted(() => ({ active: false }));
vi.mock("@/features/ideas/components/run-drawer", () => ({ useRunDrawer: () => ({ openRun: () => undefined, active: drawer.active }) }));

const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
const ON = { enabled: true, chat: true, jev: false, watches: true };
const NOW = "2026-12-21T04:42:00Z";

type Route = (url: string, init: RequestInit) => Promise<Response> | undefined;

/** status and history are fixed; `route` answers the rest, with empty-but-valid defaults for the lists. */
function mockApi(status: object, route: Route = () => undefined) {
  const fetchMock = vi.fn((url: string, init: RequestInit = {}) => {
    if (url.endsWith("/status")) return json(status);
    if (url.endsWith("/history")) return json({ turns: [] });
    const answer = route(url, init);
    if (answer) return answer;
    if (url.endsWith("/watches") && !init.method) return json({ watches: [], notifications: [] });
    if (url.endsWith("/preferences") && !init.method) return json({ scopes: [] });
    return json({});
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}
type Fetch = ReturnType<typeof mockApi>;
const find = (fetchMock: Fetch, suffix: string, method?: string) =>
  fetchMock.mock.calls.find(([url, init]) => url.endsWith(suffix) && init?.method === method);
const answer = (init: RequestInit, extra = {}) => json({ ...JSON.parse(init.body as string), answer: "ok", created_at: NOW, skill: "news", ...extra });

// A function, so render and rerender always get a fresh element tree.
const app = () => (
  <AssistantProvider>
    <AskButton scope="INFY" />
    <AssistantPanel />
    <AssistantWatches />
  </AssistantProvider>
);

async function ask(text: string) {
  const user = userEvent.setup();
  render(app());
  await user.click(await screen.findByRole("button", { name: "Ask about INFY" }));
  await user.type(screen.getByRole("textbox", { name: "Ask about INFY" }), text);
  await user.click(screen.getByRole("button", { name: "Send" }));
  return user;
}

afterEach(() => {
  cleanup();
  drawer.active = false;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("assistant", () => {
  it("renders nothing when disabled", async () => {
    const fetchMock = mockApi({ enabled: false, chat: false, jev: false, watches: false });
    render(app());
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows the privacy note, sends a scoped turn with the header and shows evidence", async () => {
    const fetchMock = mockApi({ ...ON, jev: true }, (url, init) =>
      url.endsWith("/turn")
        ? answer(init, { card: { title: "Breadth", as_of: NOW, source: "Kite quotes", warnings: ["2 missing"], rows: [{ label: "Up", value: "32" }] } })
        : undefined,
    );
    const user = userEvent.setup();
    render(app());
    await user.click(await screen.findByRole("button", { name: "Ask about INFY" }));
    expect(screen.getByText(/sent to DeepSeek.*public headlines go to Jev/)).toBeTruthy();
    await user.type(screen.getByRole("textbox", { name: "Ask about INFY" }), "Is it broad?{Enter}");

    expect(await screen.findByText("2 missing")).toBeTruthy();
    const [, init] = find(fetchMock, "/turn", "POST")!;
    expect((init!.headers as Record<string, string>)["X-Kite-Assistant"]).toBe("1");
    expect(init!.credentials).toBe("same-origin");
    expect(JSON.parse(init!.body as string)).toMatchObject({ text: "Is it broad?", scope: "INFY" });
  });

  it("retries with the same message id", async () => {
    const ids: string[] = [];
    const fetchMock = mockApi(ON, (url, init) => {
      if (!url.endsWith("/turn")) return undefined;
      ids.push(JSON.parse(init.body as string).message_id);
      return ids.length === 1 ? Promise.resolve(new Response("", { status: 500 })) : answer(init);
    });
    const user = await ask("News?");
    await user.click(await screen.findByRole("button", { name: "Retry" }));
    expect(await screen.findByText("ok")).toBeTruthy();
    expect(ids[0]).toBe(ids[1]);
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith("/turn"))).toHaveLength(2);
  });

  it("closes on Escape and hides while a run drawer is open, keeping the draft", async () => {
    const fetchMock = mockApi(ON);
    const user = userEvent.setup();
    const view = render(app());
    await user.click(await screen.findByRole("button", { name: "Ask about INFY" }));
    await user.type(screen.getByRole("textbox", { name: "Ask about INFY" }), "draft");
    drawer.active = true;
    view.rerender(app());
    expect(screen.queryByRole("complementary", { name: "Assistant" })).toBeNull();
    drawer.active = false;
    view.rerender(app());
    expect((screen.getByRole("textbox", { name: "Ask about INFY" }) as HTMLTextAreaElement).value).toBe("draft");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("textbox", { name: "Ask about INFY" })).toBeNull();
    expect(fetchMock.mock.calls.some(([url]) => url.includes("/preferences"))).toBe(false); // memory is off
  });

  it("saves a follow only after an explicit confirmation, with the edited condition", async () => {
    const watch = { skill: "breadth", scope: "NIFTY", below: null, results_only: false };
    const fetchMock = mockApi(ON, (url, init) => (url.endsWith("/turn") ? answer(init, { watch }) : undefined));
    const user = await ask("Is it broad?");
    await user.click(await screen.findByRole("button", { name: "Follow…" }));
    expect(find(fetchMock, "/watches", "POST")).toBeUndefined();
    const field = screen.getByRole("spinbutton");
    expect((field as HTMLInputElement).value).toBe("12");
    await user.clear(field);
    await user.type(field, "99");
    expect((screen.getByRole("button", { name: "Save follow" }) as HTMLButtonElement).disabled).toBe(true);
    await user.clear(field);
    await user.type(field, "15");
    await user.click(screen.getByRole("button", { name: "Save follow" }));
    expect(await screen.findByText(/Following NIFTY/)).toBeTruthy();
    const [, init] = find(fetchMock, "/watches", "POST")!;
    expect(JSON.parse(init!.body as string)).toEqual({ skill: "breadth", scope: "NIFTY", below: 15, results_only: false });
    expect((init!.headers as Record<string, string>)["X-Kite-Assistant"]).toBe("1");
  });

  it("bounds a BANKNIFTY follow at 14", async () => {
    const watch = { skill: "breadth", scope: "BANKNIFTY", below: 30, results_only: false };
    mockApi(ON, (url, init) => (url.endsWith("/turn") ? answer(init, { watch }) : undefined));
    const user = await ask("Broad?");
    await user.click(await screen.findByRole("button", { name: "Follow…" }));
    const field = screen.getByRole("spinbutton") as HTMLInputElement;
    expect(field.max).toBe("14");
    expect(field.value).toBe("12"); // 30 is out of range, so the default applies
    await user.clear(field);
    await user.type(field, "15");
    expect((screen.getByRole("button", { name: "Save follow" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("lists follows in Alerts and pauses one", async () => {
    const row = { id: "w1", skill: "news", scope: "INFY", below: null, results_only: true, paused: false, last_check: null, next_check: NOW, status: "ok" };
    const fetchMock = mockApi(ON, (url, init) => (init.method === "PATCH" ? json({}) : url.endsWith("/watches") ? json({ watches: [row], notifications: [] }) : undefined));
    const user = userEvent.setup();
    render(app());
    await user.click(await screen.findByText(/Assistant follows/));
    await user.click(await screen.findByRole("button", { name: "Pause" }));
    const [url, init] = find(fetchMock, "/watches/w1", "PATCH")!;
    expect(url).toContain("/api/assistant/watches/w1");
    expect(JSON.parse(init!.body as string)).toEqual({ paused: true });
  });

  it("refreshes follows periodically while enabled", async () => {
    const timers = vi.spyOn(globalThis, "setInterval");
    const fetchMock = mockApi(ON);
    render(app());
    await screen.findByText(/Assistant follows/);
    const watchGets = () => fetchMock.mock.calls.filter(([url, init]) => url.endsWith("/watches") && !init?.method).length;
    expect(watchGets()).toBe(1);
    // Follows and workflows each poll on their own timer.
    const ticks = timers.mock.calls.filter(([, ms]) => ms === REFRESH_MS).map(([tick]) => tick as () => void);
    await act(async () => ticks.forEach((tick) => tick()));
    expect(watchGets()).toBe(2);
  });

  it("offers an optional results preference, explained first, and forgets it from History", async () => {
    let scopes: string[] = [];
    const fetchMock = mockApi({ ...ON, memory: true }, (url, init) => {
      if (url.endsWith("/turn")) return answer(init, { skill: "news" });
      if (url.endsWith("/preferences") && init.method === "POST") scopes = [JSON.parse(init.body as string).scope];
      else if (url.includes("/preferences/")) scopes = [];
      else if (!url.includes("/preferences")) return undefined;
      return json({ scopes });
    });
    const user = await ask("Results?");
    expect(find(fetchMock, "/preferences", undefined)).toBeTruthy(); // fetched on opening

    await user.click(await screen.findByRole("button", { name: "Remember for INFY…" }));
    expect(screen.getByText(/Only this preference.*is sent to Hindsight/)).toBeTruthy();
    expect(find(fetchMock, "/preferences", "POST")).toBeUndefined(); // no auto-save

    await user.click(screen.getByRole("button", { name: "Save preference" }));
    expect(await screen.findByText(/Prefer published results for INFY news\./)).toBeTruthy();
    const [, init] = find(fetchMock, "/preferences", "POST")!;
    expect(JSON.parse(init!.body as string)).toEqual({ scope: "INFY" });
    expect((init!.headers as Record<string, string>)["X-Kite-Assistant"]).toBe("1");

    await user.click(screen.getByRole("button", { name: "History" }));
    const forget = screen.getAllByRole("button", { name: "Forget preference for INFY" });
    expect(forget).toHaveLength(2); // on the answer and in the saved list
    await user.click(forget[1]);
    expect(find(fetchMock, "/preferences/INFY", "DELETE")).toBeTruthy();
    await waitFor(() => expect(screen.queryAllByRole("button", { name: "Forget preference for INFY" })).toHaveLength(0));
  });
});

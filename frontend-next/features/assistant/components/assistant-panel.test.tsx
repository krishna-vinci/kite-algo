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

/** Everything that is not the conversation sits behind one button. */
async function openOptions(user: ReturnType<typeof userEvent.setup>) {
  const toggle = screen.getByRole("button", { name: "More options" });
  if (toggle.getAttribute("aria-expanded") !== "true") await user.click(toggle);
}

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
  drawer.active = false;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("follow-ups", () => {
  /** Two charts to ask from. `reply` changes what the server says about a turn. */
  async function start(reply: (sent: { text: string }) => object = () => ({}), status: object = ON) {
    const sent: { text: string; scope: string; thread_id: string }[] = [];
    mockApi(status, (url, init) => {
      if (!url.endsWith("/turn")) return undefined;
      const body = JSON.parse(init.body as string);
      sent.push(body);
      return answer(init, { answer: `Answer to ${body.text}`, ...reply(body) });
    });
    const user = userEvent.setup();
    render(<AssistantProvider><AskButton scope="INFY" /><AskButton scope="NIFTY" /><AssistantPanel /></AssistantProvider>);
    const from = async (scope: string) => user.click(await screen.findByRole("button", { name: `Ask about ${scope}` }));
    const send = async (text: string) => {
      await user.type(screen.getByRole("textbox", { name: "Message" }), `${text}{Enter}`);
      await screen.findByText(`Answer to ${text}`);
    };
    const option = async (name: string) => {
      await openOptions(user);
      await user.click(screen.getByRole("button", { name }));
    };
    const scopeTo = async (scope: string) => {
      await openOptions(user);
      await user.selectOptions(screen.getByRole("combobox", { name: "Scope" }), scope);
    };
    return { user, sent, from, send, option, scopeTo };
  }

  it("shows local checks on quota loss and recovers on the next successful question without a reload", async () => {
    const status = { ...ON };
    const { from, send, sent } = await start(({ text }) => {
      status.chat = text !== "unavailable";
      return { skill: status.chat ? "breadth" : "unsupported" };
    }, status);
    await from("NIFTY");
    await send("unavailable");
    expect(await screen.findByText(/AI is unavailable/)).toBeTruthy();
    expect(screen.getByText("NIFTY brief").closest("details")).toBeNull();
    await send("recovered");
    await waitFor(() => expect(screen.queryByText(/AI is unavailable/)).toBeNull());
    expect(screen.getByText("Answer to unavailable")).toBeTruthy();
    expect(sent.map((m) => m.text)).toEqual(["unavailable", "recovered"]);
  });

  it("stays in the chat for the same instrument and starts a new one for another", async () => {
    const { sent, from, send } = await start();
    await from("INFY");
    await send("first");
    await from("INFY");
    await send("second");
    expect(sent[1]).toMatchObject({ scope: "INFY", thread_id: sent[0].thread_id });
    await from("NIFTY");
    expect(screen.queryByText("Answer to first")).toBeNull();
    await send("third");
    expect(sent[2].scope).toBe("NIFTY");
    expect(sent[2].thread_id).not.toBe(sent[0].thread_id);
  });

  it("explains that changing scope clears old filters and allows a fresh thread", async () => {
    const { user, sent, from, send, scopeTo } = await start();
    await from("NIFTY");
    await send("first");
    expect(screen.queryByRole("button", { name: "Start fresh" })).toBeNull();
    await scopeTo("BANKNIFTY");
    expect(screen.getByText(/Now asking about BANKNIFTY. Previous NIFTY filters cleared/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Start fresh" }));
    expect(screen.queryByText(/Now asking about/)).toBeNull();
    await send("second");
    expect(sent[1].scope).toBe("BANKNIFTY");
    expect(sent[1].thread_id).not.toBe(sent[0].thread_id);
  });

  it("shows the actual analysis window, then drops it on a scope change", async () => {
    const { from, send, scopeTo } = await start(() => ({ recipe: { kind: "analysis", analysis: "movement", windows: [15] } }));
    await from("NIFTY");
    await send("last fifteen minutes");
    expect(screen.getByText(/NIFTY · Last 15 min/)).toBeInTheDocument();
    await scopeTo("BANKNIFTY");
    expect(screen.queryByText(/Last 15 min/)).not.toBeInTheDocument();
  });

  it("says how old a folded table is and that it has notes", async () => {
    const card = { title: "Snapshot", as_of: "2026-12-18T10:00:00Z", source: "Synthetic", warnings: ["1 stock missing", "Old weights"], rows: [], table: { columns: ["Stock"], rows: [["ALPHA"]] } };
    const { from, send } = await start(({ text }) => ({ card: text === "first" ? card : { ...card, as_of: "", warnings: [] } }));
    await from("NIFTY");
    await send("first");
    await send("second");
    const [first, second] = screen.getAllByText("Snapshot").map((title) => title.closest("summary")!);
    expect(first.closest("details")!.open).toBe(false);
    expect(first.textContent).toMatch(/View table · as of 18 Dec.*15:30 IST · 2 notes$/);
    expect(second.textContent).toBe("SnapshotView table · data time unknown");
  });

  it("leaves History when something is asked, so the answer is in view", async () => {
    const { from, send, option } = await start();
    const back = () => screen.queryByRole("button", { name: "Back to chat" });
    await from("NIFTY");
    await send("first");
    await option("History");
    expect(back()).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Options" })).toBeNull();
    await send("second");
    expect(back()).toBeNull();
    await option("History");
    await option("Breadth");
    expect(await screen.findByText("Answer to Breadth")).toBeTruthy();
    expect(back()).toBeNull();
  });

  it("scrolls to the start of the latest answer", async () => {
    const { from, send } = await start();
    await from("NIFTY");
    vi.spyOn(HTMLElement.prototype, "offsetTop", "get").mockImplementation(function (this: HTMLElement) {
      return this.tagName === "LI" ? 500 : 100;
    });
    await send("first");
    expect(screen.getByRole("log").scrollTop).toBe(400);
  });

  it("helps with a screen it cannot run, without developer notes", async () => {
    const { from, send } = await start(() => ({ analysis_gap: true }));
    await from("NIFTY");
    await send("stocks near VWAP");
    expect(screen.getByText(/^To try again, name NIFTY 50/)).toBeTruthy();
    expect(screen.queryByText(/developer|baseline/i)).toBeNull();
  });

  describe("trying a question", () => {
    const HOUR = "How many NIFTY 50 stocks gained in the last hour?";
    const SESSION = "When is the next NSE session?";
    const examples = () => screen.queryByText("Try a question");
    const box = () => screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;

    it.each([
      ["with the chat model", ON],
      ["without it", { ...ON, chat: false }],
    ])("fills the box from More options and sends only on request, %s", async (_, status) => {
      const { user, sent, from, send } = await start(undefined, status);
      await from("NIFTY");
      expect(examples()).toBeNull(); // an empty chat shows no menu
      // The quick checks are in view only when the model cannot answer.
      expect(Boolean(screen.queryByRole("button", { name: "NIFTY brief" }))).toBe(!status.chat);
      await openOptions(user);
      expect(screen.getAllByRole("button", { name: "NIFTY brief" })).toHaveLength(1);
      const fold = examples()!.closest("details")!;
      expect(fold.open).toBe(false);
      expect([...fold.querySelectorAll("button")].map((b) => b.textContent)).toEqual([
        HOUR, "Investigate NIFTY 50 breadth and what drove the last hour", "NIFTY 50 price velocity over 15 minutes, 1 hour, 2 hours, 5 hours", "NIFTY 50 IT stocks EMA 8, 16, 50 and RSI 14", SESSION, "Show Zerodha bulletins",
      ]);
      await user.click(examples()!);
      await user.click(screen.getByRole("button", { name: HOUR }));
      expect(box().value).toBe(HOUR);
      expect(examples()).toBeNull(); // the options fold away
      await openOptions(user);
      await user.click(examples()!); // changing the pick is fine
      await user.click(screen.getByRole("button", { name: SESSION }));
      expect(box().value).toBe(SESSION);
      expect(document.activeElement).toBe(box());
      expect(sent).toHaveLength(0);

      await user.clear(box());
      await user.type(box(), "my own");
      await openOptions(user);
      expect(examples()).toBeNull();
      expect(box().value).toBe("my own");
      await user.clear(box());
      expect(examples()).toBeTruthy();
      await send(SESSION);
      expect(sent).toHaveLength(1);
      expect(sent[0]).toMatchObject({ text: SESSION, scope: "NIFTY" });
      expect(examples()).toBeNull();
    });

    it("offers NIFTY examples only for NIFTY, and folds the options by Escape or on a choice", async () => {
      const { user, from, option, scopeTo } = await start();
      const options = () => screen.queryByRole("group", { name: "Options" });
      await from("INFY");
      await openOptions(user);
      expect(examples()).toBeNull();
      await scopeTo("NIFTY");
      expect(examples()).toBeTruthy();
      await scopeTo("BANKNIFTY");
      expect(examples()).toBeNull();

      await user.keyboard("{Escape}");
      expect(options()).toBeNull();
      expect(box()).toBeTruthy(); // the panel itself stays
      expect(document.activeElement).toBe(screen.getByRole("button", { name: "More options" }));

      await option("New schedule");
      expect(options()).toBeNull();
      expect(screen.getByRole("textbox", { name: "Describe a report or rule" })).toBeTruthy();
    });
  });

  describe("exploring a result", () => {
    const COLUMNS = ["Stock", "15m %", "Day %", "Motion", "Est. points"];
    const ROW = ["ALPHA", -1.2, -0.4, "Falling", -3];
    const movement = ({ rows = [ROW], recipe = {}, as_of = new Date().toISOString() }: { rows?: (string | number | null)[][]; recipe?: object; as_of?: string } = {}) => ({
      recipe: { kind: "analysis", analysis: "movement", windows: [15], ...recipe },
      card: { title: "Movement", as_of, source: "Synthetic", warnings: [], rows: [], table: { columns: COLUMNS, rows } },
    });
    const explore = () => screen.queryByText("Explore this result");
    const box = () => screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
    const offered = () => [...explore()!.closest("details")!.querySelectorAll("button")].map((b) => b.textContent);
    const DOWN = "Which of those are still down today?";
    const MOTION = ["Which of those reversed up?", "Which of those are rising faster?"];
    const POINTS = "Which of those contributed the most points?";
    const PERIOD = "Make that 30 minutes";
    const ABOVE = "Which of those are above all their EMAs?";
    const ALIGNMENT = ["Which of those have bullish EMA alignment?", "Which of those have bearish EMA alignment?"];
    const RSI = ["Which of those have RSI above 60?", "Which of those have RSI below 40?"];
    const DRAGS = "Which of those were the biggest drags?";
    const TECHNICAL = ["Symbol", "Close", "EMA 9", "EMA 21", "RSI 14", "Points (30)", "EMA alignment"];
    const technical = (columns: string[], ...rows: (string | number | null)[][]) => ({
      recipe: { kind: "analysis", analysis: "technicals", windows: [15], emas: [9, 21] },
      card: { title: "Technicals", as_of: "2026-12-18T10:00:00Z", source: "Synthetic", warnings: [], rows: [], table: { columns, rows } },
    });

    it("fills an editable question without sending it, and never replaces the user's own words", async () => {
      // A narrowed answer is a snapshot: the server sends its table without a recipe.
      const { user, sent, from, send } = await start(({ text }) => (text === DOWN ? { card: movement().card } : movement()));
      await from("NIFTY");
      await send("which fell");
      expect(offered()).toEqual([DOWN, ...MOTION, POINTS, PERIOD]);
      expect(explore()!.closest("details")!.open).toBe(false);
      expect(screen.getByText(/^Same stocks, same data as of .* IST$/)).toBeTruthy();
      expect(screen.getByText("Fresh calculation, with a new cutoff time")).toBeTruthy();
      const fold = explore()!.closest("details")!;
      expect(screen.getByRole("log").contains(fold)).toBe(true);
      expect(screen.getByText("Answer to which fell").compareDocumentPosition(fold) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

      await user.click(explore()!);
      await user.click(screen.getByRole("button", { name: DOWN }));
      expect(fold.open).toBe(false);
      await user.click(explore()!); // changing the pick is fine
      await user.click(screen.getByRole("button", { name: POINTS }));
      expect(fold.open).toBe(false);
      expect(box().value).toBe(POINTS);
      expect(document.activeElement).toBe(box());
      expect(sent).toHaveLength(1);

      await user.clear(box());
      await user.type(box(), "my own");
      expect(explore()).toBeNull();
      expect(box().value).toBe("my own");
      await user.clear(box());
      expect(explore()).toBeTruthy();

      await send(DOWN);
      expect(sent[1]).toMatchObject({ text: DOWN, scope: "NIFTY", thread_id: sent[0].thread_id });
      expect(explore()).toBeNull();
      expect(screen.getAllByRole("link", { name: "Save to Screeners" })).toHaveLength(1); // only the original screen
    });

    it.each([
      ["Motion and points are unknown", movement({ rows: [["ALPHA", -1.2, 0, null, null]] }), [DOWN, PERIOD]],
      ["the day change is unknown", movement({ rows: [["ALPHA", -1.2, null, "Falling", -3]] }), [...MOTION, POINTS, PERIOD]],
      ["the result is from an earlier day", movement({ as_of: "2020-01-01T05:00:00Z" }), [...MOTION, POINTS, PERIOD]],
      ["the cutoff is unknown", movement({ as_of: "" }), [PERIOD]],
      ["the period is already 30 minutes", movement({ recipe: { windows: [30] } }), [DOWN, ...MOTION, POINTS]],
    ])("offers only what fits when %s", async (_, reply, expected) => {
      const { from, send } = await start(() => reply);
      await from("NIFTY");
      await send("which fell");
      expect(offered()).toEqual(expected);
    });

    describe("with volatility", () => {
      const VOLATILITY = "Which of those have rising volatility?";
      const volatile = (now: number | null, before: number | null, recipe = {}) => {
        const base = movement({ recipe });
        return { ...base, card: { ...base.card, table: { columns: [...COLUMNS, "Volatility %", "Prior volatility %"], rows: [[...ROW, now, before]] } } };
      };

      it.each([
        ["both windows are known, even at zero", volatile(0.4, 0), [DOWN, ...MOTION, VOLATILITY, POINTS, PERIOD]],
        ["the earlier window is unknown", volatile(0.4, null), [DOWN, ...MOTION, POINTS, PERIOD]],
        ["it is already a filter", volatile(0.4, 0.2, { filters: ["volatility_up", "day_down"] }), [...MOTION, POINTS, PERIOD]],
      ])("asks only what is still open when %s", async (_, reply, expected) => {
        const { from, send } = await start(() => reply);
        await from("NIFTY");
        await send("which moved");
        expect(offered()).toEqual(expected);
      });

      it("saves a filtered answer with its filters, and offers no save for one it cannot read", async () => {
        const filters = ["volatility_up"];
        const { from, send } = await start(({ text }) => volatile(0.4, 0.2, { filters: text === VOLATILITY ? filters : ["volume_up"] }));
        await from("NIFTY");
        await send("which moved");
        expect(screen.queryByRole("link", { name: "Save to Screeners" })).toBeNull();
        await send(VOLATILITY);
        const link = screen.getByRole("link", { name: "Save to Screeners" }) as HTMLAnchorElement;
        expect(JSON.parse(new URL(link.href).searchParams.get("draft")!)).toMatchObject({ analysis: "movement", windows: [15], filters });
      });
    });

    it("prefills technical questions on the original data, and offers no minutes", async () => {
      const { user, sent, from, send } = await start(() => technical(TECHNICAL, ["ALPHA", 100, 98, 95, 55, 0, "Bullish"]));
      await from("NIFTY");
      await send("technicals");
      expect(explore()!.closest("details")!.open).toBe(false);
      expect(offered()).toEqual([ABOVE, ...ALIGNMENT, ...RSI, POINTS, DRAGS]); // zero points are known points
      expect(screen.getByText(/^Same stocks, same data as of 18 Dec/)).toBeTruthy();
      expect(screen.queryByText(/Fresh calculation/)).toBeNull();

      await user.click(explore()!);
      await user.click(screen.getByRole("button", { name: ABOVE }));
      expect(box().value).toBe(ABOVE);
      expect(sent).toHaveLength(1);
      await user.type(box(), " and why");
      expect(explore()).toBeNull();
      expect(box().value).toBe(`${ABOVE} and why`);
      await user.clear(box());
      await send(DRAGS);
      expect(offered()).toEqual([ABOVE, ...ALIGNMENT, ...RSI, POINTS]);
    });

    it.each([
      ["no stock has a close with every EMA", technical(TECHNICAL, ["ALPHA", null, 98, 95, 55, 1, "Mixed"], ["BRAVO", 50, 49, null, 55, 1, null]), [...ALIGNMENT, ...RSI, POINTS, DRAGS]],
      ["points are unknown", technical(TECHNICAL, ["ALPHA", 100, 98, 95, 55, null, "Mixed"]), [ABOVE, ...ALIGNMENT, ...RSI]],
      ["there is one EMA", technical(["Symbol", "Close", "EMA 20"], ["ALPHA", 100, 98]), [ABOVE]],
      ["alignment is not a column, even with every EMA known", technical(TECHNICAL.slice(0, -1), ["ALPHA", 100, 98, 95, 55, 1]), [ABOVE, ...RSI, POINTS, DRAGS]],
      ["alignment is unknown", technical(TECHNICAL, ["ALPHA", 100, 98, 95, 55, null, null], ["BRAVO", 50, 49, 48, 45, null, "Unknown"]), [ABOVE, ...RSI]],
      ["RSI is zero", technical(["Symbol", "RSI 21"], ["ALPHA", 0]), RSI],
      ["RSI is unknown", technical(["Symbol", "Close", "EMA 9", "RSI 14"], ["ALPHA", 100, 98, null]), [ABOVE]],
    ])("offers only technical questions with data when %s", async (_, reply, expected) => {
      const { from, send } = await start(() => reply);
      await from("NIFTY");
      await send("technicals");
      expect(offered()).toEqual(expected);
    });

    it.each([
      ["no stocks matched", movement({ rows: [] })],
      ["a technical answer has no technical table", movement({ recipe: { analysis: "technicals" } })],
      ["a technical table has only closes", technical(["Symbol", "Close"], ["ALPHA", 100])],
      ["there is no table", { recipe: movement().recipe }],
      ["the server answered about another scope", { ...movement(), scope: "BANKNIFTY" }],
    ])("offers nothing when %s", async (_, reply) => {
      const { from, send } = await start(() => reply);
      await from("NIFTY");
      await send("which fell");
      expect(explore()).toBeNull();
    });

    it("goes away with the scope, the thread, the history view and a later answer", async () => {
      const { user, from, send, option, scopeTo } = await start(({ text }) => (text === "which fell" ? movement() : {}));
      await from("NIFTY");
      await send("which fell");
      await scopeTo("BANKNIFTY");
      expect(explore()).toBeNull();
      await scopeTo("NIFTY");
      expect(explore()).toBeTruthy();

      await option("History");
      expect(explore()).toBeNull();
      await user.click(screen.getByRole("button", { name: "Back to chat" }));
      expect(explore()).toBeTruthy();

      await send("any news");
      expect(explore()).toBeNull();
      await user.click(screen.getByRole("button", { name: "New chat" }));
      expect(explore()).toBeNull();
    });

    it("is not carried into another thread or shown beside a failed question", async () => {
      const { user, from, send } = await start(({ text }) => {
        if (text === "fail") throw new Error("Down");
        return movement();
      });
      await from("NIFTY");
      await send("which fell");
      await user.type(box(), "fail{Enter}");
      expect(await screen.findByRole("button", { name: "Retry" })).toBeTruthy();
      expect(explore()).toBeNull();
      await user.click(screen.getByRole("button", { name: "New chat" }));
      expect(screen.queryByText("Answer to which fell")).toBeNull();
      expect(explore()).toBeNull();
    });
  });

  it("follows an instrument named in the question, but does not carry it into a new chat", async () => {
    const { user, sent, from, send } = await start(({ text }) => (text === "and TCS?" ? { scope: "TCS" } : {}));
    await from("INFY");
    await send("and TCS?");
    await screen.findByRole("button", { name: "About TCS, remove" });
    await send("why?");
    expect(sent[1]).toMatchObject({ scope: "TCS", thread_id: sent[0].thread_id });
    await user.click(screen.getByRole("button", { name: "New chat" }));
    expect(screen.getByRole("button", { name: "About INFY, remove" })).toBeTruthy();
  });

  it("clearing history also drops the instrument", async () => {
    const { user, from, send, option } = await start();
    await from("INFY");
    await send("first");
    await option("Clear history");
    await user.click(screen.getByRole("button", { name: "Confirm: delete all history" }));
    await waitFor(() => expect(screen.queryByText("Answer to first")).toBeNull());
    expect(screen.queryByRole("button", { name: /^About INFY/ })).toBeNull();
  });

  it("lets the user drop the instrument and just talk", async () => {
    const { user, sent, from, send } = await start();
    await from("INFY");
    await user.click(screen.getByRole("button", { name: "About INFY, remove" }));
    expect(screen.queryByRole("button", { name: /, remove$/ })).toBeNull();
    await send("hello");
    expect(sent[0].scope).toBe("NIFTY");
  });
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
    expect(screen.getByText(/AI model may see what you type.*Leave out account details/)).toBeTruthy();
    await openOptions(user);
    expect(screen.getByText(/AI model may receive.*public market figures.*public headlines go to Jev/)).toBeTruthy();
    await user.type(screen.getByRole("textbox", { name: "Message" }), "Is it broad?{Enter}");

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
    await user.type(screen.getByRole("textbox", { name: "Message" }), "draft");
    drawer.active = true;
    view.rerender(app());
    expect(screen.queryByRole("complementary", { name: "Assistant" })).toBeNull();
    drawer.active = false;
    view.rerender(app());
    expect((screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement).value).toBe("draft");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("textbox", { name: "Message" })).toBeNull();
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
    await user.click(await screen.findByText("Reports, rules and follows"));
    await user.click(await screen.findByRole("button", { name: "Pause" }));
    const [url, init] = find(fetchMock, "/watches/w1", "PATCH")!;
    expect(url).toContain("/api/assistant/watches/w1");
    expect(JSON.parse(init!.body as string)).toEqual({ paused: true });
  });

  it("refreshes follows periodically while enabled", async () => {
    const timers = vi.spyOn(globalThis, "setInterval");
    const fetchMock = mockApi(ON);
    render(app());
    await screen.findByText("Reports, rules and follows");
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

    await openOptions(user);
    await user.click(screen.getByRole("button", { name: "History" }));
    const forget = screen.getAllByRole("button", { name: "Forget preference for INFY" });
    expect(forget).toHaveLength(2); // on the answer and in the saved list
    await user.click(forget[1]);
    expect(find(fetchMock, "/preferences/INFY", "DELETE")).toBeTruthy();
    await waitFor(() => expect(screen.queryAllByRole("button", { name: "Forget preference for INFY" })).toHaveLength(0));
  });
});

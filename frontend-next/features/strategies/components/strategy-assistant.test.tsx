import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { StrategyAssistant } from "./strategy-assistant";

const assistant = vi.hoisted(() => ({ value: null as null | { status: object | null } }));
vi.mock("@/features/assistant/components/assistant-provider", () => ({ useAssistant: () => assistant.value }));

// Stands in for the public companion. Its open state shows whether a new selection starts it afresh.
vi.mock("@/features/assistant/components/market-context", async () => {
  const { useState } = await import("react");
  return {
    MarketContext: ({ symbols }: { symbols: string[] }) => {
      const [open, setOpen] = useState(false);
      return (
        <button type="button" data-testid="market-context" aria-expanded={open} onClick={() => setOpen(true)}>
          {JSON.stringify(symbols)}
        </button>
      );
    },
  };
});

const NOW = "2026-12-21T04:42:00Z";
const reply = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status }));

const decision = (id: string, explanation: string) => ({
  evaluation_id: id, trigger_key: "t-1", outcome: "hold", explanation, reason_code: null, target_kind: null,
  decided_at: NOW, plan_id: null, request: null,
});

function context(explanation: string, extra: Record<string, unknown> = {}) {
  return {
    as_of: NOW,
    scope: { strategy_id: "s-1", strategy_name: "Trend", mode: "paper", job_id: "j-1", version_number: 2, day: "2026-12-21" },
    job: { id: "j-1", status: "running", attempt: 3, created_at: NOW },
    decision: decision("e-2", explanation),
    decisions: [decision("e-2", explanation), { ...decision("e-1", "Older"), decided_at: "2026-12-21T04:00:00Z" }],
    notes: [],
    execution: { status: "not_applicable", message: "No orders were needed.", steps: [], truncated: false },
    missing: [{ code: "no_reason", message: "The strategy recorded no reason." }],
    daily: { day: "2026-12-21", status: "not_recorded", message: "Nothing shows a run was due.", exceptions: [] },
    since_entry: null,
    duties: { available: true, version_id: "v-2", selected: [] as string[], saved_for_other_version: false, updated_at: null },
    ...extra,
  };
}

const CARD = {
  title: "Since entry", summary: "Holding the legs. Quotes are not fills or P&L.", as_of: NOW, source: "Trade ledger",
  warnings: [], rows: [],
};

type Route = (url: string, init: RequestInit) => Promise<Response> | undefined;
/** Returns the record requests only. Chat requests go to `chat` and are counted there. */
function mockApi(route: Route = () => undefined, chat: Route = () => undefined) {
  const fetchMock = vi.fn((url: string, init: RequestInit = {}) => route(url, init) ?? reply(context("Held the position.")));
  vi.stubGlobal("fetch", (url: string, init: RequestInit = {}) =>
    /\/chat(\?|\/|$)/.test(url) ? (chat(url, init) ?? reply({ turns: [], monitor: null })) : fetchMock(url, init));
  return fetchMock;
}

function view(mode: "paper" | "live" = "paper") {
  const client = new QueryClient();
  const ui = (book: "paper" | "live") => (
    <QueryClientProvider client={client}>
      <StrategyAssistant strategyId="s-1" mode={book} jobs={[]} />
    </QueryClientProvider>
  );
  const rendered = render(ui(mode));
  return { switchTo: (book: "paper" | "live") => rendered.rerender(ui(book)), ...rendered };
}

async function open() {
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Ask about this strategy" }));
  await user.click(screen.getByText("Change mode, run or decision"));
  await user.click(screen.getByText("Records and settings"));
  return user;
}

beforeEach(() => {
  assistant.value = { status: { enabled: true } };
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("StrategyAssistant", () => {
  it("is absent with the assistant off", () => {
    const f = mockApi();
    assistant.value = { status: null };
    const { container } = view();
    expect(container).toBeEmptyDOMElement();
    expect(f).not.toHaveBeenCalled();
  });

  it("reads only when opened, names the scope, and shows recorded answers without comparing", async () => {
    const f = mockApi();
    view();
    expect(f).not.toHaveBeenCalled();
    await open();
    expect(await screen.findByText("Held the position.")).toBeVisible();
    expect(f.mock.calls.map(([url]) => url)).toEqual(["/api/assistant/strategies/s-1/context?mode=paper"]);
    expect(screen.getByTestId("assistant-scope")).toHaveTextContent(/Practice · Trend · Run #3.*Version 2 · as of/);
    expect(screen.getByTestId("assistant-scope")).not.toHaveTextContent("2026-12-21");
    expect(screen.getByText("Nothing recorded")).toBeInTheDocument();
    expect(screen.getByText("The strategy recorded no reason.")).toBeInTheDocument();
    expect(screen.getByText(/They happen at different times/)).toBeInTheDocument();
  });

  it("reads Since entry only when asked, for the shown run, and keeps it across decision and day changes", async () => {
    const f = mockApi((url) => {
      if (url.includes("include_entry")) return reply(context("Held the position.", { since_entry: CARD }));
      // Even when it is the first, open question, nothing is read for it.
      return reply(context("Held the position.", {
        duties: { available: true, version_id: "v-2", selected: ["since_entry"], saved_for_other_version: false, updated_at: null },
      }));
    });
    const reads = () => f.mock.calls.map(([url]) => url).filter((url) => url.includes("include_entry"));
    view();
    const user = await open();
    const button = await screen.findByRole("button", { name: "Show changes since entry" });
    expect(reads()).toEqual([]);

    await user.click(button);
    expect(await screen.findByText(CARD.summary)).toBeInTheDocument();
    expect(reads()).toEqual(["/api/assistant/strategies/s-1/context?mode=paper&job_id=j-1&include_entry=true"]);

    await user.selectOptions(screen.getByRole("combobox", { name: "Decision" }), "e-1");
    expect(await screen.findByText(CARD.summary)).toBeInTheDocument();
    const day = screen.getByLabelText("Day for exceptions (IST)");
    fireEvent.change(day, { target: { value: "2026-12-18" } });
    await waitFor(() =>
      expect(f.mock.calls.at(-1)![0]).toBe(
        "/api/assistant/strategies/s-1/context?mode=paper&job_id=j-1&evaluation_id=e-1&date=2026-12-18",
      ),
    );
    expect(await screen.findByText(CARD.summary)).toBeInTheDocument();
    expect(reads()).toHaveLength(1);
  });

  it("does not call an unreadable Since entry view unrecorded", async () => {
    mockApi((url) =>
      url.includes("include_entry")
        ? reply(context("Held.", { missing: [{ code: "since_entry_unavailable", message: "Unread." }] }))
        : undefined,
    );
    view();
    const user = await open();
    await user.click(await screen.findByText("What changed since entry?"));
    await user.click(screen.getByRole("button", { name: "Show changes since entry" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be read");
    expect(screen.queryByText("Changes since entry are not recorded.")).not.toBeInTheDocument();
  });

  it("keeps strategy notes without a decision and says when exceptions are cut off", async () => {
    mockApi(() =>
      reply(context("", {
        decision: null,
        decisions: [],
        notes: [{ at: NOW, kind: "note", text: "Waiting for the signal.", linked: false }],
        daily: { day: "2026-12-21", status: "missing", message: "No decision is recorded.", exceptions: [], truncated: true },
      })),
    );
    view();
    await open();
    expect(await screen.findByText("Waiting for the signal.")).toBeInTheDocument();
    expect(screen.getByText("No decision is recorded for this run.")).toBeInTheDocument();
    expect(screen.getByText(/There may be more exceptions/)).toBeInTheDocument();
  });

  it("pins the run and day when an older decision is chosen", async () => {
    const f = mockApi();
    view();
    const user = await open();
    await screen.findByText("Held the position.");
    await user.selectOptions(screen.getByRole("combobox", { name: "Decision" }), "e-1");
    await waitFor(() =>
      expect(f.mock.calls.at(-1)![0]).toBe(
        "/api/assistant/strategies/s-1/context?mode=paper&job_id=j-1&evaluation_id=e-1&date=2026-12-21",
      ),
    );
  });

  describe("what didn’t trade", () => {
    const at = (minute: number) => `2026-12-21T04:${minute}:00Z`;
    const request = (status: string, refusal_code: string | null = null) => ({ status, refusal_code, decided_at: NOW });
    const made = (id: string, minute: number, extra: object) => ({ ...decision(id, `About ${id}`), decided_at: at(minute), ...extra });
    const step = (symbol: string, status: string, requested: number | null, filled: number | null, pending: number | null) => ({
      symbol, side: "BUY", requested_quantity: requested, filled_quantity: filled, pending_quantity: pending, status,
    });
    const section = () => screen.getByTestId("question-not_traded");
    const groups = () => [...section().querySelectorAll("li > details > summary")].map((item) => item.textContent);
    const decisions = [
      made("p-1", 40, { outcome: "proposed", request: request("awaiting_approval") }),
      made("r-1", 35, { outcome: "refused", request: request("refused", "margin_short") }),
      made("r-2", 30, { outcome: "proposed", request: request("refused", "margin_short") }),
      made("r-3", 25, { outcome: "refused", reason_code: "max_positions" }),
      made("u-1", 20, { outcome: "undecided" }),
      made("h-1", 15, { reason_code: "no_signal" }),
      made("h-2", 10, {}),
    ];

    it("keeps refusals, unfinished decisions, proposals and holds apart, with the sample they come from", async () => {
      const f = mockApi(() => reply(context("", { decision: decisions[0], decisions })));
      view();
      await open();
      await screen.findByTestId("question-not_traded");
      expect(groups()).toEqual([
        "Refused · Margin short (2)", "Refused · Max positions (1)", "Not finished · No reason code recorded (1)",
        "Trade proposed · Request awaiting approval (1)", "Chose not to trade · No signal (1)", "Chose not to trade · No reason code recorded (1)",
      ]);
      expect(section()).toHaveTextContent("Most common blocker: Margin short (2 of 7 listed).");
      expect(section()).toHaveTextContent(/7 decisions listed for this run, .* to .*\. Others may not be listed\./);
      expect(section()).toHaveTextContent("It does not show a missed profit.");
      expect(section()).toHaveTextContent("This list does not show fills.");
      expect(f).toHaveBeenCalledTimes(1); // nothing extra is read
    });

    it("describes each order from its own quantities, never from the request", async () => {
      const execution = {
        status: "partial", message: "Some orders filled.", truncated: true,
        steps: [step("INFY", "filled", 5, 5, 0), step("TCS", "partial", 10, 4, 6), step("SBIN", "pending", 3, 0, 3), step("ITC", "failed", 2, 0, 0), step("LT", "unknown", 1, null, null)],
      };
      mockApi(() => reply(context("", { decision: decisions[0], decisions: [decisions[0]], execution })));
      view();
      await open();
      const orders = within(await screen.findByTestId("question-not_traded")).getByLabelText("Orders of the decision shown");
      expect([...orders.querySelectorAll("li")].map((item) => item.textContent)).toEqual([
        "BUY TCS · Partial · 4 of 10 filled, 6 still pending", "BUY SBIN · Pending · 0 of 3 filled, 3 still pending",
        "BUY ITC · Failed · 0 of 2 filled, none pending", "BUY LT · Unknown · fill not confirmed",
      ]);
      expect(orders).toHaveTextContent("Only some orders are listed.");
    });

    it("leaves out a proposal whose orders all filled", async () => {
      const execution = { status: "filled", message: "Filled.", truncated: false, steps: [step("INFY", "filled", 5, 5, 0)] };
      mockApi(() => reply(context("", { decision: decisions[0], decisions: decisions.slice(0, 2), execution })));
      view();
      await open();
      await screen.findByTestId("question-not_traded");
      expect(groups()).toEqual(["Refused · Margin short (1)"]);
      expect(section()).toHaveTextContent("The listed orders filled in full.");
    });

    it("lists run records for the day once, without those tied to a listed decision", async () => {
      const exception = (message: string, extra: object) => ({ code: "x", message, at: NOW, job_id: null, evaluation_id: null, ...extra });
      mockApi(() => reply(context("", {
        decision: null, decisions: [decisions[1]],
        daily: {
          day: "2026-12-21", status: "missing", message: "One run was due and none is recorded.", truncated: true,
          exceptions: [exception("The 09:30 run did not start.", {}), exception("Run stopped early.", { job_id: "j-9" }), exception("Refused.", { evaluation_id: "r-1" })],
        },
      })));
      view();
      await open();
      const runs = within(within(await screen.findByTestId("question-not_traded")).getByLabelText("Missed or unusual runs"));
      expect(runs.getByText(/2026-12-21 \(IST\): One run was due/)).toBeInTheDocument();
      expect(runs.getAllByRole("listitem", { hidden: true })).toHaveLength(2);
      expect(runs.getByText("Open run")).toHaveAttribute("href", "/strategies/s-1/jobs/j-9");
      expect(runs.getByText("This day’s list is incomplete.")).toBeInTheDocument();
    });

    it("opens a listed decision in the same mode and run, with its explanation open and focused", async () => {
      const duties = { available: true, version_id: "v-2", selected: ["daily_exceptions"], saved_for_other_version: false, updated_at: null };
      const f = mockApi((url) => reply(context("", { decision: url.includes("evaluation_id=r-1") ? decisions[1] : decisions[0], decisions, duties })));
      view();
      const user = await open();
      await user.click(await screen.findByText("What didn’t trade, and why?"));
      await user.click(within(section()).getByText(/Margin short \(2\)/));
      await user.click(within(section()).getAllByRole("button", { name: /^Open decision, / })[0]);
      expect(await screen.findByText("About r-1")).toBeVisible();
      expect(f.mock.calls.at(-1)![0]).toBe("/api/assistant/strategies/s-1/context?mode=paper&job_id=j-1&evaluation_id=r-1&date=2026-12-21");
      expect(screen.getByText("Why did it decide this?")).toHaveFocus();
      expect(within(section()).getByText(/· Shown now$/)).toBeInTheDocument();
    });
  });

  describe("NIFTY 50 after a decision", () => {
    const point = (minutes: number, status: string, level: number | null, change_pct: number | null) => ({ minutes, status, at: NOW, level, change_pct });
    const move = (...points: object[]) => ({ benchmark: "NIFTY 50", message: null, start: { at: NOW, level: 25000 }, points });
    const section = () => screen.getByTestId("question-nifty_after");
    const cells = () => [...section().querySelectorAll("tbody tr")].map((row) => [...row.querySelectorAll("td")].map((cell) => cell.textContent));

    it("is read only when asked, for the shown decision, and then opens with focus", async () => {
      const nifty_after = move(point(15, "ready", 25030.5, 0.12), point(60, "ready", 24900, -0.4));
      const f = mockApi((url) => reply(context("Held.", { nifty_after: url.includes("evaluation_id") ? nifty_after : null })));
      view();
      const user = await open();
      await user.click(await screen.findByText("What did NIFTY 50 do next?"));
      expect(f).toHaveBeenCalledTimes(1);
      await user.click(screen.getByRole("button", { name: "Show NIFTY 50 after this decision" }));
      expect(await screen.findByRole("table", { name: "NIFTY 50 after this decision" })).toBeVisible();
      expect(f.mock.calls.at(-1)![0]).toBe("/api/assistant/strategies/s-1/context?mode=paper&job_id=j-1&evaluation_id=e-2&date=2026-12-21");
      expect(f).toHaveBeenCalledTimes(2);
      expect(screen.getByText("What did NIFTY 50 do next?")).toHaveFocus();
      expect(cells()).toEqual([["25,000.00", ""], ["25,030.50", "+0.12%"], ["24,900.00", "-0.40%"]]);
      expect(section()).toHaveTextContent("This is not what a stock or this strategy would have made.");
    });

    it("keeps no change apart from a price that is not there, and says why", async () => {
      const answers = [
        move(point(15, "ready", 25000, 0), point(60, "pending", null, null)),
        move(point(15, "missing", null, null), point(60, "after_close", null, null)),
      ];
      for (const [i, expected] of [[["25,000.00", "0.00%"], ["Not reached yet"]], [["Price not recorded"], ["After market close"]]].entries()) {
        mockApi(() => reply(context("Held.", { nifty_after: answers[i] })));
        view();
        await open();
        await screen.findByTestId("question-nifty_after");
        expect(cells().slice(1)).toEqual(expected);
        cleanup();
      }
    });

    it("shows the backend’s reason when nothing can be measured, and is absent for a proposal", async () => {
      const message = "The decision was made outside NSE market hours.";
      mockApi(() => reply(context("Held.", { nifty_after: { benchmark: "NIFTY 50", message, start: null, points: [] } })));
      view();
      await open();
      expect(await screen.findByTestId("question-nifty_after")).toHaveTextContent(message);
      expect(section().querySelector("table")).toBeNull();
      cleanup();

      mockApi(() => reply(context("", { decision: { ...decision("e-2", "Proposed."), outcome: "proposed" } })));
      view();
      await open();
      await screen.findByText("Proposed.");
      expect(screen.queryByTestId("question-nifty_after")).not.toBeInTheDocument();
    });
  });

  describe("market context", () => {
    const execution = (...symbols: (string | null)[]) => ({
      status: "filled", message: "Orders were sent.", truncated: false,
      steps: symbols.map((symbol) => ({
        symbol, side: "BUY", requested_quantity: 1, filled_quantity: 1, pending_quantity: 0, status: "filled",
      })),
    });
    const companion = () => screen.getByTestId("market-context");

    it("gets each order symbol of the shown decision once, and sits outside the answers", async () => {
      const f = mockApi(() => reply(context("Bought two.", { execution: execution("INFY", null, "", " ", "TCS", "INFY") })));
      view();
      await open();
      const explanation = await screen.findByText("Bought two.");
      expect(companion()).toHaveTextContent('["INFY","TCS"]');
      expect(explanation.compareDocumentPosition(companion()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(companion().closest("details")).toBe(screen.getByTestId("strategy-records"));
      expect(f).toHaveBeenCalledTimes(1);
    });

    it("drops the old symbols and starts afresh when another decision is chosen", async () => {
      let answer!: (response: Response) => void;
      mockApi((url) =>
        url.includes("evaluation_id=e-1")
          ? new Promise<Response>((resolve) => { answer = resolve; })
          : reply(context("Bought.", { execution: execution("INFY") })),
      );
      view();
      const user = await open();
      await user.click(await screen.findByTestId("market-context"));
      expect(companion()).toHaveAttribute("aria-expanded", "true");

      await user.selectOptions(screen.getByRole("combobox", { name: "Decision" }), "e-1");
      await waitFor(() => expect(screen.queryByTestId("market-context")).not.toBeInTheDocument());
      await act(async () =>
        answer(new Response(JSON.stringify(context("Older", { decision: decision("e-1", "Older"), execution: execution("SBIN") })))),
      );
      expect(await screen.findByTestId("market-context")).toHaveTextContent('["SBIN"]');
      expect(companion()).toHaveAttribute("aria-expanded", "false");
    });

    it("starts afresh when Refresh moves to a newer decision", async () => {
      let latest = context("Bought.", { execution: execution("INFY") });
      mockApi(() => reply(latest));
      view();
      const user = await open();
      await user.click(await screen.findByTestId("market-context"));
      latest = context("Newer.", { decision: decision("e-3", "Newer."), execution: execution("TCS") });
      await user.click(screen.getByRole("button", { name: "Refresh" }));
      await waitFor(() => expect(companion()).toHaveTextContent('["TCS"]'));
      expect(companion()).toHaveAttribute("aria-expanded", "false");
    });

    it("never carries Practice symbols into real money, and has none without a decision", async () => {
      mockApi((url) =>
        url.includes("mode=paper")
          ? reply(context("Bought.", { execution: execution("INFY") }))
          : reply(context("", { decision: null, decisions: [], execution: execution("TCS") })),
      );
      const page = view();
      await open();
      expect(await screen.findByTestId("market-context")).toHaveTextContent('["INFY"]');
      page.switchTo("live");
      expect(await screen.findByText("No decision is recorded for this run.")).toBeInTheDocument();
      expect(companion().textContent).toBe("[]");
    });
  });

  it("never shows a late answer from the book left behind", async () => {
    let late!: (response: Response) => void;
    mockApi((url) =>
      url.includes("mode=paper")
        ? new Promise<Response>((resolve) => { late = resolve; })
        : reply(context("Real money answer.")),
    );
    const page = view();
    await open();
    page.switchTo("live");
    expect(await screen.findByText("Real money answer.")).toBeInTheDocument();
    await act(async () => late(new Response(JSON.stringify(context("Old practice answer.")))));
    expect(screen.queryByText("Old practice answer.")).not.toBeInTheDocument();
  });

  it("puts the chat first, with records and settings folded away", async () => {
    mockApi();
    view();
    await userEvent.setup().click(screen.getByRole("button", { name: "Ask about this strategy" }));
    const chat = screen.getByRole("region", { name: "Strategy chat" });
    const records = screen.getByTestId("strategy-records");
    expect(records).not.toHaveAttribute("open");
    expect(chat.compareDocumentPosition(records) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(await screen.findByTestId("assistant-scope")).toHaveTextContent("Practice");
  });

  it("asks in the resolved scope, and starts an empty chat when the mode changes", async () => {
    let late!: (response: Response) => void;
    const chat = vi.fn((_url: string, init: RequestInit) =>
      init.method === "POST" ? new Promise<Response>((resolve) => { late = resolve; }) : undefined);
    mockApi((url) => {
      const live = url.includes("mode=live");
      return reply(context("Held.", {
        scope: {
          strategy_name: "Trend", mode: live ? "live" : "paper", job_id: live ? null : "j-1", version_id: live ? null : "v-2",
          version_number: live ? null : 2, evaluation_id: live ? null : "e-2", day: "2026-12-21",
        },
      }));
    }, chat);
    view();
    const user = await open();
    await waitFor(() => expect(chat.mock.calls[0]?.[0]).toBe(
      "/api/assistant/strategies/s-1/chat?mode=paper&version_id=v-2&job_id=j-1&evaluation_id=e-2&date=2026-12-21",
    ));
    const box = () => screen.getByRole("textbox", { name: /Ask about this strategy/ });
    await user.type(box(), "Practice question{Enter}");
    await user.type(box(), "Unsent words");

    await user.selectOptions(screen.getByRole("combobox", { name: "Mode" }), "live");
    // Without a run, the unknown ids are left out.
    await waitFor(() => expect(chat.mock.calls.at(-1)![0]).toBe("/api/assistant/strategies/s-1/chat?mode=live&date=2026-12-21"));
    expect(box()).toHaveValue("");
    await act(async () => late(new Response(JSON.stringify({
      id: "t-1", question: "Practice question", answer: "Practice answer", as_of: NOW, sources: [], engine: "local",
    }))));
    expect(screen.queryByText(/^Practice (question|answer)$/)).not.toBeInTheDocument();
  });

  it("compares only when asked, with setup differences above the paired decisions", async () => {
    const side = {
      strategy_name: "Trend", version_number: 2, first_decision_at: null, last_decision_at: null,
      sample: { decisions: 1, hold: 1, proposed: 0, refused: 0, undecided: 0 },
    };
    const f = mockApi((url) =>
      url.endsWith("/compare")
        ? reply({
            as_of: NOW, comparable: false, message: "These are not alike.",
            mismatches: [{ kind: "settings", field: "params.lookback", paper: 20, live: null, message: "Lookback differs." }],
            mismatches_truncated: false, paper: side, live: null,
            pairs: [{ trigger_key: "t-1", same_outcome: false, paper: decision("a", "Held."), live: decision("b", "Refused.") }],
          })
        : undefined,
    );
    view();
    const user = await open();
    await screen.findByText("Held the position.");
    await user.click(screen.getByRole("button", { name: "Compare Practice and real money" }));
    const differences = await screen.findByRole("list", { name: "Differences in setup" });
    expect(differences).toHaveTextContent("Practice 20 · Real money Not recorded");
    const pairs = screen.getByRole("list", { name: "Same triggers" });
    expect(differences.compareDocumentPosition(pairs) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const [url, init] = f.mock.calls.at(-1)!;
    expect(url).toBe("/api/assistant/strategies/s-1/compare");
    expect(init).toMatchObject({ method: "POST", body: "{}", headers: { "X-Kite-Assistant": "1" } });
  });

  it("saves duties only after preview and confirm, then orders the questions", async () => {
    let selected: string[] = [];
    const f = mockApi((url, init) => {
      if (url.endsWith("/duties/preview")) {
        return reply({ preview_id: "p-1", expires_at: NOW, current: [], duties: JSON.parse(init.body as string).duties, message: "Review this order." });
      }
      if (url.endsWith("/duties/confirm")) {
        selected = ["since_entry"];
        return reply({ available: true, version_id: "v-2", selected, saved_for_other_version: false, updated_at: NOW });
      }
      return reply(context("Held the position.", {
        duties: { available: true, version_id: "v-2", selected, saved_for_other_version: false, updated_at: null },
      }));
    });
    view();
    const user = await open();
    await user.click(await screen.findByText("What should come first?"));
    await user.click(screen.getByRole("checkbox", { name: "Since entry" }));
    await user.click(screen.getByRole("button", { name: "Preview change" }));
    const confirm = await screen.findByRole("group", { name: "Confirm order" });
    expect(JSON.parse(f.mock.calls.at(-1)![1]!.body as string)).toEqual({ mode: "paper", version_id: "v-2", duties: ["since_entry"] });
    expect(f.mock.calls.some(([url]) => url.endsWith("/duties/confirm"))).toBe(false);

    await user.click(within(confirm).getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(screen.getAllByTestId(/^question-/)[0]).toHaveAttribute("data-testid", "question-since_entry");
    const sent = f.mock.calls.find(([url]) => url.endsWith("/duties/confirm"))!;
    expect(JSON.parse(sent[1]!.body as string)).toEqual({ preview_id: "p-1" });
  });

  it("drops a stale preview when confirm is refused", async () => {
    mockApi((url) => {
      if (url.endsWith("/duties/preview")) {
        return reply({ preview_id: "p-1", expires_at: NOW, current: [], duties: ["since_entry"], message: "Review this order." });
      }
      if (url.endsWith("/duties/confirm")) return reply({ detail: "Preview again." }, 409);
      return undefined;
    });
    view();
    const user = await open();
    await user.click(await screen.findByText("What should come first?"));
    await user.click(screen.getByRole("checkbox", { name: "Since entry" }));
    await user.click(screen.getByRole("button", { name: "Preview change" }));
    await user.click(await screen.findByRole("button", { name: "Confirm" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Preview again.");
    expect(screen.queryByRole("group", { name: "Confirm order" })).not.toBeInTheDocument();
  });
});

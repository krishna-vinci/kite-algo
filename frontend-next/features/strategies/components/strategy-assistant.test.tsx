import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { StrategyAssistant } from "./strategy-assistant";

const assistant = vi.hoisted(() => ({ value: null as null | { status: object | null } }));
vi.mock("@/features/assistant/components/assistant-provider", () => ({ useAssistant: () => assistant.value }));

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
function mockApi(route: Route = () => undefined) {
  const fetchMock = vi.fn((url: string, init: RequestInit = {}) => route(url, init) ?? reply(context("Held the position.")));
  vi.stubGlobal("fetch", fetchMock);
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

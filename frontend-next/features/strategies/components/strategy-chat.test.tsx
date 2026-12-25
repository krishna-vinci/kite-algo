import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { StrategyChat, type ChatScope } from "./strategy-chat";

const selection = vi.hoisted(() => ({ model: "" }));
vi.mock("@/features/assistant/components/assistant-provider", () => ({ useAssistant: () => selection }));

const NOW = "2026-12-21T04:42:00Z";
const PAPER: ChatScope = { mode: "paper", version_id: "v-2", job_id: "j-1", date: "2026-12-21" };
const LIVE: ChatScope = { ...PAPER, mode: "live", job_id: "j-2" };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const turn = (id: string, extra: object = {}) => ({
  id, question: `Question ${id}`, answer: `Answer ${id}`, as_of: NOW, sources: ["Decision log"], engine: "local", ...extra,
});
const PREVIEW = { kind: "monitor", label: "Notify when a run fails", action: "monitor" };

type Handler = (body: Record<string, string>, path: string) => Response | Promise<Response>;
function mockChat({ load = () => json({ turns: [], monitor: null }), post = () => json(turn("new")) }: { load?: (url: string) => Response | Promise<Response>; post?: Handler } = {}) {
  const posts: { path: string; body: Record<string, string> }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
    if (init.method !== "POST") return load(url);
    const sent = { path: url.split("/s-1/")[1], body: JSON.parse(init.body as string) };
    posts.push(sent);
    return post(sent.body, sent.path);
  }));
  return posts;
}

function view(scope: ChatScope | null = PAPER) {
  const client = new QueryClient();
  const ui = (value: ChatScope | null) => (
    <QueryClientProvider client={client}><StrategyChat strategyId="s-1" scope={value} /></QueryClientProvider>
  );
  const rendered = render(ui(scope));
  return { user: userEvent.setup(), to: (value: ChatScope | null) => rendered.rerender(ui(value)) };
}
const box = () => screen.getByRole("textbox");

afterEach(() => {
  selection.model = "";
  cleanup();
  vi.unstubAllGlobals();
});

it("sends once on Enter, keeps Shift+Enter as a new line, and shows the evidence and follow-ups", async () => {
  let answer!: (response: Response) => void;
  const posts = mockChat({ post: () => new Promise((resolve) => { answer = resolve; }) });
  const { user } = view();
  await user.type(box(), "Why{Shift>}{Enter}{/Shift}now?");
  fireEvent.keyDown(box(), { key: "Enter" });
  fireEvent.keyDown(box(), { key: "Enter" });
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]).toEqual({ path: "chat", body: { ...PAPER, message_id: expect.stringMatching(/^[0-9a-f-]{36}$/), question: "Why\nnow?" } });

  // The box stays usable while waiting, but a second question is not sent.
  await user.type(box(), "Next{Enter}");
  expect(box()).toHaveValue("Next");
  expect(posts).toHaveLength(1);

  await act(async () => answer(json(turn("a", { engine: "ai", suggestions: ["And the fills?"] }))));
  expect(screen.getByText("Answer a")).toBeInTheDocument();
  expect(screen.getByText(/AI read the question/).parentElement).toHaveTextContent("Evidence: Decision log");
  await user.click(screen.getByRole("button", { name: "And the fills?" }));
  expect(posts[1].body.question).toBe("And the fills?");
  expect(box()).toHaveValue("Next");
});

it("keeps a failed question and retries it with the same id", async () => {
  let fail = true;
  const posts = mockChat({ post: () => (fail ? json({ detail: "Try again shortly." }, 503) : json(turn("a"))) });
  const { user } = view();
  await user.type(box(), "Why?{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again shortly.");
  expect(screen.getByText("Why?")).toBeInTheDocument();
  fail = false;
  await user.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("Answer a")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(posts[1].body).toEqual(posts[0].body);
});

it("allows typing before the scope is known and sends only after", async () => {
  const posts = mockChat();
  const { user, to } = view(null);
  await user.type(box(), "Early{Enter}");
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  to(PAPER);
  expect(box()).toHaveValue("Early");
  await user.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(posts[0]?.body.question).toBe("Early"));
});

it("merges history that loads after a reply, without repeating it", async () => {
  let load!: (response: Response) => void;
  mockChat({ load: () => new Promise((resolve) => { load = resolve; }) });
  const { user } = view();
  expect(await screen.findByText("Loading earlier messages…")).toBeInTheDocument();
  await user.type(box(), "Why?{Enter}");
  await screen.findByText("Answer new");
  await act(async () => load(json({ turns: [turn("old"), turn("new")], monitor: null })));
  expect(await screen.findByText("Answer old")).toBeInTheDocument();
  expect(screen.getAllByText("Answer new")).toHaveLength(1);
});

it("still answers when history fails, and can load it again", async () => {
  let fail = true;
  mockChat({ load: () => (fail ? json({}, 500) : json({ turns: [turn("old")], monitor: null })) });
  const { user } = view();
  expect(await screen.findByText("Earlier messages could not be loaded.")).toBeInTheDocument();
  // The monitor is unknown, so turning it on or off is not offered.
  expect(screen.queryByRole("button", { name: /Notify me|Stop monitoring/ })).not.toBeInTheDocument();
  await user.type(box(), "Why?{Enter}");
  expect(await screen.findByText("Answer new")).toBeInTheDocument();
  fail = false;
  await user.click(screen.getByRole("button", { name: "Load again" }));
  expect(await screen.findByText("Answer old")).toBeInTheDocument();
});

it("never shows a late reply or a busy state in another scope", async () => {
  let answer!: (response: Response) => void;
  mockChat({
    load: (url) => json({ turns: [turn(url.includes("mode=live") ? "live" : "paper")], monitor: null }),
    post: () => new Promise((resolve) => { answer = resolve; }),
  });
  const { user, to } = view();
  await screen.findByText("Answer paper");
  await user.type(box(), "Practice only{Enter}");
  to(LIVE);
  expect(await screen.findByText("Answer live")).toBeInTheDocument();
  await act(async () => answer(json(turn("late"))));
  expect(screen.queryByText(/Answer (paper|late)|Practice only/)).not.toBeInTheDocument();
  await user.type(box(), "Real money");
  expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
});

it("confirms only the newest offer, and only when pressed", async () => {
  let fail = true;
  const posts = mockChat({
    load: () => json({ turns: [turn("one", { preview: { ...PREVIEW, label: "Old offer" } }), turn("two", { preview: PREVIEW })], monitor: null }),
    post: () => (fail ? json({ detail: "Ask again." }, 409) : json({ message: "Monitoring is on.", monitor: "Failed runs" })),
  });
  const { user } = view();
  const confirm = await screen.findByRole("button", { name: "Confirm: Notify when a run fails" });
  expect(screen.queryByText("Old offer")).not.toBeInTheDocument();
  expect(posts).toEqual([]);

  await user.click(confirm);
  expect(await screen.findByRole("alert")).toHaveTextContent("Ask again.");
  expect(screen.queryByText("Monitoring:")).not.toBeInTheDocument();
  fail = false;
  await user.click(screen.getByRole("button", { name: /^Confirm: / }));
  expect(await screen.findByText("Monitoring is on.")).toBeInTheDocument();
  expect(posts.at(-1)).toEqual({ path: "chat/confirm", body: { ...PAPER, message_id: "two" } });
  expect(screen.getByText("Monitoring:").parentElement).toHaveTextContent("Failed runs");
  expect(screen.queryByRole("button", { name: /^Confirm: / })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Stop monitoring" })).toBeInTheDocument();
});

it("shows prose first and folds quoted code lines away", async () => {
  const answer = "What the saved code checks:\n• Returns early if target equals held (line 4).\n- Line 4: if target == held then return\n- Line 6: if not ready then return\nThis is what the code says.";
  mockChat({ load: () => json({ turns: [turn("rules", { answer })], monitor: null }) });
  const { user } = view();
  expect(await screen.findByText(/Returns early if target equals held/)).toBeVisible();
  const code = screen.getByText(/Line 4: if target == held then return/);
  expect(code).not.toBeVisible();
  await user.click(screen.getByText("Code lines (2)"));
  expect(code).toBeVisible();
});

it("starts a memory in the box without sending it", async () => {
  const posts = mockChat();
  const { user } = view();
  await user.click(screen.getByRole("button", { name: "Remember …" }));
  expect(box()).toHaveValue("Remember ");
  expect(box()).toHaveFocus();
  expect(posts).toEqual([]);
});


it("passes the assistant model when interpreting a setup question", async () => {
  selection.model = "kimi-k3";
  const posts = mockChat({});
  const { user } = view();
  await user.type(box(), "Why did it skip?{Enter}");
  await waitFor(() => expect(posts[0]?.body.model).toBe("kimi-k3"));
});

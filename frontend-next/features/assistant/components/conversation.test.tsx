import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AssistantProvider } from "@/features/assistant/components/assistant-provider";
import { AssistantChat } from "@/features/assistant/components/chat";

const NOW = "2026-12-21T04:42:00Z";
const FLASH = "deepseek-v4.1-flash";
const OTHER = "example-chat-2";
const ON = { enabled: true, chat: true, jev: false, watches: true, models: [FLASH, OTHER], default_model: FLASH };
type Sent = { message_id: string; thread_id: string; text: string; scope: string; skill?: string; model?: string };
const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status }));

/** `status` is read on every request, so a test may change it between questions. */
function open(status: object, reply: (sent: Sent, n: number) => object | Promise<Response> = () => ({})) {
  const sent: Sent[] = [];
  vi.stubGlobal("fetch", vi.fn((url: string, init: RequestInit = {}) => {
    if (url.endsWith("/status")) return json(status);
    if (url.endsWith("/history")) return json({ turns: [] });
    if (!url.endsWith("/turn")) return json({});
    const body = JSON.parse(init.body as string) as Sent;
    sent.push(body);
    const extra = reply(body, sent.length);
    return extra instanceof Promise ? extra : json({ ...body, answer: `Answer to ${body.text}`, created_at: NOW, skill: "conversation", agents: [], ...extra });
  }));
  const user = userEvent.setup();
  render(<AssistantProvider><AssistantChat /></AssistantProvider>);
  return { user, sent };
}
const box = () => screen.findByRole<HTMLTextAreaElement>("textbox", { name: "Message" });
const picker = () => screen.findByRole<HTMLSelectElement>("combobox", { name: "AI model" });
const send = () => screen.getByRole<HTMLButtonElement>("button", { name: "Send" });

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("just talking", () => {
  it("opens on an empty chat, with no menu, examples or instrument", async () => {
    open(ON);
    expect((await box()).value).toBe("");
    expect(screen.getByRole("log").textContent).toBe("");
    expect(screen.queryByText(/Quick checks|Try a question/)).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Scope" })).toBeNull();
    expect(screen.getByRole("button", { name: "More options" }).getAttribute("aria-expanded")).toBe("false");
  });

  it("shows a reply as paragraphs, bold and lists, and keeps links and markup literal", async () => {
    const answer = "Hello. I can **explain** ideas.\n\nFor example:\n- market breadth\n- option greeks\n\n<img src=x> [me](https://evil.example)";
    const { user, sent } = open(ON, () => ({ answer }));
    await user.type(await box(), "hi{Enter}");
    expect((await screen.findByText("explain")).tagName).toBe("STRONG");
    expect(sent[0]).toMatchObject({ text: "hi", model: FLASH });
    expect(sent[0]).not.toHaveProperty("skill");
    const log = within(screen.getByRole("log"));
    expect(log.getByText("For example:").tagName).toBe("P");
    expect(log.getByText("market breadth").tagName).toBe("LI");
    expect(log.getByText("<img src=x> [me](https://evil.example)")).toBeTruthy();
    expect(log.queryByRole("link")).toBeNull();
    // A plain reply from the selected model carries no source line and no instrument.
    expect(log.queryByText(FLASH)).toBeNull();
    expect(log.queryByText(/NIFTY/)).toBeNull();
  });

  it("continues in one thread", async () => {
    const { user, sent } = open(ON);
    await user.type(await box(), "what is breadth{Enter}");
    await screen.findByText("Answer to what is breadth");
    await user.type(await box(), "why does it matter{Enter}");
    await screen.findByText("Answer to why does it matter");
    expect(sent[1].thread_id).toBe(sent[0].thread_id);
  });

  it("names the specialists and model behind an answer, and ignores unknown ones", async () => {
    const { user } = open(ON, () => ({ agents: ["market", "news", "broker", "constructor"], model: FLASH }));
    await user.type(await box(), "what moved{Enter}");
    expect(await screen.findByText(`Checked with Market, News · ${FLASH}`)).toBeTruthy();
  });

  it("offers to ask an unanswered question again", async () => {
    const { user, sent } = open(ON, (_, n) => (n === 1 ? { skill: "unsupported", answer: "The model did not reply." } : {}));
    await user.type(await box(), "hi{Enter}");
    await user.click(await screen.findByRole("button", { name: "Ask again" }));
    expect(await screen.findByText("Answer to hi")).toBeTruthy();
    expect(sent.map((m) => m.text)).toEqual(["hi", "hi"]);
    expect(sent[1].message_id).not.toBe(sent[0].message_id); // the first one was recorded
    expect(screen.queryByRole("button", { name: "Ask again" })).toBeNull();
  });
});

describe("model choice", () => {
  it("shows the outage only for the model that failed", async () => {
    const { user } = open({ ...ON, unavailable_models: [OTHER] });
    await user.selectOptions(await picker(), OTHER);
    expect(await screen.findByRole("button", { name: "Check again" })).toBeTruthy();
    await user.selectOptions(await picker(), FLASH);
    expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
  });

  it("sends the chosen model and remembers it the next time", async () => {
    const first = open(ON);
    expect((await picker()).value).toBe(FLASH);
    await first.user.selectOptions(await picker(), OTHER);
    await first.user.type(await box(), "hi{Enter}");
    await screen.findByText("Answer to hi");
    expect(first.sent[0].model).toBe(OTHER);
    cleanup();
    open(ON);
    expect((await picker()).value).toBe(OTHER);
  });

  it("does not switch a remembered model that is gone, and waits for a choice", async () => {
    window.localStorage.setItem("assistant.v1.model", "retired-model");
    const { user, sent } = open(ON);
    expect(await screen.findByText(/retired-model is unavailable\. Choose another model/)).toBeTruthy();
    expect((await picker()).value).toBe("retired-model");
    await user.type(await box(), "hi{Enter}");
    expect(send().disabled).toBe(true);
    expect((await box()).value).toBe("hi"); // the draft is kept
    expect(sent).toHaveLength(0);

    await user.selectOptions(await picker(), FLASH);
    expect(screen.queryByText(/is unavailable/)).toBeNull();
    await user.click(send());
    await screen.findByText("Answer to hi");
    expect(sent[0].model).toBe(FLASH);
  });

  it("still runs a direct check while the model is gone, and recovers on Check again", async () => {
    window.localStorage.setItem("assistant.v1.model", "returning-model");
    const status = { ...ON };
    const { user, sent } = open(status);
    await user.click(await screen.findByRole("button", { name: "Check again" }));
    expect(await screen.findByText(/Still unavailable/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "More options" }));
    await user.click(screen.getByRole("button", { name: "Breadth" }));
    await screen.findByText("Answer to Breadth");
    expect(sent[0].skill).toBe("breadth");
    expect(sent[0]).not.toHaveProperty("model");

    status.models = [FLASH, "returning-model"];
    await user.click(screen.getByRole("button", { name: "Check again" }));
    await waitFor(() => expect(screen.queryByText(/is unavailable/)).toBeNull());
    expect((await picker()).value).toBe("returning-model");
  });

  it("retries a failed question with the model selected now, under the same message", async () => {
    const { user, sent } = open(ON, (_, n) => (n === 1 ? json({ detail: "Model timed out" }, 503) : {}));
    await user.type(await box(), "hi{Enter}");
    expect((await screen.findByRole("alert")).textContent).toContain("Model timed out");
    await user.selectOptions(await picker(), OTHER);
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("Answer to hi");
    expect(sent[1]).toEqual({ ...sent[0], model: OTHER });
  });

  it("offers no picker and sends no model to a server that lists none", async () => {
    window.localStorage.setItem("assistant.v1.model", OTHER);
    const { user, sent } = open({ enabled: true, chat: true, jev: false, watches: true });
    await user.type(await box(), "hi{Enter}");
    await screen.findByText("Answer to hi");
    expect(screen.queryByRole("combobox", { name: "AI model" })).toBeNull();
    expect(sent[0]).not.toHaveProperty("model");
  });
});

describe("without AI", () => {
  it("keeps the checks in view, still takes a question, and recovers on Check again", async () => {
    const status = { ...ON, chat: false };
    const { user, sent } = open(status);
    expect(await screen.findByText(/AI is unavailable/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "NIFTY brief" }));
    await screen.findByText("Answer to NIFTY 50 brief");
    expect(sent[0]).toMatchObject({ skill: "nifty", scope: "NIFTY" });
    await user.type(await box(), "when is the next session");
    expect(send().disabled).toBe(false);

    status.chat = true;
    await user.click(screen.getByRole("button", { name: "Check again" }));
    await waitFor(() => expect(screen.queryByText(/AI is unavailable/)).toBeNull());
    expect(screen.queryByRole("button", { name: "NIFTY brief" })).toBeNull();
    expect((await box()).value).toBe("when is the next session");
  });
});

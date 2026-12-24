// @vitest-environment node
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const { completeSimple } = vi.hoisted(() => ({ completeSimple: vi.fn() }));

vi.mock("@earendil-works/pi-ai/models", () => ({
  createModels: () => ({
    setProvider: () => {},
    getModel: () => ({ id: "chat" }),
    getModelOfType: () => ({ id: "classifier" }),
    completeSimple,
  }),
}));
vi.mock("@earendil-works/pi-ai/providers/opencode-go", () => ({ opencodeGoProvider: () => ({}) }));

import { interpret, planStrategy } from "./pi";

const input = { text: "IT gainers over 15 minutes", scope: "NIFTY", previous: null };
const intent = {
  skill: "analysis", scope: "NIFTY", detail: "overview", follow: false,
  analysis: { analysis: "movement", sector: "IT", windows: [15], direction: "gainers" },
};

beforeEach(() => vi.stubEnv("KITE_OPENCODE_GO_KEY", "synthetic-key-never-sent"));
afterEach(() => {
  vi.unstubAllEnvs();
  completeSimple.mockReset();
});

it("returns nested analysis fields and gives the model no tools", async () => {
  completeSimple.mockResolvedValue({
    stopReason: "stop",
    content: [{ type: "text", text: "```json\n" + JSON.stringify(intent) + "\n```" }],
  });
  expect(await interpret(input, new AbortController().signal, "session")).toEqual(intent);
  const context = completeSimple.mock.calls[0][1];
  expect(Object.keys(context).sort()).toEqual(["messages", "systemPrompt"]);
  expect(context.messages).toHaveLength(1);
  expect(JSON.parse(context.messages[0].content)).toEqual(input);
  expect(context.systemPrompt).toContain("Its only keys are analysis, sector, windows, direction, emas, rsi and lookback.");
  expect(context.systemPrompt).toContain("Return unsupported instead of analysis for a schedule");
});

const says = (value: unknown) => completeSimple.mockResolvedValue({ stopReason: "stop", content: [{ type: "text", text: JSON.stringify(value) }] });

const question = { text: "why did we buy despite weak breadth", previous: null, previous_text: null };
const planned = () => planStrategy(question, new AbortController().signal);
const IDEA = "Breadth describes how many stocks take part in a move. A trigger tests its own condition, so they can disagree.";

it("plans listed intents in order, once each, from the redacted text only", async () => {
  says({ intents: ["decision", "market", "decision"], explanation: IDEA, note: "ignored" });
  expect(await planned()).toEqual({ intents: ["decision", "market"], explanation: IDEA });
  const [, context, options] = completeSimple.mock.calls[0];
  expect(Object.keys(context).sort()).toEqual(["messages", "systemPrompt"]);
  expect(JSON.parse(context.messages[0].content)).toEqual(question);
  expect(options.sessionId).toMatch(/^[a-f0-9]{32}$/);
  await planned();
  expect(completeSimple.mock.calls[1][2].sessionId).not.toEqual(options.sessionId);
});

it.each([{ intents: ["buy"] }, { intents: ["toString"] }, { intents: "rules" }, { intents: [] }, { intents: ["rules", "entry", "market", "memory"] }, {}, null])(
  "refuses the unlisted plan %j", async (value) => {
    says(value);
    await expect(planned()).rejects.toThrow("Unknown intent");
  });

it.each(["You should wait.", "Breadth fell 20 points.", "The strategy bought on weakness.", "See example.com for more.", "Theta is <b>decay</b>.", 5, null])(
  "drops the explanation %j and keeps the intents", async (explanation) => {
    says({ intents: ["entry"], explanation });
    expect(await planned()).toEqual({ intents: ["entry"], explanation: "" });
  });

it("rejects an incomplete interpretation", async () => {
  completeSimple.mockResolvedValue({ stopReason: "length", content: [{ type: "text", text: JSON.stringify(intent) }] });
  await expect(interpret(input, new AbortController().signal, "session")).rejects.toThrow("Incomplete interpretation");
});

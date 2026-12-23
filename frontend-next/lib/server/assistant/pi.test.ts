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

import { interpret } from "./pi";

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

it("rejects an incomplete interpretation", async () => {
  completeSimple.mockResolvedValue({ stopReason: "length", content: [{ type: "text", text: JSON.stringify(intent) }] });
  await expect(interpret(input, new AbortController().signal, "session")).rejects.toThrow("Incomplete interpretation");
});

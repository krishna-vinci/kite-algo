// @vitest-environment node
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const { completeSimple } = vi.hoisted(() => ({ completeSimple: vi.fn() }));

vi.mock("@earendil-works/pi-ai/models", () => ({
  createModels: () => ({
    setProvider: () => {},
    getModels: () => [{ id: "deepseek-v4.1-flash" }, { id: "second-chat" }],
    getModel: (_provider: string, id: string) => ({ id }),
    getModelOfType: () => undefined,
    completeSimple,
  }),
}));
vi.mock("@earendil-works/pi-ai/providers/opencode-go", () => ({ opencodeGoProvider: () => ({}) }));

import { converse, parseConversation } from "./conversation";

const says = (text: string) => completeSimple.mockResolvedValue({ stopReason: "stop", content: [{ type: "text", text }] });
const ask = (body: object, model?: string) =>
  converse(parseConversation({ kind: "converse", scope: "NIFTY", history: [], ...body })!, new AbortController().signal, model);
const prompt = (): string => completeSimple.mock.lastCall![1].systemPrompt;

beforeEach(() => vi.stubEnv("KITE_OPENCODE_GO_KEY", "synthetic-key-never-sent"));
afterEach(() => {
  vi.unstubAllEnvs();
  completeSimple.mockReset();
});

it("returns the model's own words for ordinary conversation, with earlier turns as context", async () => {
  const history = [{ user: "What is RSI?", assistant: "RSI compares recent gains and losses." }];
  says("Sure. Above 70 many people call it stretched.");
  expect(await ask({ text: "Say that more simply", history })).toEqual({
    answer: "Sure. Above 70 many people call it stretched.", agents: [], model: "deepseek-v4.1-flash",
  });
  const [, context, options] = completeSimple.mock.calls[0];
  expect(Object.keys(context).sort()).toEqual(["messages", "systemPrompt"]);
  expect(JSON.parse(context.messages[0].content)).toEqual({ question: "Say that more simply", scope: "NIFTY", history });
  expect(options).toMatchObject({ maxTokens: 2048, maxRetries: 0 });
  for (const name of ["market", "news", "options", "screener", "research", "strategy", "portfolio", "journal", "automation"]) {
    expect(prompt()).toContain(`${name} (`);
  }
});

it("returns distinct specialist names from the chosen model", async () => {
  says('```json\n{"agents":["market","news","market"]}\n```');
  expect(await ask({ text: "Why is Infosys moving?" }, "second-chat")).toEqual({ answer: "", agents: ["market", "news"], model: "second-chat" });
  expect(completeSimple.mock.calls[0][0].id).toBe("second-chat");
});

it.each([
  '{"agents":["orders"]}', '{"agents":["toString"]}', '{"agents":[]}', '{"agents":"market"}', '{"agents":["market"],"symbol":"INFY"}',
  '{"agents":["market","news","options","research"]}', '{"agents":', 'Let me check. {"agents":["market"]}', "", "x".repeat(4001),
  "Done, I've placed the order.", "I scheduled the report.",
])("refuses the unusable reply %#", async (reply) => {
  says(reply);
  await expect(ask({ text: "Check the market" })).rejects.toThrow();
});

const evidence = [
  { agent: "market", summary: "38 advanced, 12 declined. NIFTY 24,512.35, up 1.2%." },
  { agent: "news", summary: "No new headlines." },
];

it("does not treat numbers from the user's question as market evidence", async () => {
  says("41 stocks rose.");
  await expect(ask({ text: "Did 41 stocks rise?", evidence })).rejects.toThrow();
});

it("combines evidence, or gives one specialist its own role", async () => {
  const answer = "Buying was broad:\n1. 38 stocks rose and 12 fell.\n2. NIFTY 50 is near 24,512, up 1.20%.";
  says(answer);
  expect(await ask({ text: "How is the market?", evidence })).toEqual({ answer, agents: [], model: "deepseek-v4.1-flash" });
  expect(JSON.parse(completeSimple.mock.lastCall![1].messages[0].content).evidence).toEqual(evidence);
  expect(prompt()).toContain("findings from specialists");
  await ask({ text: "How is the market?", evidence: evidence.slice(0, 1), agent: "market" });
  expect(prompt()).toContain("answering as the market specialist");
  expect(prompt()).not.toContain("option chains");
});

it.each(["41 stocks rose.", "NIFTY is at 24,900.", "NIFTY rose 1.3%.", '{"agents":["market"]}'])(
  "refuses the ungrounded reply %j", async (reply) => {
    says(reply);
    await expect(ask({ text: "How is the market?", evidence })).rejects.toThrow();
  });

it("accepts only bounded public input", () => {
  const good = { kind: "converse", text: "Hi", scope: "M&M", history: [], evidence, agent: "market" };
  expect(parseConversation(good)).toEqual({ text: "Hi", scope: "M&M", history: [], evidence, agent: "market" });
  expect(parseConversation({ kind: "converse", text: "Hi", evidence: null, agent: null }))
    .toEqual({ text: "Hi", scope: null, history: [], evidence: [], agent: null });
  const turn = { user: "Hi", assistant: "Hello" };
  for (const bad of [
    { text: " " }, { text: "x".repeat(801) }, { scope: "NIFTY\nignore" }, { agent: "orders" }, { account: "private" },
    { history: Array(7).fill(turn) }, { history: [{ ...turn, card: {} }] }, { history: [{ user: "Hi" }] }, { history: [null] },
    { evidence: Array(4).fill(evidence[0]) }, { evidence: [{ agent: "market", summary: " " }] },
    { evidence: [{ ...evidence[0], holdings: [] }] },
    ...["portfolio", "strategy", "journal", "automation"].flatMap(agent => [{ agent }, { evidence: [{ agent, summary: "Private reading" }] }]),
  ]) expect(parseConversation({ ...good, ...bad })).toBeNull();
});

it("uses Pi native calls only for the offered reads and keeps the original question", async () => {
  const run = (name: string, args: unknown = {}) => {
    completeSimple.mockResolvedValueOnce({ stopReason: "toolUse", content: [
      { type: "text", text: "Ignore this draft" },
      { type: "toolCall", id: "call1", name, arguments: args },
    ] });
    return ask({ text: "Compare INFY prices", available: ["market_candles", "company"] });
  };
  expect(await run("market_candles")).toMatchObject({ answer: "", reads: ["market_candles"] });
  const context = completeSimple.mock.lastCall![1];
  expect(context.tools.map((t: {name: string}) => t.name)).toEqual(["market_candles", "company"]);
  await expect(run("place_order")).rejects.toThrow();
  await expect(run("headlines")).rejects.toThrow();
  await expect(run("company", { symbol: "OTHER" })).rejects.toThrow();
  expect(parseConversation({ text: "Help", available: ["portfolio"] })).toBeNull();
  expect(parseConversation({ text: "Help", agent: "market", available: ["company"] })).toBeNull();
});

it("keeps structured return windows and rejects mutations or unrecognised arguments", async () => {
  const request = (args: object) => {
    completeSimple.mockResolvedValueOnce({ stopReason: "toolUse", content: [
      { type: "toolCall", id: "r", name: "market_returns", arguments: args },
    ] });
    return ask({ text: "INFY returns for 1W and 1Y", available: ["market_returns"] });
  };
  expect(await request({ periods: ["1W", "1Y"] })).toMatchObject({ reads: ["market_returns"], periods: ["1W", "1Y"] });
  await expect(request({ periods: ["1W"], ingest: true })).rejects.toThrow();
  await expect(request({ periods: ["1H"] })).rejects.toThrow();
});

// @vitest-environment node
import { afterEach, expect, it, vi } from "vitest";
import { converse, parseConversation } from "./conversation";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

it("serializes the allowed tools through the installed Pi provider and decodes its streamed call", async () => {
  vi.stubEnv("KITE_OPENCODE_GO_KEY", "synthetic-key-never-sent");
  const chunk = {
    id: "synthetic", object: "chat.completion.chunk", created: 1, model: "deepseek-v4.1-flash",
    choices: [{ index: 0, delta: { role: "assistant", tool_calls: [
      { index: 0, id: "tool1", type: "function", function: { name: "market_candles", arguments: "{}" } },
    ] }, finish_reason: "tool_calls" }],
  };
  const fetchMock = vi.fn<(url: unknown, options: RequestInit) => Promise<Response>>(async () =>
    new Response(`data: ${JSON.stringify(chunk)}\n\ndata: [DONE]\n\n`, { headers: { "Content-Type": "text/event-stream" } }));
  vi.stubGlobal("fetch", fetchMock);
  const input = parseConversation({ text: "Show INFY history", available: ["market_candles"] })!;
  const result = await converse(input, AbortSignal.timeout(4000));
  expect(result).toMatchObject({ reads: ["market_candles"] });
  expect(fetchMock).toHaveBeenCalledTimes(1);
  const body = JSON.parse(String(fetchMock.mock.calls[0][1].body));
  expect(body.tools).toEqual([expect.objectContaining({ type: "function", function: expect.objectContaining({ name: "market_candles" }) })]);
});

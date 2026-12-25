// @vitest-environment node
import { afterEach, expect, it, vi } from "vitest";

import { POST } from "./route";

const secret = "synthetic-test-service-secret-of-32-bytes";

function post(data: object, authorized = true) {
  const body = JSON.stringify(data);
  return POST(new Request("http://localhost/internal/assistant/infer", {
    method: "POST", body,
    headers: {
      cookie: "app_access_token=synthetic",
      "content-length": String(Buffer.byteLength(body)),
      ...(authorized ? { authorization: `Bearer ${secret}` } : {}),
    },
  }));
}

afterEach(() => vi.unstubAllEnvs());

it("requires service authentication independently of an app cookie", async () => {
  vi.stubEnv("KITE_ASSISTANT_SECRET", "");
  expect((await post({ kind: "status" })).status).toBe(404);
  vi.stubEnv("KITE_ASSISTANT_SECRET", secret);
  expect((await post({ kind: "status" }, false)).status).toBe(403);
  expect((await post({ kind: "interpret", text: "No session" })).status).toBe(400);
  expect((await post({ kind: "trade" })).status).toBe(400);
  expect((await post({ kind: "classify", titles: Array(9).fill("x") })).status).toBe(400);
});

it("accepts only redacted strategy text and a listed previous intent", async () => {
  vi.stubEnv("KITE_ASSISTANT_SECRET", secret);
  vi.stubEnv("KITE_OPENCODE_GO_KEY", "");
  for (const bad of [
    { text: "why did it sell 75 lots", previous: null }, { text: "why did Alpha exit", previous: null },
    { text: "", previous: null }, { text: "why", previous: "buy" }, { text: "why" }, { previous: null },
    { text: "why", previous: null, previous_text: "Alpha lost 500" }, { text: "why", previous: null, previous_text: undefined },
  ]) expect((await post({ kind: "strategy", previous_text: null, ...bad })).status).toBe(400);
  // Valid input reaches the model step, which has no key here.
  expect((await post({ kind: "strategy", text: "why did _ exit after # minutes", previous: "decision", previous_text: "my _ positions" })).status).toBe(503);
});

it("resolves both Pi model types and fails closed without explicit service credentials", async () => {
  vi.stubEnv("KITE_ASSISTANT_SECRET", secret);
  vi.stubEnv("KITE_OPENCODE_GO_KEY", "");
  expect(await (await post({ kind: "status" })).json()).toEqual({ chat: false, jev: false, models: [], default_model: null });
  expect((await post({ kind: "classify", titles: ["Example"] })).status).toBe(503);
  vi.stubEnv("KITE_OPENCODE_GO_KEY", "synthetic-key-never-sent");
  const status = await (await post({ kind: "status" })).json();
  expect(status).toMatchObject({ chat: true, jev: true, default_model: "deepseek-v4.1-flash" });
  expect(status.models).toContain("deepseek-v4.1-flash");
  expect(status.models).not.toContain("jev-1.14");
});

it("accepts a configured model on any request and refuses others without replacing them", async () => {
  vi.stubEnv("KITE_ASSISTANT_SECRET", secret);
  vi.stubEnv("KITE_OPENCODE_GO_KEY", "");
  const plan = { kind: "plan_research", topics: ["breadth"] };
  // Valid input reaches the model step, which has no key here.
  for (const model of ["deepseek-v4.1-flash", null]) expect((await post({ ...plan, model })).status).toBe(503);
  for (const model of ["jev-1.14", "missing", "", 5]) expect((await post({ ...plan, model })).status).toBe(400);
  expect((await post({ kind: "classify", titles: ["Example"], model: "missing" })).status).toBe(503);
});

it("gives only conversations the larger size limit", async () => {
  vi.stubEnv("KITE_ASSISTANT_SECRET", secret);
  vi.stubEnv("KITE_OPENCODE_GO_KEY", "");
  const turn = { user: "Hi", assistant: "x".repeat(2000) };
  const talk = { kind: "converse", text: "Hi", scope: "NIFTY", history: Array(5).fill(turn) };
  expect((await post(talk)).status).toBe(503);
  expect((await post({ ...talk, agent: "orders" })).status).toBe(400);
  expect((await post({ ...talk, history: Array(6).fill({ ...turn, assistant: "x".repeat(3000) }) })).status).toBe(413);
  expect((await post({ kind: "interpret", session: "a".repeat(32), text: "x".repeat(9000) })).status).toBe(413);
});

it("validates the explanation envelope before sending anything to Pi", async () => {
  vi.stubEnv("KITE_ASSISTANT_SECRET", secret);
  vi.stubEnv("KITE_OPENCODE_GO_KEY", "");
  const fact = { id: "f1", type: "breadth", text: "Sample market breadth" };
  const data = { kind: "explain", question: "Summarise this", facts: [fact, { ...fact, id: "f2" }, { ...fact, id: "f3" }] };
  expect((await post(data)).status).toBe(503);
  for (const bad of [{ ...data, question: "" }, { ...data, facts: [fact] },
    { ...data, facts: [...data.facts, fact] }, { ...data, facts: [...data.facts, { ...fact, id: "f4", note: "private" }] },
  ]) expect((await post(bad)).status).toBe(400);
});

it("accepts only the exact research envelopes", async () => {
  vi.stubEnv("KITE_ASSISTANT_SECRET", secret);
  vi.stubEnv("KITE_OPENCODE_GO_KEY", "");
  const plan = { kind: "plan_research", topics: ["breadth"] };
  const fact = { id: "f1", type: "breadth", text: "Sample market breadth", tool: "breadth" };
  const synthesis = { kind: "synthesise", facts: [fact, { ...fact, id: "f2", tool: "movement" }] };
  // Valid input reaches the model step, which has no key here.
  for (const good of [plan, { ...plan, topics: [] }, synthesis]) expect((await post(good)).status).toBe(503);
  for (const bad of [
    { kind: "plan_research" }, { ...plan, topics: ["orders"] }, { ...plan, topics: ["breadth", "breadth"] },
    { ...plan, topics: "breadth" }, { ...plan, question: "What should I buy" }, { ...plan, provider: "other" },
    { ...synthesis, facts: [fact] }, { ...synthesis, facts: [fact, fact] }, { ...synthesis, question: "Why" },
    { ...synthesis, facts: [fact, { ...fact, id: "f2", tool: "orders" }] },
    { ...synthesis, facts: [fact, { ...fact, id: "f2", note: "private" }] },
    { ...synthesis, facts: [fact, { ...fact, id: "f2", text: "x".repeat(161) }] },
    { ...synthesis, facts: Array.from({ length: 13 }, (_, i) => ({ ...fact, id: `f${i + 1}` })) },
  ]) expect((await post(bad)).status).toBe(400);
});

it("accepts only a bounded notebook instruction and nothing else", async () => {
  vi.stubEnv("KITE_ASSISTANT_SECRET", secret);
  vi.stubEnv("KITE_OPENCODE_GO_KEY", "");
  const good = { kind: "notebook", instruction: "x".repeat(800) };
  // Valid input reaches the model step, which has no key here.
  expect((await post(good)).status).toBe(503);
  for (const bad of [
    { kind: "notebook" }, { ...good, instruction: " " }, { ...good, instruction: "x".repeat(801) },
    { ...good, instruction: ["breadth"] }, { ...good, notes: ["private"] }, { ...good, title: "Sample" },
  ]) expect((await post(bad)).status).toBe(400);
});

it("keeps configuration checks available while all inference slots are occupied", async () => {
  vi.stubEnv("KITE_ASSISTANT_SECRET", secret);
  const pi = await import("@/lib/server/assistant/pi");
  let finish!: () => void;
  const held = new Promise<void>(resolve => { finish = resolve; });
  const spy = vi.spyOn(pi, "interpret").mockImplementation(() => held.then(() => ({})));
  const input = { kind: "interpret", text: "breadth", session: "a".repeat(32) };
  const pending = Array.from({ length: 4 }, () => post(input));
  try {
    await vi.waitFor(() => expect(spy).toHaveBeenCalledTimes(4));
    expect((await post({ kind: "status" })).status).toBe(200);
    expect((await post(input)).status).toBe(429);
  } finally {
    finish();
    await Promise.all(pending);
    spy.mockRestore();
  }
});

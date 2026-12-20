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

it("resolves both Pi model types and fails closed without explicit service credentials", async () => {
  vi.stubEnv("KITE_ASSISTANT_SECRET", secret);
  vi.stubEnv("KITE_OPENCODE_GO_KEY", "");
  expect(await (await post({ kind: "status" })).json()).toEqual({ chat: false, jev: false });
  expect((await post({ kind: "classify", titles: ["Example"] })).status).toBe(503);
  vi.stubEnv("KITE_OPENCODE_GO_KEY", "synthetic-key-never-sent");
  expect(await (await post({ kind: "status" })).json()).toEqual({ chat: true, jev: true });
});

import { beforeEach, expect, it, vi } from "vitest";

import { previewScan, triggerAlertsScreenerRun, warmScreenerCandles } from "@/features/alerts/api";
import { apiFetch } from "@/lib/api/client";

vi.mock("@/lib/api/client", () => ({ apiFetch: vi.fn() }));
const fetched = vi.mocked(apiFetch);
beforeEach(() => fetched.mockReset());

it("asks again for a slow scan until its result is ready", async () => {
  const result = { ok: true, status: "complete", members: [] };
  fetched.mockResolvedValueOnce({ ok: true, trial_id: "t1" }).mockResolvedValueOnce({ ok: true, trial_id: "t1" }).mockResolvedValueOnce(result);
  expect(await previewScan({}, "me")).toBe(result);
  expect(fetched.mock.calls.map(([path]) => path)).toEqual([
    "/api/alerts/screeners/preview?scope=me", "/api/alerts/screeners/trials/t1?scope=me", "/api/alerts/screeners/trials/t1?scope=me",
  ]);
});

it("joins a waiting run or candle fetch with the same request", async () => {
  fetched.mockResolvedValueOnce({ status: "waiting" }).mockResolvedValueOnce({ status: "running", run_id: "r" });
  expect((await triggerAlertsScreenerRun("w", { idempotencyKey: "k", scope: "me" })).run_id).toBe("r");
  expect(new Set(fetched.mock.calls.map(([path]) => path)).size).toBe(1);
  fetched.mockResolvedValueOnce({ status: "running" }).mockResolvedValueOnce({ status: "complete", warmed: 3 });
  expect((await warmScreenerCandles("w", "me")).warmed).toBe(3);
});

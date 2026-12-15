import { beforeEach, describe, expect, it, vi } from "vitest";

import { startOnPractice, startOnRealMoney, type Started } from "@/features/options/lib/ready-made";
import * as api from "@/lib/hosted-strategies/api";
import type { ReadyMadeParams, ReadyMadePreview } from "@/lib/options/types";

vi.mock("@/lib/hosted-strategies/api");
vi.mock("@/lib/api/client");

const params: ReadyMadeParams = { structure: "bull_call_spread", underlying: "NIFTY", expiry: "2026-12-22", lots: 1 };
const preview = { risk_policy: { naked_permitted: false } } as unknown as ReadyMadePreview;

function input(over: Partial<Parameters<typeof startOnRealMoney>[0]> = {}) {
  let started: Started | null = over.started ?? null;
  return {
    name: "NIFTY bull call spread 25900/26000, 2026-12-22, 09:45", params, preview, moneyInr: 31000, accountScope: "", marketOpen: true,
    started, onStep: (next: Started) => { started = next; }, ...over,
  };
}

describe("starting a ready-made trade", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(api.createHostedStrategy).mockResolvedValue({ strategy_id: "hs_1" } as never);
    vi.mocked(api.createHostedVersion).mockResolvedValue({ version_id: "v1" } as never);
  });

  it("real money with the market open: saves the schedule and runs once now in live mode, leaving the schedule on", async () => {
    const order: string[] = [];
    vi.mocked(api.saveHostedSchedule).mockImplementation((async () => void order.push("schedule")) as never);
    vi.mocked(api.runHostedStrategy).mockImplementation((async () => void order.push("run")) as never);
    let started: Started | null = null;
    await expect(startOnRealMoney(input({ onStep: (next) => { started = next; } }))).resolves.toBe("hs_1");
    expect(order).toEqual(["schedule", "run"]);
    expect(api.runHostedStrategy).toHaveBeenCalledWith("hs_1", { version_id: "v1", params, execution_mode: "live", job_kind: "finite", idempotency_key: started!.runKey });
    // The owner still approves: no standing grant is issued.
    expect(api.issueExecutionGrant).not.toHaveBeenCalled();
    expect(api.setAuthorizationMode).toHaveBeenCalledWith("hs_1", expect.objectContaining({ mode: "approval_based" }));
  });

  it("real money with the market closed: only the schedule", async () => {
    await startOnRealMoney(input({ marketOpen: false }));
    expect(api.saveHostedSchedule).toHaveBeenCalledWith("hs_1", expect.objectContaining({ enabled: true, execution_mode: "live", at_time: "10:00" }));
    expect(api.runHostedStrategy).not.toHaveBeenCalled();
  });

  it("practice with the market open still runs now and keeps its schedule", async () => {
    await startOnPractice(input({ accountScope: "kite:paper-1" }));
    expect(api.runHostedStrategy).toHaveBeenCalledWith("hs_1", expect.objectContaining({ execution_mode: "paper" }));
  });

  it("a retry after a failed run reuses the strategy, its name and the same run key", async () => {
    vi.mocked(api.runHostedStrategy).mockRejectedValueOnce(new Error("lost"));
    let started: Started | null = null;
    const base = input({ onStep: (next) => { started = next; } });
    await expect(startOnRealMoney(base)).rejects.toThrow("lost");
    const firstKey = started!.runKey;
    // Pressed again a minute later: the name would differ, but the trade is the same.
    await expect(startOnRealMoney({ ...base, name: "NIFTY bull call spread 25900/26000, 2026-12-22, 09:46", started })).resolves.toBe("hs_1");
    expect(api.createHostedStrategy).toHaveBeenCalledTimes(1);
    expect(api.createHostedStrategy).toHaveBeenCalledWith(expect.objectContaining({ name: "NIFTY bull call spread 25900/26000, 2026-12-22, 09:45" }));
    expect(started!.name).toBe("NIFTY bull call spread 25900/26000, 2026-12-22, 09:45");
    expect(vi.mocked(api.runHostedStrategy).mock.calls.map((c) => c[1].idempotency_key)).toEqual([firstKey, firstKey]);
    expect(api.setHostedScheduleEnabled).not.toHaveBeenCalled();
  });

  it("a different trade starts a new strategy even with the same time", async () => {
    let started: Started | null = null;
    await startOnRealMoney(input({ onStep: (next) => { started = next; } }));
    vi.mocked(api.createHostedStrategy).mockResolvedValue({ strategy_id: "hs_2" } as never);
    await expect(startOnRealMoney(input({ params: { ...params, expiry: "2026-12-29" }, started }))).resolves.toBe("hs_2");
    expect(api.createHostedStrategy).toHaveBeenCalledTimes(2);
  });

  it("refuses real money for more than one lot or a naked structure", async () => {
    await expect(startOnRealMoney(input({ params: { ...params, lots: 2 } }))).rejects.toThrow(/one lot/);
    await expect(startOnRealMoney(input({ params: { ...params, structure: "short_strangle" } }))).rejects.toThrow(/hedged/);
  });
});

import { beforeEach, describe, expect, it, vi } from "vitest";

import { readDraft } from "@/features/options/components/ready-made-page";
import {
  DEFAULT_STRUCTURE, LIVE_SCOPE, isNakedShort, realMoneyUnavailable, startOnPractice, startOnRealMoney, type Started,
} from "@/features/options/lib/ready-made";
import { apiFetch } from "@/lib/api/client";
import * as api from "@/lib/hosted-strategies/api";
import type { ReadyMadePreview } from "@/lib/options/types";

vi.mock("@/lib/hosted-strategies/api");
vi.mock("@/lib/api/client");

const draft = {
  structure: "iron_condor", underlying: "NIFTY" as const, expiry: "nearest",
  distance: "4", wings: "2", lots: "1", stop: "", target: "5000",
};

describe("ready-made options", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(api.createHostedStrategy).mockResolvedValue({ strategy_id: "hs_1" } as never);
    vi.mocked(api.createHostedVersion).mockResolvedValue({ version_id: "v1" } as never);
  });

  it("sends only what the trade uses", () => {
    expect(readDraft(draft)).toEqual({
      params: { structure: "iron_condor", underlying: "NIFTY", expiry: "nearest", lots: 1, distance_strikes: 4, wing_width: 2, target_inr: 5000 },
    });
    expect(readDraft({ ...draft, structure: "short_straddle", target: "" })).toEqual({
      params: { structure: "short_straddle", underlying: "NIFTY", expiry: "nearest", lots: 1 },
    });
    expect(readDraft({ ...draft, distance: "0" })).toHaveProperty("problem");
    expect(readDraft({ ...draft, stop: "-5" })).toHaveProperty("problem");
  });

  it("defaults to a hedged trade and flags the unhedged shorts", () => {
    expect(isNakedShort(DEFAULT_STRUCTURE)).toBe(false);
    expect(["short_straddle", "short_strangle"].every(isNakedShort)).toBe(true);
    expect(isNakedShort("long_straddle")).toBe(false);
  });

  it("starts on paper with the previewed risk permission, and a retry does not create a second strategy", async () => {
    const read = readDraft(draft);
    if (!("params" in read)) throw new Error(read.problem);
    let started: Started | null = null;
    const input = () => ({
      name: "NIFTY iron condor", params: read.params, preview: { risk_policy: { naked_permitted: false } } as unknown as ReadyMadePreview,
      moneyInr: 200000, accountScope: "kite:paper", marketOpen: true, started, onStep: (next: Started) => { started = next; },
    });
    vi.mocked(api.saveHostedSchedule).mockRejectedValueOnce(new Error("lost"));
    await expect(startOnPractice(input())).rejects.toThrow("lost");
    await expect(startOnPractice(input())).resolves.toBe("hs_1");
    expect(api.createHostedStrategy).toHaveBeenCalledTimes(1);
    expect(api.createHostedVersion).toHaveBeenCalledTimes(1);
    expect(api.createHostedVersion).toHaveBeenCalledWith("hs_1", expect.objectContaining({ risk_policy: { naked_permitted: false } }));
    expect(api.runHostedStrategy).toHaveBeenCalledTimes(1);
    expect(api.runHostedStrategy).toHaveBeenCalledWith("hs_1", expect.objectContaining({ execution_mode: "paper" }));
    // The paper account's cash is set once, before the strategy exists; the retry does not set it again.
    expect(apiFetch).toHaveBeenCalledTimes(1);
    expect(apiFetch).toHaveBeenCalledWith("/api/system/paper/accounts/kite%3Apaper/practice-money", { method: "POST", json: { amount: 200000 } });
  });

  it("does not start when the practice cash cannot be set, and never touches it for real money", async () => {
    const read = readDraft(draft);
    if (!("params" in read)) throw new Error(read.problem);
    const input = {
      name: "NIFTY iron condor", params: read.params, preview: { risk_policy: {} } as unknown as ReadyMadePreview,
      moneyInr: 200000, accountScope: "kite:paper", marketOpen: true, started: null, onStep: () => {},
    };
    vi.mocked(apiFetch).mockRejectedValueOnce(new Error("down"));
    await expect(startOnPractice(input)).rejects.toThrow("down");
    expect(api.createHostedStrategy).not.toHaveBeenCalled();
    vi.mocked(apiFetch).mockClear();
    await startOnRealMoney(input);
    expect(apiFetch).not.toHaveBeenCalled();
  });

  it("starts real money approval-based on the live account, with no grant and no run now", async () => {
    const read = readDraft(draft, "live");
    if (!("params" in read)) throw new Error(read.problem);
    const input = {
      name: "NIFTY iron condor", params: read.params, preview: { risk_policy: {} } as unknown as ReadyMadePreview,
      moneyInr: 100000, accountScope: "kite:paper", marketOpen: true, started: null, onStep: () => {},
    };
    await expect(startOnRealMoney(input)).resolves.toBe("hs_1");
    expect(api.createHostedStrategy).toHaveBeenCalledWith(expect.objectContaining({ execution_mode: "live", account_scope: LIVE_SCOPE }));
    expect(api.setAuthorizationMode).toHaveBeenCalledWith("hs_1", expect.objectContaining({ mode: "approval_based" }));
    expect(api.issueExecutionGrant).not.toHaveBeenCalled();
    expect(api.saveHostedSchedule).toHaveBeenCalledWith("hs_1", expect.objectContaining({ execution_mode: "live", enabled: true }));
    expect(api.runHostedStrategy).not.toHaveBeenCalled();
    await expect(startOnRealMoney({ ...input, params: { ...read.params, lots: 2 } })).rejects.toThrow("one lot");
  });

  it("real money takes one lot of a hedged trade only", () => {
    expect(readDraft(draft, "live")).toHaveProperty("params");
    expect(readDraft({ ...draft, structure: "short_strangle" }, "live")).toHaveProperty("problem");
    expect(readDraft({ ...draft, structure: "buy_call" }, "live")).toHaveProperty("problem");
    expect(readDraft({ ...draft, lots: "2" }, "live")).toHaveProperty("problem");
    expect(readDraft({ ...draft, lots: "2" })).toHaveProperty("params");
  });

  it("offers real money only when the server opens it", () => {
    const open = { execution_modes: ["paper", "live"], live_lanes: ["options"], account_scopes: [LIVE_SCOPE] };
    expect(realMoneyUnavailable(open)).toBeNull();
    expect(realMoneyUnavailable({ ...open, execution_modes: ["paper"] })).toMatch(/switched off/);
    expect(realMoneyUnavailable({ ...open, live_lanes: ["cnc"] })).toMatch(/options/);
    expect(realMoneyUnavailable({ ...open, account_scopes: ["kite:paper"] })).toMatch(/account/);
    expect(realMoneyUnavailable(undefined)).not.toBeNull();
  });
});

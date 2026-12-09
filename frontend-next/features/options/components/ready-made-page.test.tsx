import { beforeEach, describe, expect, it, vi } from "vitest";

import { readDraft } from "@/features/options/components/ready-made-page";
import { DEFAULT_STRUCTURE, isNakedShort, startOnPractice, type Started } from "@/features/options/lib/ready-made";
import * as api from "@/lib/hosted-strategies/api";
import type { ReadyMadePreview } from "@/lib/options/types";

vi.mock("@/lib/hosted-strategies/api");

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
  });
});

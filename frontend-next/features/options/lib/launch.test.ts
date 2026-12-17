import { describe, expect, it } from "vitest";

import { launchBody, launchProblem, matchBody } from "@/features/options/lib/launch";
import { PRACTICE, REAL_MONEY, type Money } from "@/features/options/lib/ready-made";
import type { ReadyMadeParams } from "@/lib/options/types";

const params = { structure: "bull_call_spread", underlying: "NIFTY", expiry: "2026-12-29", lots: 1, exits: { time_exit: "15:10" } } as unknown as ReadyMadeParams;
const context = { money: PRACTICE as Money, accountScope: "kite:paper", params };

describe("builder launch bodies", () => {
  it("matches on the one-off entry, the mode and the trade", () => {
    expect(matchBody(context)).toEqual({ execution_mode: "paper", account_scope: "kite:paper", entry: { kind: "one_off" }, params });
    expect(matchBody({ ...context, money: REAL_MONEY, accountScope: "kite:XJJ446" }).execution_mode).toBe("live");
  });

  it("reuses a setup of an existing strategy", () => {
    const body = launchBody(context, { ideaId: "si_01", newName: "", setupId: "hs_01", setupLabel: "ignored" }, 15000, "k1");
    expect(body).toMatchObject({ idea_id: "si_01", setup_id: "hs_01", allocation_inr: 15000, idempotency_key: "k1" });
    expect(body).not.toHaveProperty("new_idea_name");
    expect(body).not.toHaveProperty("setup_label");
  });

  it("creates a strategy and a setup, and leaves a blank label to the server", () => {
    const named = launchBody(context, { ideaId: null, newName: " Directional Call Spread ", setupId: null, setupLabel: "NIFTY · time exit 14:30" }, 1, "k2");
    expect(named).toMatchObject({ new_idea_name: "Directional Call Spread", setup_label: "NIFTY · time exit 14:30" });
    expect(launchBody(context, { ideaId: "si_01", newName: "", setupId: null, setupLabel: "  " }, 1, "k3")).not.toHaveProperty("setup_label");
  });

  it("asks for a name before a new strategy starts", () => {
    expect(launchProblem({ ideaId: null, newName: " ", setupId: null, setupLabel: "" })).toBe("Name the strategy.");
    expect(launchProblem({ ideaId: "si_01", newName: "", setupId: null, setupLabel: "" })).toBeNull();
  });
});

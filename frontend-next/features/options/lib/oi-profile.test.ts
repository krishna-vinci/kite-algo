import { describe, expect, it } from "vitest";

import { cleanStrikes, findWalls, maxProfileOi, wallStrike } from "@/features/options/lib/oi-profile";
import type { OiProfile } from "@/lib/options/types";

const strikes = [
  { strike: 26000, ce_oi: 9_000_000, pe_oi: 1_000_000, ce_oi_change: 100, pe_oi_change: -50 },
  { strike: 25800, ce_oi: 2_000_000, pe_oi: 4_000_000, ce_oi_change: 0, pe_oi_change: 10 },
  { strike: 25600, ce_oi: 500_000, pe_oi: 8_000_000, ce_oi_change: null, pe_oi_change: 20 },
  { strike: 26200, ce_oi: 7_000_000, pe_oi: 100_000 },
];

describe("OI walls", () => {
  it("reads a wall that is a number or an object", () => {
    expect(wallStrike(26000)).toBe(26000);
    expect(wallStrike({ strike: 25600, oi: 5 })).toBe(25600);
    expect(wallStrike(null)).toBeNull();
  });

  it("uses the server's walls when it sends both", () => {
    const profile: OiProfile = { strikes, call_wall: 26200, put_wall: { strike: 25800 }, spot: 25900 };
    expect(findWalls(profile, 25900)).toEqual({ call: 26200, put: 25800 });
  });

  it("finds the call wall above the price and the put wall below it otherwise", () => {
    expect(findWalls({ strikes }, 25900)).toEqual({ call: 26000, put: 25600 });
    // A heavy strike on the wrong side of the price is not a wall.
    expect(findWalls({ strikes }, 26100)).toEqual({ call: 26200, put: 25600 });
  });

  it("fills in only the missing wall", () => {
    expect(findWalls({ strikes, call_wall: 26200 }, 25900)).toEqual({ call: 26200, put: 25600 });
  });
});

describe("profile rows", () => {
  it("sorts by strike and finds the longest bar", () => {
    expect(cleanStrikes({ strikes }).map((r) => r.strike)).toEqual([25600, 25800, 26000, 26200]);
    expect(maxProfileOi(cleanStrikes({ strikes }))).toBe(9_000_000);
    expect(cleanStrikes(undefined)).toEqual([]);
  });
});

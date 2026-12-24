import { describe, expect, it } from "vitest";

import {
  CALL_COLUMNS,
  PHONE_CALL_COLUMNS,
  atmIvOf,
  atmStrikeOf,
  columnsFor,
  daysLeft,
  fitWindow,
  inTheMoney,
  maxOpenInterest,
  msToExpiry,
  parseColumnSet,
  parseUnderlying,
  parseWindow,
  spotLineAfter,
  straddleOf,
  timeToExpiry,
} from "@/features/options/lib/chain-model";
import type { OptionChainRow, OptionContractView } from "@/lib/options/types";

function contract(over: Partial<OptionContractView>): OptionContractView {
  return { token: 1, tsym: "X", lot_size: 75, ltp: 100, iv: 0.14, oi: 1000, delta: 0.5, gamma: null, theta: null, vega: null, rho: null, updated_at: null, ...over };
}
const row = (strike: number, ce: Partial<OptionContractView> = {}, pe: Partial<OptionContractView> = {}): OptionChainRow => ({ strike, ce: contract(ce), pe: contract(pe) });

describe("column sets", () => {
  it("shows OI, OI change, volume, IV, delta and price in the basic set, price next to the strike", () => {
    expect(columnsFor("basic", "ce", false)).toEqual(["oi", "oi_change", "volume", "iv", "delta", "ltp"]);
    expect(columnsFor("basic", "pe", false)).toEqual(["ltp", "delta", "iv", "volume", "oi_change", "oi"]);
  });

  it("has a Greeks set with all four Greeks and an OI set without them", () => {
    expect(CALL_COLUMNS.greeks).toEqual(expect.arrayContaining(["delta", "gamma", "theta", "vega", "iv", "ltp"]));
    expect(CALL_COLUMNS.oi).toEqual(["oi", "oi_change", "volume", "ltp"]);
    expect(CALL_COLUMNS.oi).not.toContain("delta");
  });

  it("keeps a phone to price, OI, OI change and IV whatever the set", () => {
    for (const set of ["basic", "greeks", "oi"] as const) {
      expect([...columnsFor(set, "ce", true)].sort()).toEqual([...PHONE_CALL_COLUMNS].sort());
    }
    expect(columnsFor("basic", "pe", true)[0]).toBe("ltp");
  });

  it("parses the URL values with safe defaults", () => {
    expect(parseColumnSet("greeks")).toBe("greeks");
    expect(parseColumnSet("nonsense")).toBe("basic");
    expect(parseWindow("15")).toBe(15);
    expect(parseWindow("500")).toBe(40);
    expect(parseWindow("x")).toBe(10);
    expect(parseUnderlying("bank nifty")).toBe("BANKNIFTY");
    expect(parseUnderlying(null)).toBe("NIFTY");
  });
});

describe("ATM and the spot line", () => {
  const rows = [row(25800), row(25900), row(26000), row(26100)];

  it("uses the server's nearest strike, or finds it from the price", () => {
    expect(atmStrikeOf(rows, 25921, 25900)).toBe(25900);
    expect(atmStrikeOf(rows, 25961, null)).toBe(26000);
    expect(atmStrikeOf(rows, null, null)).toBeNull();
  });

  it("draws the spot line after the last strike at or below the price", () => {
    const strikes = rows.map((r) => r.strike);
    expect(spotLineAfter(strikes, 25921)).toBe(1);
    expect(spotLineAfter(strikes, 25800)).toBe(0);
    expect(spotLineAfter(strikes, 26099.9)).toBe(2);
    expect(spotLineAfter(strikes, 25700)).toBeNull();
    expect(spotLineAfter(strikes, 26500)).toBeNull();
    expect(spotLineAfter(strikes, null)).toBeNull();
  });

  it("shades calls below the price and puts above it", () => {
    expect(inTheMoney("ce", 25800, 25921)).toBe(true);
    expect(inTheMoney("ce", 26000, 25921)).toBe(false);
    expect(inTheMoney("pe", 26000, 25921)).toBe(true);
    expect(inTheMoney("pe", 25800, 25921)).toBe(false);
  });

  it("scales the OI bars to the biggest value on screen", () => {
    expect(maxOpenInterest([row(1, { oi: 5 }, { oi: 9 }), row(2, { oi: 20 }, { oi: 1 })])).toBe(20);
  });

  it("reads the straddle and ATM IV from the nearest strike only", () => {
    const atmRows = [row(25900, { ltp: 150, iv: 0.12 }, { ltp: 127.4, iv: 0.14 }), row(26000)];
    expect(straddleOf(atmRows, 25900)).toBeCloseTo(277.4);
    expect(atmIvOf(atmRows, 25900)).toBeCloseTo(0.13);
    expect(straddleOf([row(25900, { ltp: null })], 25900)).toBeNull();
    expect(atmIvOf([row(25900, { iv_source: "expiry_fallback" }, { iv: null })], 25900)).toBeNull();
  });
});

describe("time to expiry", () => {
  const now = new Date("2026-12-14T06:00:00Z"); // 11:30 IST on Monday 14 Dec
  it("counts days and the time to the 15:30 close", () => {
    expect(daysLeft("2026-12-17", now)).toBe(3);
    expect(daysLeft("2026-12-14", now)).toBe(0);
    expect(timeToExpiry(msToExpiry("2026-12-14", now))).toBe("4h 0m");
    expect(timeToExpiry(msToExpiry("2026-12-17", now))).toBe("3d 4h");
    expect(timeToExpiry(msToExpiry("2026-12-11", now))).toBe("Expired");
  });
});

describe("default strike window", () => {
  it("is the largest that fits the panel, never below 10 or above 40", () => {
    expect(fitWindow(null)).toBe(10);
    expect(fitWindow(500)).toBe(10);
    // 900 px panel: (900 - 130) / 25.5 = 30 rows, so 29 rows is ±14.
    expect(fitWindow(900)).toBe(14);
    expect(fitWindow(5000)).toBe(40);
  });
});

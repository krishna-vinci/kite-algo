import { describe, expect, it } from "vitest";

import { hedgeLegs, legsFromPreview, moveStrike, repriceLegs, shiftLegs, stepStrike, strikeStep, strikesOf, widenLegs } from "@/features/options/lib/builder-legs";
import { EMPTY_EXITS, draftFromDefaults, levelFromSpot, pctInr, readExits, ruleFor, visibleExits } from "@/features/options/lib/exits";
import type { PayoffLeg } from "@/features/options/lib/payoff";
import { detectStructure, structureList, stepperSupport } from "@/features/options/lib/structures";
import { buildParams, launchName, premiumNeeded, suggestedMoney, tileParams, tradeProblem } from "@/features/options/lib/trade";
import { indexLevelLabels, marginView, popPercent, rewardRisk } from "@/features/options/lib/summary";
import type { OptionChain } from "@/lib/options/types";

const STRIKES = [25400, 25500, 25600, 25700, 25800, 25900, 26000, 26100, 26200, 26300, 26400];
const at = () => STRIKES;
let n = 0;
const leg = (type: "CE" | "PE", side: "BUY" | "SELL", strike: number, over: Partial<PayoffLeg> = {}): PayoffLeg => ({
  id: `l${(n += 1)}`, optionType: type, side, strike, premium: 100, lots: 1, lotSize: 75, expiry: "2026-12-17", ...over,
});
const condor = () => [leg("CE", "SELL", 26000), leg("CE", "BUY", 26200), leg("PE", "SELL", 25800), leg("PE", "BUY", 25600)];

describe("naming a trade from its legs", () => {
  it("recognises every ready-made structure", () => {
    expect(detectStructure(condor()).structure).toBe("iron_condor");
    expect(detectStructure([leg("CE", "BUY", 25900), leg("CE", "SELL", 26100)]).structure).toBe("bull_call_spread");
    expect(detectStructure([leg("PE", "BUY", 25900), leg("PE", "SELL", 25700)]).structure).toBe("bear_put_spread");
    expect(detectStructure([leg("CE", "BUY", 25900)]).structure).toBe("buy_call");
    expect(detectStructure([leg("PE", "BUY", 25900)]).structure).toBe("buy_put");
    expect(detectStructure([leg("CE", "BUY", 25900), leg("PE", "BUY", 25900)]).structure).toBe("long_straddle");
    expect(detectStructure([leg("CE", "BUY", 26100), leg("PE", "BUY", 25700)]).structure).toBe("long_strangle");
    expect(detectStructure([leg("CE", "SELL", 25900), leg("PE", "SELL", 25900)]).structure).toBe("short_straddle");
    expect(detectStructure([leg("CE", "SELL", 26100), leg("PE", "SELL", 25700)]).structure).toBe("short_strangle");
  });

  it("calls anything else custom", () => {
    expect(detectStructure([]).structure).toBeNull();
    expect(detectStructure([leg("CE", "SELL", 25900)]).structure).toBeNull();
    expect(detectStructure([...condor(), leg("CE", "BUY", 26300)]).structure).toBeNull();
    expect(detectStructure([leg("CE", "BUY", 25900), leg("CE", "SELL", 26100, { lots: 2 })]).structure).toBeNull();
    expect(detectStructure([leg("CE", "BUY", 25900), leg("CE", "SELL", 26100, { expiry: "2026-12-24" })]).structure).toBeNull();
    expect(detectStructure([leg("CE", "BUY", 26100), leg("CE", "SELL", 25900)]).structure).toBeNull();
  });

  it("lists the server's structures in tabs, with unknown names under Others", () => {
    const list = structureList(["iron_condor", "buy_call", "bear_put_spread", "long_straddle", "calendar_spread"]);
    expect(list.map((s) => [s.id, s.tab])).toEqual([["iron_condor", "neutral"], ["buy_call", "bullish"], ["bear_put_spread", "bearish"], ["long_straddle", "others"], ["calendar_spread", "others"]]);
    expect(list[0].family).toBe("neutral");
    expect(structureList(undefined).length).toBeGreaterThanOrEqual(9);
  });

  it("offers the steppers that fit", () => {
    expect(stepperSupport("iron_condor")).toEqual({ shift: true, width: true, hedge: true });
    expect(stepperSupport("bull_call_spread")).toEqual({ shift: true, width: true, hedge: false });
    expect(stepperSupport("buy_call")).toEqual({ shift: true, width: false, hedge: false });
    expect(stepperSupport(null)).toEqual({ shift: true, width: false, hedge: false });
  });
});

describe("steppers", () => {
  const strikesOfLegs = (legs: PayoffLeg[]) => legs.map((l) => `${l.optionType}${l.side[0]}${l.strike}`).sort();

  it("Shift moves every strike by one strike", () => {
    expect(strikesOfLegs(shiftLegs(condor(), 1, at)!)).toEqual(["CEB26300", "CES26100", "PEB25700", "PES25900"]);
    expect(strikesOfLegs(shiftLegs(condor(), -1, at)!)).toEqual(["CEB26100", "CES25900", "PEB25500", "PES25700"]);
  });

  it("Width moves the short strikes apart and keeps each wing's distance", () => {
    const wide = widenLegs(condor(), 1, at)!;
    expect(strikesOfLegs(wide)).toEqual(["CEB26300", "CES26100", "PEB25500", "PES25700"]);
    const wider = [leg("CE", "SELL", 26100), leg("CE", "BUY", 26300), leg("PE", "SELL", 25700), leg("PE", "BUY", 25500)];
    const narrow = widenLegs(wider, -1, at)!;
    expect(strikesOfLegs(narrow)).toEqual(["CEB26200", "CES26000", "PEB25600", "PES25800"]);
    expect(detectStructure(narrow).structure).toBe("iron_condor");
  });

  it("Hedge moves only the wings", () => {
    expect(strikesOfLegs(hedgeLegs(condor(), 1, at)!)).toEqual(["CEB26300", "CES26000", "PEB25500", "PES25800"]);
    expect(strikesOfLegs(hedgeLegs(condor(), -1, at)!)).toEqual(["CEB26100", "CES26000", "PEB25700", "PES25800"]);
    expect(hedgeLegs([leg("CE", "BUY", 25900), leg("CE", "SELL", 26100)], 1, at)).toBeNull();
  });

  it("refuses a step that leaves the chain or breaks the trade", () => {
    expect(shiftLegs([leg("CE", "BUY", 26400)], 1, at)).toBeNull();
    // Short strikes cannot cross.
    const tight = [leg("CE", "SELL", 25900), leg("CE", "BUY", 26000), leg("PE", "SELL", 25800), leg("PE", "BUY", 25700)];
    expect(widenLegs(tight, -1, at)).toBeNull();
    expect(widenLegs(condor(), -1, at)).toBeNull();
  });

  it("Width on a spread moves the far leg; Width on a straddle makes it a strangle", () => {
    const bull = [leg("CE", "BUY", 25900), leg("CE", "SELL", 26100)];
    expect(widenLegs(bull, 1, at)!.find((l) => l.side === "SELL")!.strike).toBe(26200);
    const straddle = [leg("CE", "SELL", 25900), leg("PE", "SELL", 25900)];
    expect(detectStructure(widenLegs(straddle, 1, at)!).structure).toBe("short_strangle");
  });

  it("moves one leg's strike, and counts strikes and their gap", () => {
    const [first, ...rest] = condor();
    expect(moveStrike([first, ...rest], first.id, 1, at)![0].strike).toBe(26100);
    expect(stepStrike(STRIKES, 25900, -2)).toBe(25700);
    expect(stepStrike(STRIKES, 25900, 10)).toBeNull();
    expect(stepStrike(STRIKES, 25950, 1)).toBeNull();
    expect(stepStrike([], 25900, 2, 50)).toBe(26000);
    expect(strikeStep(STRIKES)).toBe(100);
    expect(strikeStep([])).toBe(50);
  });
});

describe("legs from the server and the chain", () => {
  it("turns a preview into legs with lots from the quantity", () => {
    const legs = legsFromPreview(
      { expiry: "2026-12-17", legs: [{ symbol: "A", strike: 26000, option_type: "CE", side: "SELL", quantity: 150, price: 90 }] },
      () => 75,
    );
    expect(legs[0]).toMatchObject({ strike: 26000, optionType: "CE", side: "SELL", lots: 2, lotSize: 75, premium: 90, expiry: "2026-12-17" });
  });

  it("prices each leg from its own expiry's chain and flags a missing contract", () => {
    const contract = (ltp: number) => ({ token: 1, tsym: "X", lot_size: 65, ltp, iv: 0.15, oi: 1, delta: 0.4, gamma: 0.001, theta: -1, vega: 2, rho: null, updated_at: null });
    const chain = (rows: number[]): OptionChain => ({ underlying: "NIFTY", expiry: "2026-12-17", spot_ltp: 25900, atm_strike: 25900, strikes: rows, chain: rows.map((strike) => ({ strike, ce: contract(strike / 100), pe: contract(strike / 200) })), updated_at: null });
    const legs = [leg("CE", "BUY", 26000), leg("PE", "SELL", 26500)];
    const { legs: priced, missing } = repriceLegs(legs, new Map([["2026-12-17", chain([25900, 26000])]]));
    expect(priced[0]).toMatchObject({ premium: 260, lotSize: 65, iv: 0.15 });
    expect(priced[1].premium).toBe(100);
    expect([...missing]).toEqual([legs[1].id]);
    expect(strikesOf(chain([26000, 25900]))).toEqual([25900, 26000]);
  });
});

describe("exit rules", () => {
  const defaults = { index_lower: 25650, index_upper: 26150, premium_stop_pct: 100, premium_target_pct: 50, trailing_pct: { activate_pct: 30, giveback_pct: 15 }, time_exit: "15:15", max_loss_inr: null };
  const OFF = { index_lower: null, index_upper: null, premium_stop_pct: null, premium_target_pct: null, trailing_pct: null, time_exit: null, max_loss_inr: null };

  it("fills the form from the server's defaults, with the time exit on at 15:15 unless the server says null", () => {
    expect(draftFromDefaults(defaults)).toMatchObject({ indexLower: "25650", indexUpper: "26150", premiumStop: "100", premiumTarget: "50", trailing: true, trailStart: "30", trailGiveback: "15", timeExit: true, timeAt: "15:15", maxLoss: "" });
    expect(draftFromDefaults(undefined)).toEqual(EMPTY_EXITS);
    expect(EMPTY_EXITS).toMatchObject({ timeExit: true, timeAt: "15:15" });
    expect(draftFromDefaults({ time_exit: null })).toMatchObject({ timeExit: false, timeAt: "15:15" });
    expect(draftFromDefaults({ time_exit: "14:30", max_loss_inr: 5000 })).toMatchObject({ timeExit: true, timeAt: "14:30", maxLoss: "5000" });
  });

  it("shows index inputs for every family but long vol", () => {
    expect(visibleExits("neutral")).toEqual({ index: true });
    expect(visibleExits("directional")).toEqual({ index: true });
    expect(visibleExits("long_vol")).toEqual({ index: false });
  });

  it("turns the form into the percent exits, and sends no old rupee or points fields", () => {
    const read = readExits(draftFromDefaults(defaults), "neutral", 25900);
    expect(read).toEqual({
      exits: { index_lower: 25650, index_upper: 26150, premium_stop_pct: 100, premium_target_pct: 50, trailing_pct: { activate_pct: 30, giveback_pct: 15 }, time_exit: "15:15", max_loss_inr: null },
    });
    const sent = "exits" in read ? Object.keys(read.exits) : [];
    expect(sent).not.toContain("mtm_stop_inr");
    expect(sent).not.toContain("premium_stop_pts");
    expect(JSON.stringify(read)).not.toContain("trail_by_inr");
  });

  it("sends null for the time exit when off, null trailing when off and null max loss when empty", () => {
    const base = draftFromDefaults(defaults);
    expect(readExits({ ...base, timeExit: false, trailing: false }, "neutral", 25900)).toEqual({ exits: { ...OFF, index_lower: 25650, index_upper: 26150, premium_stop_pct: 100, premium_target_pct: 50 } });
    expect(readExits({ ...base, maxLoss: "6000" }, "neutral", 25900)).toMatchObject({ exits: { max_loss_inr: 6000 } });
    expect(readExits({ ...base, maxLoss: "  " }, "neutral", 25900)).toMatchObject({ exits: { max_loss_inr: null } });
  });

  it("sends no index levels for long vol", () => {
    const read = readExits({ ...draftFromDefaults(defaults), indexLower: "1", indexUpper: "2" }, "long_vol", 25900);
    expect(read).toMatchObject({ exits: { index_lower: null, index_upper: null, premium_stop_pct: 100 } });
  });

  it("names the first thing to correct", () => {
    const base = draftFromDefaults(defaults);
    expect(readExits({ ...base, premiumStop: "-5" }, "neutral", 25900)).toHaveProperty("problem");
    expect(readExits({ ...base, premiumStop: "150" }, "directional", 25900)).toHaveProperty("problem");
    expect(readExits({ ...base, premiumStop: "150" }, "neutral", 25900)).toHaveProperty("exits");
    expect(readExits({ ...base, premiumTarget: "120" }, "neutral", 25900)).toHaveProperty("problem");
    expect(readExits({ ...base, indexLower: "26200" }, "neutral", 25900)).toHaveProperty("problem");
    expect(readExits({ ...base, indexUpper: "25800" }, "neutral", 25900)).toHaveProperty("problem");
    expect(readExits({ ...base, indexLower: "abc" }, "neutral", 25900)).toHaveProperty("problem");
    expect(readExits({ ...base, trailStart: "", trailGiveback: "10" }, "neutral", 25900)).toHaveProperty("problem");
    expect(readExits({ ...base, timeAt: "25:99" }, "neutral", 25900)).toHaveProperty("problem");
    expect(readExits({ ...base, maxLoss: "-1" }, "neutral", 25900)).toHaveProperty("problem");
  });

  it("works out a percent of the premium in rupees, and a level into distance", () => {
    expect(pctInr("50", 9000)).toBe(4500);
    expect(pctInr("50", null)).toBeNull();
    expect(pctInr("", 9000)).toBeNull();
    const d = levelFromSpot("25650", 25900)!;
    expect(d.pts).toBe(-250);
    expect(d.pct).toBeCloseTo(-0.965, 2);
    expect(levelFromSpot("", 25900)).toBeNull();
  });

  it("finds the server rule that belongs to an input", () => {
    const rules = [
      { key: "neutral-lower-emergency", label: "a", threshold: 1, distance_now: 250 },
      { key: "x-1", label: "b", threshold: 100, unit: "pct", role: "hard_stop", distance_now: 40 },
      { key: "x-2", label: "c", threshold: 50, unit: "pct", role: "profit_target", distance_now: 30 },
      { key: "x-3", label: "d", threshold: 915, unit: "time", distance_now: 90 },
    ];
    expect(ruleFor(rules, "index_lower")?.distance_now).toBe(250);
    expect(ruleFor(rules, "premium_stop")?.distance_now).toBe(40);
    expect(ruleFor(rules, "premium_target")?.distance_now).toBe(30);
    expect(ruleFor(rules, "time_exit")?.distance_now).toBe(90);
    expect(ruleFor(rules, "index_upper")).toBeUndefined();
    expect(ruleFor(undefined, "trailing")).toBeUndefined();
  });
});

describe("summary figures", () => {
  it("reads the profit chance as a percent from the server's fraction", () => {
    expect(popPercent(0.62)).toBeCloseTo(62);
    expect(popPercent(0.9895)).toBeCloseTo(98.95);
    expect(popPercent(1)).toBe(100);
    expect(popPercent(null)).toBeNull();
  });
  it("works out reward to risk, and margin against what is available", () => {
    expect(rewardRisk(3000, -6000)).toBe(0.5);
    expect(rewardRisk(null, -6000)).toBeNull();
    expect(rewardRisk(3000, 0)).toBeNull();
    expect(marginView({ required_inr: 120000, available_inr: 100000 })).toEqual({ required: 120000, available: 100000, short: true, shortBy: 20000 });
    expect(marginView({ required_inr: 80000, available_inr: 100000 })!.short).toBe(false);
    expect(marginView({ required_inr: 80000, available_inr: null })!.short).toBe(false);
    expect(marginView(null)).toBeNull();
  });
  it("names the index levels by family", () => {
    expect(indexLevelLabels("neutral", "neutral")).toEqual({ lower: "Range lower", upper: "Range upper" });
    expect(indexLevelLabels("directional", "bullish")).toEqual({ lower: "Index stop (against the view)", upper: "Index target (with the view)" });
    expect(indexLevelLabels("directional", "bearish").upper).toMatch(/against/);
  });
});

describe("what a tile and a launch send", () => {
  it("asks for the default distance and wing of each tile", () => {
    expect(tileParams("iron_condor", "NIFTY", "nearest", 1)).toEqual({ structure: "iron_condor", underlying: "NIFTY", expiry: "nearest", lots: 1, distance_strikes: 4, wing_width: 2 });
    expect(tileParams("short_straddle", "NIFTY", "2026-12-17", 2)).toEqual({ structure: "short_straddle", underlying: "NIFTY", expiry: "2026-12-17", lots: 2 });
  });
  it("sends the legs as they are, the exits and the tag", () => {
    const params = buildParams({ structure: "iron_condor", underlying: "NIFTY", legs: condor(), fallbackExpiry: "2026-12-24", exits: { premium_stop_pct: 40 }, tag: "plan" });
    expect(params).toMatchObject({ structure: "iron_condor", expiry: "2026-12-17", lots: 1, tag: "plan", exits: { premium_stop_pct: 40 } });
    expect(params.legs).toHaveLength(4);
    expect(params.legs![0]).toEqual({ option_type: "CE", strike: 26000, side: "SELL", lots: 1, expiry: "2026-12-17" });
  });
});

describe("when Trade can be pressed", () => {
  const offer = { execution_modes: ["paper", "live"], live_lanes: ["options"], account_scopes: ["kite:XJJ446"] };
  const ok = { money: "paper" as const, structure: "iron_condor", tag: "plan" as const, legs: condor(), exitsProblem: null, previewReady: true, amount: 200000, options: offer, practiceScope: "kite:paper" };

  it("is open when everything is in place", () => {
    expect(tradeProblem(ok)).toBeNull();
    expect(tradeProblem({ ...ok, money: "live" })).toBeNull();
  });
  it("needs legs, a known structure and valid exits", () => {
    expect(tradeProblem({ ...ok, legs: [] })).toMatch(/Pick a strategy/);
    expect(tradeProblem({ ...ok, structure: null })).toMatch(/Custom/);
    expect(tradeProblem({ ...ok, exitsProblem: "MTM stop must be more than zero." })).toMatch(/MTM stop/);
  });
  it("needs the plan or intuition tag", () => {
    expect(tradeProblem({ ...ok, tag: null })).toMatch(/Plan or Intuition/);
  });
  it("takes real money only for one lot of a hedged structure the server allows", () => {
    expect(tradeProblem({ ...ok, money: "live", structure: "short_strangle" })).toMatch(/hedged/);
    expect(tradeProblem({ ...ok, money: "live", legs: condor().map((l) => ({ ...l, lots: 2 })) })).toMatch(/1 lot/);
    expect(tradeProblem({ ...ok, money: "live", options: { ...offer, live_lanes: [] } })).toMatch(/not open/);
    expect(tradeProblem({ ...ok, money: "live", options: undefined })).toMatch(/Checking/);
  });
  it("needs the practice account, the money and a preview", () => {
    expect(tradeProblem({ ...ok, practiceScope: undefined })).toMatch(/practice account/);
    expect(tradeProblem({ ...ok, amount: 0 })).toMatch(/money/);
    expect(tradeProblem({ ...ok, previewReady: false })).toMatch(/preview/);
  });
});

describe("a name for every launch", () => {
  const spread = [leg("CE", "BUY", 25900), leg("CE", "SELL", 26000)];
  it("carries the strikes, the expiry and the IST time", () => {
    expect(launchName("NIFTY", "Bull call spread", spread, "2026-12-22", new Date("2026-12-15T04:15:00Z"))).toBe("NIFTY bull call spread 25900/26000, 2026-12-22, 09:45");
    expect(launchName("NIFTY", "Iron condor", condor(), "2026-12-17", new Date("2026-12-15T10:05:00Z"))).toBe("NIFTY iron condor 25600/25800/26000/26200, 2026-12-17, 15:35");
  });
  it("differs for a second trade on the same expiry", () => {
    const a = launchName("NIFTY", "Bull call spread", spread, "2026-12-22", new Date("2026-12-15T04:15:00Z"));
    const b = launchName("NIFTY", "Bull call spread", [leg("CE", "BUY", 26000), leg("CE", "SELL", 26100)], "2026-12-22", new Date("2026-12-15T04:15:00Z"));
    const c = launchName("NIFTY", "Bull call spread", spread, "2026-12-22", new Date("2026-12-15T04:16:00Z"));
    expect(new Set([a, b, c]).size).toBe(3);
  });
});

describe("the money a trade needs", () => {
  const live = [leg("CE", "BUY", 25900, { premium: 238.8, lotSize: 65 }), leg("CE", "SELL", 26000, { premium: 187.95, lotSize: 65 })];
  it("is the premium of every leg, bought and sold alike, times lot size and lots", () => {
    expect(premiumNeeded(live)).toBeCloseTo(27738.75, 2);
    expect(premiumNeeded([{ ...live[0], lots: 2 }])).toBeCloseTo(238.8 * 65 * 2, 2);
    expect(premiumNeeded([])).toBeNull();
  });
  it("starts real money at that plus 10%, rounded up to the next 1,000", () => {
    expect(suggestedMoney(27738.75)).toBe(31000);
    expect(suggestedMoney(10000)).toBe(11000);
    expect(suggestedMoney(9090)).toBe(10000);
  });
  it("refuses an amount below it, for practice and real money alike", () => {
    const gate = { money: "paper" as const, structure: "bull_call_spread", tag: "plan" as const, legs: [leg("CE", "BUY", 25900), leg("CE", "SELL", 26000)], exitsProblem: null, previewReady: true, options: { execution_modes: ["paper", "live"], live_lanes: ["options"], account_scopes: ["kite:XJJ446"] }, practiceScope: "kite:paper", need: 27738.75 };
    expect(tradeProblem({ ...gate, amount: 10000 })).toBe("Give it at least ₹27,739.");
    expect(tradeProblem({ ...gate, money: "live", amount: 27738 })).toBe("Give it at least ₹27,739.");
    expect(tradeProblem({ ...gate, amount: 27739 })).toBeNull();
    expect(tradeProblem({ ...gate, amount: 0 })).toBe("Enter the money to give it.");
  });
});

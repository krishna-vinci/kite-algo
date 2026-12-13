import { describe, expect, it } from "vitest";

import {
  DEFAULT_WINDOWS,
  buildBell,
  dailySigma,
  fatTailText,
  impliedDailySigma,
  levelsFor,
  parseCustomDays,
  windowLevels,
} from "@/features/market/lib/sigma";
import type { VolatilityData } from "@/features/market/types";

const levels = (p: number, s: number) => levelsFor(p, s);

function vol(overrides: Partial<VolatilityData> = {}): VolatilityData {
  const sigma5 = 0.0045 * Math.sqrt(5);
  return {
    symbol: "NIFTY 50",
    mode: "hist",
    lookback_years: 5,
    price: 24800,
    daily_std: 0.0048,
    today_return: 0.004,
    today_z_score: 0.83,
    sessions: 1200,
    windows: [{ window: 5, fixed: { method: "m", sigma: sigma5, levels: levels(24800, sigma5) }, recent: { method: "m", sigma: null, levels: null } }],
    histogram: { bin_centers: [-1, 0, 1], density: [0.2, 0.6, 0.2], bin_width: 1, unit: "percent" },
    normal_fit: { mean: 0.03, std: 0.5, pdf: [0.1, 0.7, 0.1] },
    fluctuation: { days: 1200, within_1pct_share: 0.72, within_2pct_share: 0.95, beyond_3sigma_share: 0.011, beyond_3sigma_normal_share: 0.0027 },
    ...overrides,
  };
}

describe("sigma levels", () => {
  it("builds levels the way the backend does", () => {
    const l = levelsFor(1000, 0.01);
    expect(l["1sd"].upper).toBeCloseTo(1000 * Math.exp(0.01), 6);
    expect(l["2sd"].lower_points).toBeCloseTo(1000 * Math.exp(-0.02) - 1000, 6);
  });

  it("derives one session from the smallest window", () => {
    expect(dailySigma(vol())).toBeCloseTo(0.0045, 8);
    const one = windowLevels(vol(), 1)!;
    expect(one.levels["1sd"].upper).toBeCloseTo(24800 * Math.exp(0.0045), 4);
    expect(windowLevels(vol(), 5)!.sigma).toBeCloseTo(0.0045 * Math.sqrt(5), 8);
    expect(windowLevels(vol(), 22)).toBeNull();
    const year = vol({ windows: [...vol().windows, { window: 252, fixed: { method: "m", sigma: 0.07, levels: levels(24800, 0.07) }, recent: { method: "m", sigma: null, levels: null } }] });
    expect(windowLevels(year, 252)!.sigma).toBe(0.07);
    expect(DEFAULT_WINDOWS).toContain(252);
  });
});

describe("bell", () => {
  it("puts today's move on the curve with its z-score", () => {
    const bell = buildBell(vol(), "hist")!;
    expect(bell.todayRaw).toBeCloseTo(0.4, 6);
    expect(bell.z).toBe(0.83);
    expect(bell.min).toBeLessThan(bell.mean);
    expect(bell.max).toBeGreaterThan(bell.mean);
    expect(bell.curve).toHaveLength(81);
    expect(bell.yMax).toBeGreaterThan(0.6);
  });

  it("uses the implied move in IV mode and refuses without implied data", () => {
    expect(buildBell(vol(), "iv")).toBeNull();
    const withIv = vol({ implied: { expiry: "2026-12-16", days_to_expiry: 2, atm_iv: 0.12, iv_source: "option_chain", sigma_expiry: 0.009, levels: levels(24800, 0.009) } });
    const daily = impliedDailySigma(withIv)!;
    expect(daily).toBeCloseTo(0.12 / Math.sqrt(365), 8);
    const bell = buildBell(withIv, "iv")!;
    expect(bell.std).toBeCloseTo(daily * 100, 8);
    expect(bell.z).toBeCloseTo(0.004 / daily, 6);
  });

  it("keeps a far-out move inside the drawn range", () => {
    const bell = buildBell(vol({ today_return: 0.2 }), "hist")!;
    expect(bell.today).toBeLessThanOrEqual(bell.max);
  });
});

describe("custom window and fat tails", () => {
  it("validates days with a message", () => {
    expect(parseCustomDays("30")).toEqual({ days: 30 });
    expect(parseCustomDays("1")).toHaveProperty("error");
    expect(parseCustomDays("900")).toHaveProperty("error");
    expect(parseCustomDays("ten")).toHaveProperty("error");
  });

  it("writes the fat-tail line", () => {
    expect(fatTailText(vol().fluctuation)).toBe("72% of days within ±1% · 3σ days 1.1% (normal 0.3%)");
  });
});

import type { SigmaLevels, VolatilityData } from "@/features/market/types";

/** Windows the page asks for: 1W, 1M and 1Y (the 1-day level is derived from them). */
export const DEFAULT_WINDOWS = [5, 22, 252];

export type SigmaMode = "hist" | "iv";

/** price * exp(±k·sigma), the same rule as backend/market/volatility.py `_levels`. */
export function levelsFor(price: number, sigma: number): SigmaLevels {
  const one = (k: 1 | 2 | 3) => {
    const lower = price * Math.exp(-k * sigma);
    const upper = price * Math.exp(k * sigma);
    return { lower, upper, lower_points: lower - price, upper_points: upper - price };
  };
  return { "1sd": one(1), "2sd": one(2), "3sd": one(3) };
}

/** One-session sigma (log-return units), from the "fixed" method of the smallest window. */
export function dailySigma(vol: Pick<VolatilityData, "windows" | "daily_std">): number {
  const first = vol.windows[0];
  return first ? first.fixed.sigma / Math.sqrt(first.window) : vol.daily_std;
}

export type WindowLevels = { days: number; sigma: number; levels: SigmaLevels; method: string };

/**
 * Levels for a horizon in sessions. The backend does not accept a 1-day window, so 1 session
 * is scaled down from the fixed sigma of the smallest window; other windows come as returned.
 */
export function windowLevels(vol: VolatilityData, days: number): WindowLevels | null {
  if (days === 1) {
    const sigma = dailySigma(vol);
    return { days, sigma, levels: levelsFor(vol.price, sigma), method: "daily std * sqrt(1)" };
  }
  const match = vol.windows.find((w) => w.window === days);
  return match ? { days, sigma: match.fixed.sigma, levels: match.fixed.levels, method: match.fixed.method } : null;
}

/** One-session sigma implied by the ATM IV (decimal annual IV, 365-day year). */
export function impliedDailySigma(vol: Pick<VolatilityData, "implied">): number | null {
  return vol.implied ? vol.implied.atm_iv / Math.sqrt(365) : null;
}

export type BellModel = {
  min: number;
  max: number;
  yMax: number;
  bars: { x0: number; x1: number; d: number }[];
  curve: { x: number; y: number }[];
  mean: number;
  /** Std of the curve, in percent. */
  std: number;
  /** Today's move in percent, clamped inside the domain. */
  today: number;
  todayRaw: number;
  z: number | null;
};

function pdf(x: number, mean: number, std: number): number {
  return Math.exp(-0.5 * ((x - mean) / std) ** 2) / (std * Math.sqrt(2 * Math.PI));
}

/** Geometry for the histogram and normal curve in percent units; null when the data cannot draw one. */
export function buildBell(vol: VolatilityData, mode: SigmaMode): BellModel | null {
  const ivStd = mode === "iv" ? impliedDailySigma(vol) : null;
  if (mode === "iv" && ivStd == null) return null;
  const std = ivStd != null ? ivStd * 100 : vol.normal_fit.std;
  const mean = ivStd != null ? 0 : vol.normal_fit.mean;
  if (!(std > 0)) return null;

  const { bin_centers: centers, density, bin_width: width } = vol.histogram;
  const todayRaw = vol.today_return * 100;
  const half = Math.max(4 * std, Math.abs(todayRaw - mean) * 1.1);
  const min = mean - half;
  const max = mean + half;

  const bars = centers
    .map((center, i) => ({ x0: center - width / 2, x1: center + width / 2, d: density[i] ?? 0 }))
    .filter((bar) => bar.x1 > min && bar.x0 < max);
  const steps = 80;
  const curve = Array.from({ length: steps + 1 }, (_, i) => {
    const x = min + ((max - min) * i) / steps;
    return { x, y: pdf(x, mean, std) };
  });
  const yMax = Math.max(...bars.map((b) => b.d), ...curve.map((p) => p.y)) * 1.08;
  const z = ivStd != null ? todayRaw / 100 / ivStd : vol.today_z_score;
  return {
    min,
    max,
    yMax,
    bars,
    curve,
    mean,
    std,
    today: Math.min(max, Math.max(min, todayRaw)),
    todayRaw,
    z,
  };
}

/** Share of days inside / outside a threshold, as a sentence for the fat-tail line. */
export function fatTailText(f: VolatilityData["fluctuation"]): string {
  const within = Math.round(f.within_1pct_share * 100);
  const beyond = (f.beyond_3sigma_share * 100).toFixed(1);
  const normal = (f.beyond_3sigma_normal_share * 100).toFixed(1);
  return `${within}% of days within ±1% · 3σ days ${beyond}% (normal ${normal}%)`;
}

export const CUSTOM_MIN_DAYS = 2;
export const CUSTOM_MAX_DAYS = 504;

/** Parse the custom window field; returns the days or a message to show under the field. */
export function parseCustomDays(raw: string): { days: number } | { error: string } {
  const text = raw.trim();
  if (!/^\d+$/.test(text)) return { error: `Enter a whole number of days, ${CUSTOM_MIN_DAYS} to ${CUSTOM_MAX_DAYS}.` };
  const days = Number(text);
  if (days < CUSTOM_MIN_DAYS || days > CUSTOM_MAX_DAYS) {
    return { error: `Use ${CUSTOM_MIN_DAYS} to ${CUSTOM_MAX_DAYS} days.` };
  }
  return { days };
}

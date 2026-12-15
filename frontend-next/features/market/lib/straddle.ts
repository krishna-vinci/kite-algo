import { chartTime } from "@/features/market/lib/candles";
import type { Candle } from "@/features/market/types";

export type StraddlePoint = { time: number; ce: number; pe: number; straddle: number };

/** CE and PE closes joined on the bar time; a bar missing either side is left out. Oldest first. */
export function straddleSeries(ce: Candle[], pe: Candle[]): StraddlePoint[] {
  const puts = new Map<number, number>();
  for (const c of pe) if (c.c != null) puts.set(chartTime(c.t), c.c);
  const points: StraddlePoint[] = [];
  let last = -Infinity;
  for (const c of ce) {
    if (c.c == null) continue;
    const time = chartTime(c.t);
    const put = puts.get(time);
    if (put == null || !Number.isFinite(time) || time <= last) continue;
    last = time;
    points.push({ time, ce: c.c, pe: put, straddle: c.c + put });
  }
  return points;
}

/** The IST calendar day of a chart point (chart time is already shifted to IST). */
function dayOf(time: number): string {
  return new Date(time * 1000).toISOString().slice(0, 10);
}

/**
 * Change of the straddle today, in percent: from the first bar of the latest trading day in the data,
 * or, on daily bars, from the previous day's close (the second-to-last point).
 */
export function straddleChangePct(points: StraddlePoint[], daily = false): number | null {
  const last = points.at(-1);
  if (!last) return null;
  let base: StraddlePoint | undefined;
  if (daily) base = points.at(-2);
  else {
    const day = dayOf(last.time);
    base = points.find((p) => dayOf(p.time) === day);
  }
  if (!base || base.straddle === 0) return null;
  return ((last.straddle - base.straddle) / base.straddle) * 100;
}

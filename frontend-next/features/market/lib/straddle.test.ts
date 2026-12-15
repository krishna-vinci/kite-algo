import { describe, expect, it } from "vitest";

import { straddleChangePct, straddleSeries } from "@/features/market/lib/straddle";
import type { Candle } from "@/features/market/types";

const bar = (t: string, c: number | null): Candle => ({ t, o: c, h: c, l: c, c, v: 0 });

describe("straddleSeries", () => {
  it("adds CE and PE closes on the same bar and skips bars missing a side", () => {
    const ce = [bar("2026-12-15T09:15:00+05:30", 100), bar("2026-12-15T09:20:00+05:30", 110), bar("2026-12-15T09:25:00+05:30", null)];
    const pe = [bar("2026-12-15T09:15:00+05:30", 90), bar("2026-12-15T09:25:00+05:30", 70)];
    const points = straddleSeries(ce, pe);
    expect(points).toHaveLength(1);
    expect(points[0]).toMatchObject({ ce: 100, pe: 90, straddle: 190 });
  });

  it("measures the change from the first bar of the latest day", () => {
    const ce = [bar("2026-12-14T15:25:00+05:30", 300), bar("2026-12-15T09:15:00+05:30", 100), bar("2026-12-15T09:20:00+05:30", 80)];
    const pe = [bar("2026-12-14T15:25:00+05:30", 300), bar("2026-12-15T09:15:00+05:30", 100), bar("2026-12-15T09:20:00+05:30", 100)];
    expect(straddleChangePct(straddleSeries(ce, pe))).toBeCloseTo(-10);
    expect(straddleChangePct([])).toBeNull();
  });

  it("uses the previous close on daily bars", () => {
    const ce = [bar("2026-12-14T00:00:00+05:30", 100), bar("2026-12-15T00:00:00+05:30", 90)];
    const pe = [bar("2026-12-14T00:00:00+05:30", 100), bar("2026-12-15T00:00:00+05:30", 90)];
    expect(straddleChangePct(straddleSeries(ce, pe), true)).toBeCloseTo(-10);
  });
});

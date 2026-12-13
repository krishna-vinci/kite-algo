import { describe, expect, it } from "vitest";

import { contrastRatio, heatColor, type ThemeName } from "@/features/market/lib/heat-color";

describe("heat colour scale", () => {
  it("is neutral at zero and at no price, and caps at 3%", () => {
    expect(heatColor(0, "dark").background).toBe(heatColor(null, "dark").background);
    expect(heatColor(3, "dark").background).toBe(heatColor(9, "dark").background);
    expect(heatColor(-3, "light").background).toBe(heatColor(-12, "light").background);
  });

  it("gets stronger with the move and differs for up and down", () => {
    expect(heatColor(1, "dark").bg.c).toBeLessThan(heatColor(2.5, "dark").bg.c);
    expect(heatColor(2, "dark").background).not.toBe(heatColor(-2, "dark").background);
  });

  it("tints even small moves clearly, in both themes", () => {
    for (const theme of ["dark", "light"] as ThemeName[]) {
      const flat = heatColor(0, theme).bg;
      for (const pct of [0.2, -0.2]) {
        const tile = heatColor(pct, theme).bg;
        expect(tile.c - flat.c).toBeGreaterThan(0.04);
        expect(tile.h).toBe(heatColor(pct > 0 ? 1 : -1, theme).bg.h);
      }
    }
  });

  it.each<ThemeName>(["dark", "light"])("keeps label text at AA contrast across the %s scale", (theme) => {
    for (const pct of [-3, -2, -1, -0.3, 0, 0.3, 1, 2, 3]) {
      const heat = heatColor(pct, theme);
      expect(contrastRatio(heat.bg, heat.fg)).toBeGreaterThanOrEqual(4.5);
    }
  });
});

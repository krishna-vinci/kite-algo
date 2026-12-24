import type { ThemeName } from "@/features/market/lib/heat-color";
import { rgb, type Oklch } from "@/features/market/lib/oklch";

/** The chart library cannot read CSS variables or oklch(), so the same tokens are repeated here as rgb. */
type Tokens = {
  text: Oklch;
  muted: Oklch;
  grid: Oklch;
  border: Oklch;
  up: Oklch;
  down: Oklch;
  blue: Oklch;
  level: Oklch;
};

const TOKENS: Record<ThemeName, Tokens> = {
  dark: {
    text: { l: 0.945, c: 0.004, h: 200 },
    muted: { l: 0.735, c: 0.01, h: 200 },
    grid: { l: 0.25, c: 0.008, h: 200 },
    border: { l: 0.31, c: 0.009, h: 200 },
    up: { l: 0.78, c: 0.15, h: 160 },
    down: { l: 0.72, c: 0.16, h: 22 },
    blue: { l: 0.76, c: 0.11, h: 245 },
    level: { l: 0.735, c: 0.01, h: 200 },
  },
  light: {
    text: { l: 0.22, c: 0.012, h: 80 },
    muted: { l: 0.43, c: 0.014, h: 80 },
    grid: { l: 0.91, c: 0.01, h: 85 },
    border: { l: 0.86, c: 0.012, h: 85 },
    up: { l: 0.47, c: 0.13, h: 160 },
    down: { l: 0.49, c: 0.18, h: 25 },
    blue: { l: 0.47, c: 0.13, h: 250 },
    level: { l: 0.43, c: 0.014, h: 80 },
  },
};

export type ChartPalette = {
  text: string;
  muted: string;
  grid: string;
  border: string;
  up: string;
  down: string;
  upWick: string;
  downWick: string;
  sigma1: string;
  sigma2: string;
  level: string;
};

export function chartPalette(theme: ThemeName): ChartPalette {
  const t = TOKENS[theme];
  return {
    text: rgb(t.text),
    muted: rgb(t.muted),
    grid: rgb(t.grid),
    border: rgb(t.border),
    up: rgb(t.up),
    down: rgb(t.down),
    upWick: rgb(t.up, 0.8),
    downWick: rgb(t.down, 0.8),
    sigma1: rgb(t.blue, 0.9),
    sigma2: rgb(t.blue, 0.55),
    level: rgb(t.level),
  };
}

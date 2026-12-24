/** Treemap tile colours: a diverging scale, capped at ±3%, tuned for each theme. */

import { linearSrgb, type Oklch } from "@/features/market/lib/oklch";

export type ThemeName = "light" | "dark";

export const HEAT_CAP_PCT = 3;
/** Moves smaller than this are drawn as flat. */
const FLAT_PCT = 0.05;
const MIN_TINT = 0.4;

const SCALE: Record<ThemeName, { neutral: Oklch; up: Oklch; down: Oklch; text: Oklch; textDim: Oklch }> = {
  dark: {
    neutral: { l: 0.3, c: 0.012, h: 200 },
    up: { l: 0.5, c: 0.12, h: 160 },
    down: { l: 0.5, c: 0.15, h: 25 },
    text: { l: 0.97, c: 0.005, h: 200 },
    textDim: { l: 0.88, c: 0.008, h: 200 },
  },
  light: {
    neutral: { l: 0.9, c: 0.012, h: 85 },
    up: { l: 0.7, c: 0.13, h: 155 },
    down: { l: 0.7, c: 0.14, h: 25 },
    text: { l: 0.2, c: 0.012, h: 80 },
    textDim: { l: 0.28, c: 0.012, h: 80 },
  },
};

function mix(a: Oklch, b: Oklch, t: number): Oklch {
  return { l: a.l + (b.l - a.l) * t, c: a.c + (b.c - a.c) * t, h: t < 0.15 ? a.h : b.h };
}

function css({ l, c, h }: Oklch): string {
  return `oklch(${l.toFixed(3)} ${c.toFixed(3)} ${Math.round(h)})`;
}

export type Heat = { background: string; color: string; colorDim: string; bg: Oklch; fg: Oklch };

/** Colours for a % move; `null` (no price) gets the neutral tile. */
export function heatColor(changePct: number | null | undefined, theme: ThemeName, cap: number = HEAT_CAP_PCT): Heat {
  const scale = SCALE[theme];
  const pct = changePct == null || !Number.isFinite(changePct) ? 0 : changePct;
  // Any real move starts clearly tinted (a +0.2% tile must not look like the background), then grows to the cap.
  const t = Math.abs(pct) < FLAT_PCT ? 0 : MIN_TINT + (1 - MIN_TINT) * (Math.min(Math.abs(pct), cap) / cap);
  const bg = mix(scale.neutral, pct >= 0 ? scale.up : scale.down, t);
  return { background: css(bg), color: css(scale.text), colorDim: css(scale.textDim), bg, fg: scale.text };
}

/** WCAG relative luminance of an OKLCH colour (OKLab converts straight to linear sRGB). */
export function luminance(color: Oklch): number {
  const [r, g, b] = linearSrgb(color);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG contrast ratio between two colours. */
export function contrastRatio(a: Oklch, b: Oklch): number {
  const ya = luminance(a);
  const yb = luminance(b);
  return (Math.max(ya, yb) + 0.05) / (Math.min(ya, yb) + 0.05);
}

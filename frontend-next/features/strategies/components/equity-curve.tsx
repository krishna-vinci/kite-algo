import type { EquityPoint } from "@/lib/journal/v3";
import { rupees } from "@/lib/format";

const W = 520;
const H = 150;
const PAD_X = 8;
const TOP = 10;
const BOTTOM = 10;

/** Cumulative net result as a line from zero. A small drawing, no library: colours follow the theme. */
export function EquityCurve({ points, label }: Readonly<{ points: EquityPoint[]; label: string }>) {
  if (points.length === 0) {
    return <p className="py-6 text-center text-muted-foreground">No closed trades in this period.</p>;
  }
  const series = [{ equity: 0 }, ...points];
  const values = series.map((point) => point.equity);
  const max = Math.max(...values, 0);
  const min = Math.min(...values, 0);
  const span = max - min || 1;
  const x = (index: number) => PAD_X + (series.length === 1 ? 0 : (index / (series.length - 1)) * (W - 2 * PAD_X));
  const y = (value: number) => TOP + ((max - value) / span) * (H - TOP - BOTTOM);
  const line = series.map((point, index) => `${x(index).toFixed(1)},${y(point.equity).toFixed(1)}`).join(" ");
  const last = points[points.length - 1];
  return (
    <figure>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={`${label}. ${points.length} ${points.length === 1 ? "point" : "points"}, ending at ${rupees(last.equity)}. Lowest ${rupees(min)}, highest ${rupees(max)}.`}
        className="block h-auto w-full"
      >
        <line x1={PAD_X} x2={W - PAD_X} y1={y(0)} y2={y(0)} className="stroke-border" strokeDasharray="3 3" />
        <polyline points={line} className={last.equity >= 0 ? "fill-none stroke-gain" : "fill-none stroke-loss"} strokeWidth={2} strokeLinejoin="round" />
        {series.length <= 40
          ? series.map((point, index) => (
              <circle key={index} cx={x(index)} cy={y(point.equity)} r={2.5} className={point.equity >= 0 ? "fill-gain" : "fill-loss"} />
            ))
          : null}
      </svg>
      <figcaption className="mt-1 flex justify-between text-xs text-dim tabular-nums">
        <span>Start ₹0</span>
        <span>Now {rupees(last.equity)}</span>
      </figcaption>
    </figure>
  );
}

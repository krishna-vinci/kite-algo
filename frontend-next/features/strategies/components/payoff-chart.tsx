import type { Payoff } from "@/features/strategies/lib/payoff";
import { rupees } from "@/lib/format";

const W = 520;
const H = 186;
const PAD_X = 22;
const TOP = 12;
const BOTTOM = 38;

const grouped = (value: number) => Math.round(value).toLocaleString("en-IN");

/** A readable tick step for the index axis: the smallest of 50, 100, 200, 250, 500, 1000 that gives six ticks or fewer. */
function tickStep(span: number): number {
  return [50, 100, 200, 250, 500, 1000, 2000].find((step) => span / step <= 6) ?? 5000;
}

/**
 * Profit and loss at expiry across index levels. The shaded band is where the trade stays open:
 * exits fire outside it. The dashed line is the index now.
 */
export function PayoffChart({
  payoff,
  spot,
  lower,
  upper,
  name = "NIFTY",
}: Readonly<{ payoff: Payoff; spot: number | null; lower: number | null; upper: number | null; name?: string }>) {
  const { points, lo, hi } = payoff;
  const ys = points.map((point) => point.y);
  const max = Math.max(...ys, 0);
  const min = Math.min(...ys, 0);
  const span = max - min || 1;
  const x = (value: number) => PAD_X + ((value - lo) / (hi - lo)) * (W - 2 * PAD_X);
  const y = (value: number) => TOP + ((max - value) / span) * (H - TOP - BOTTOM);
  const zero = y(0);
  const line = points.map((point) => `${x(point.x).toFixed(1)},${y(point.y).toFixed(1)}`).join(" ");
  const step = tickStep(hi - lo);
  const ticks: number[] = [];
  for (let tick = Math.ceil(lo / step) * step; tick <= hi; tick += step) ticks.push(tick);

  // Profit and loss areas, each segment split where it crosses zero.
  const areas: { key: string; d: string; profit: boolean }[] = [];
  for (let i = 1; i < points.length; i += 1) {
    const a = points[i - 1];
    const b = points[i];
    const cuts = a.y * b.y < 0 ? [a, { x: a.x + ((0 - a.y) * (b.x - a.x)) / (b.y - a.y), y: 0 }, b] : [a, b];
    for (let j = 1; j < cuts.length; j += 1) {
      const p = cuts[j - 1];
      const q = cuts[j];
      const value = (p.y + q.y) / 2;
      if (value === 0) continue;
      areas.push({
        key: `${i}-${j}`,
        profit: value > 0,
        d: `M${x(p.x).toFixed(1)},${zero.toFixed(1)} L${x(p.x).toFixed(1)},${y(p.y).toFixed(1)} L${x(q.x).toFixed(1)},${y(q.y).toFixed(1)} L${x(q.x).toFixed(1)},${zero.toFixed(1)} Z`,
      });
    }
  }

  const summary = [
    payoff.breakevens.length > 0 ? `Break-even at ${payoff.breakevens.map(grouped).join(" and ")}.` : null,
    payoff.maxProfit != null ? `Most it can make ${rupees(payoff.maxProfit)}.` : "No fixed limit on the profit.",
    payoff.maxLoss != null ? `Most it can lose ${rupees(Math.abs(payoff.maxLoss))}.` : "No fixed limit on the loss.",
    spot != null ? `${name} is at ${grouped(spot)}.` : null,
    lower != null && upper != null ? `It exits outside ${grouped(lower)} to ${grouped(upper)}.` : null,
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <figure className="mt-3">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Payoff at expiry. ${summary}`} className="block h-auto w-full">
        {lower != null && upper != null ? (
          <rect
            x={x(lower)}
            y={TOP}
            width={Math.max(x(upper) - x(lower), 0)}
            height={H - TOP - BOTTOM}
            className="fill-[var(--blue-soft)] stroke-[var(--blue-border)]"
          />
        ) : null}
        {areas.map((area) => (
          <path key={area.key} d={area.d} className={area.profit ? "fill-[var(--green-soft)]" : "fill-[var(--red-soft)]"} />
        ))}
        <line x1={PAD_X} x2={W - PAD_X} y1={zero} y2={zero} className="stroke-border" />
        <polyline points={line} className="fill-none stroke-foreground" strokeWidth={1.6} />
        {spot != null ? (
          <>
            <line x1={x(spot)} x2={x(spot)} y1={TOP} y2={H - BOTTOM} className="stroke-blue" strokeWidth={1.5} strokeDasharray="3 3" />
            <text x={x(spot) + 4} y={H - BOTTOM - 4} className="fill-blue text-[10px] font-semibold">
              {name} {grouped(spot)}
            </text>
          </>
        ) : null}
        {payoff.maxProfit != null && payoff.maxProfit > 0 ? (
          <text x={W / 2} y={Math.max(y(payoff.maxProfit) - 4, 9)} textAnchor="middle" className="fill-dim text-[10px]">
            max profit {rupees(payoff.maxProfit)}
          </text>
        ) : null}
        {payoff.maxLoss != null && payoff.maxLoss < 0 ? (
          <text x={W / 2} y={Math.min(y(payoff.maxLoss) + 12, H - BOTTOM + 12)} textAnchor="middle" className="fill-dim text-[10px]">
            max loss {rupees(Math.abs(payoff.maxLoss))}
          </text>
        ) : null}
        {ticks.map((tick) => (
          <text key={tick} x={x(tick)} y={H - 6} textAnchor="middle" className="fill-dim text-[10px]">
            {grouped(tick)}
          </text>
        ))}
      </svg>
      <figcaption className="mt-1 text-xs text-dim">Payoff at expiry. The shaded band is where the trade stays open: exits fire outside it.</figcaption>
    </figure>
  );
}

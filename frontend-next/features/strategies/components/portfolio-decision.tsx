type PortfolioDecisionProps = {
  breadth: number; // 0–1, as recorded
  fraction: number; // 0–1, as recorded
  sessions: number;
  pullbackCount: number;
};

const MINIMUM = 0.4;
const isShare = (n: number) => Number.isFinite(n) && n >= 0 && n <= 1;
const isCount = (n: number) => Number.isInteger(n) && n >= 0;

function formatBreadth(n: number) {
  const text = `${(n * 100).toFixed(2)}%`;
  // Never let rounding make a failed check look like a pass.
  return n < MINIMUM && text === "40.00%" ? "Just under 40%" : text;
}

function explain(breadth: number, fraction: number, average: string) {
  if (!isShare(fraction)) return "No valid momentum target was recorded.";
  if (!isShare(breadth)) return "Breadth is unavailable, so the target is shown as recorded.";
  const passed = breadth >= MINIMUM;
  if (!passed && fraction === 0)
    return "Breadth was below the 40% minimum. This turns momentum off regardless of the index trend.";
  if (passed && fraction === 1)
    return `Breadth met the 40% minimum. The index closed above its ${average}, so the strategy targeted full momentum.`;
  if (passed && fraction === 0.5)
    return `Breadth met the minimum. The index closed at or below its ${average}, so the strategy targeted half momentum.`;
  return "The recorded target differs from the expected rule. Review the decision log.";
}

export function PortfolioDecision({ breadth, fraction, sessions, pullbackCount }: PortfolioDecisionProps) {
  const hasBreadth = isShare(breadth);
  const hasTarget = isShare(fraction);
  const breadthText = hasBreadth ? formatBreadth(breadth) : "Not available";
  const targetText = hasTarget ? `${Number((fraction * 100).toFixed(2))}% momentum` : "Not available";
  const average = isCount(sessions) && sessions > 0 ? `${sessions}-day average` : "moving average";
  const status = !hasBreadth ? "Not available" : breadth >= MINIMUM ? "Minimum met" : "Below minimum";
  const pullbackText = isCount(pullbackCount) ? `${pullbackCount} recorded. ` : "Count not available. ";

  return (
    <div className="min-w-0 space-y-3 p-4 text-sm leading-relaxed">
      <div>
        <p className="text-muted-foreground">Target at decision time</p>
        <p className="text-2xl font-semibold tabular-nums text-primary">{targetText}</p>
        <p className="mt-1 max-w-prose">{explain(breadth, fraction, average)}</p>
      </div>

      <div className="border-t border-border pt-3">
        <div className="flex flex-wrap items-baseline justify-between gap-x-4">
          <p className="font-medium">
            Market breadth <span className="tabular-nums">{breadthText}</span>
          </p>
          <p className="text-muted-foreground">{status}</p>
        </div>
        <div
          role="img"
          aria-label={`Market breadth: ${breadthText}. Minimum: 40%. ${status}.`}
          className="mt-3"
        >
          <div className="relative h-3 rounded-sm border border-border bg-muted">
            {hasBreadth && (
              <div className="h-full rounded-sm bg-primary" style={{ width: `${breadth * 100}%` }} />
            )}
            <div className="absolute -inset-y-1.5 left-[40%] w-0.5 -translate-x-1/2 bg-foreground" />
          </div>
          <div className="relative mt-2 flex justify-between text-xs tabular-nums text-muted-foreground">
            <span>0%</span>
            <span className="absolute left-[40%] -translate-x-1/2 whitespace-nowrap">40% minimum</span>
            <span>100%</span>
          </div>
        </div>
        <p className="mt-3 max-w-prose text-muted-foreground">
          Share of eligible NIFTY 500 stocks that closed above their own 200-day average.
        </p>
      </div>

      <dl className="grid gap-4 border-t border-border pt-3 sm:grid-cols-2">
        <div>
          <dt className="font-medium">Momentum</dt>
          <dd className="text-muted-foreground">Up to 15 affordable stocks, ranked by 252-session return.</dd>
        </div>
        <div>
          <dt className="font-medium">Pullbacks</dt>
          <dd className="text-muted-foreground">{fraction === 1 ? "Full momentum leaves no pullback budget." : `${pullbackText}Up to 5 slots use the remaining budget.`}</dd>
        </div>
      </dl>
      <p className="text-xs text-muted-foreground">Actual holdings can differ after whole-share rounding or partial fills.</p>
    </div>
  );
}

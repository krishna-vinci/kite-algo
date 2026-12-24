import { AnalysisTable } from "./analysis-table";
import type { Card } from "@/features/assistant/lib/api";

/** IST, e.g. "10:12 IST". Falls back to the raw text when the server sends something unparseable. */
export function istTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return `${date.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false })} IST`;
}

const safeUrl = (url?: string | null) => (url && /^https?:\/\//i.test(url) ? url : null);

/** What a folded table must still say: how old its data is, and that there are notes to read. */
const tableLine = ({ as_of, warnings: { length } }: Card) =>
  ["View table", as_of ? `as of ${istTime(as_of)}` : "data time unknown", length ? `${length} ${length === 1 ? "note" : "notes"}` : ""].filter(Boolean).join(" · ");

export function Evidence({ card, compact = false }: Readonly<{ card: Card; compact?: boolean }>) {
  return (
    <details className="rounded-md border bg-card text-[13px]" open={!compact && (card.rows.length <= 6 || card.warnings.length > 0)}>
      <summary className="cursor-pointer px-3 py-2 font-medium">{card.title}{card.table ? <span className="block text-xs font-normal text-muted-foreground">{tableLine(card)}</span> : null}</summary>
      {card.table ? <div className="p-2"><AnalysisTable {...card.table} /></div> : null}
      <dl className="divide-y border-t">
        {card.rows.map((row, i) => {
          const url = safeUrl(row.url);
          return (
            <div key={i} className="flex justify-between gap-3 px-3 py-1.5">
              <dt className="text-muted-foreground">{row.label}</dt>
              <dd className="min-w-0 text-right wrap-anywhere tabular-nums">
                {url ? (
                  <a href={url} target="_blank" rel="noopener noreferrer" className="underline underline-offset-2">
                    {row.value}
                  </a>
                ) : (
                  row.value
                )}
              </dd>
            </div>
          );
        })}
      </dl>
      {card.warnings.length ? (
        <ul className="border-t px-3 py-2 text-warn">
          {card.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      ) : null}
      <p className="border-t px-3 py-1.5 text-xs text-dim">
        {card.source} · as of {istTime(card.as_of)}
      </p>
    </details>
  );
}

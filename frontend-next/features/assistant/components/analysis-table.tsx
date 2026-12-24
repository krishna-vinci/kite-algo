'use client';

import { useState } from 'react';

type Cell = string | number | null;
type Props = { columns: string[]; rows: Cell[][] };

const VIEWS = { summary: 'Summary', movement: 'Movement', impact: 'Index impact', daily: 'Daily technicals', all: 'All columns' } as const;
type View = keyof typeof VIEWS;
const INTRADAY = ['Stock', 'Sector', 'Day %', 'Motion', 'Weight %', 'Est. points', 'Travel %'];

/** Column indexes for each view of an intraday result, or null for any other table. Metrics an older result lacks are skipped. */
function intradayViews(columns: string[]): Record<Exclude<View, 'all'>, number[]> | null {
  const matching = (name: RegExp) => columns.map((_, i) => i).filter(i => name.test(columns[i]));
  const windows = matching(/^\d+m %$/); // the first one is the primary window
  if (!windows.length || !INTRADAY.every(name => columns.includes(name))) return null;
  const at = (...names: string[]) => names.map(name => columns.indexOf(name)).filter(i => i >= 0);
  return {
    summary: [...at('Stock'), windows[0], ...at('Day %', 'Est. points', 'Motion')],
    movement: [...at('Stock', 'Net %'), ...windows, ...matching(/^Preceding \d+m %$/),
      ...at('Travel %', 'Prior travel %', 'Travel change pp', 'Efficiency %', 'Volatility %', 'Prior volatility %', 'Motion')],
    daily: [...at('Stock', 'Close'), ...matching(/^(?:EMA \d+|RSI \d+|EMA alignment|(?:Return %|Points) \(\d+\))$/)],
    impact: [...at('Stock', 'Est. points', 'Weight %'), windows[0], ...at('Day %')],
  };
}

/** Sort, bars and search refer to columns, so a table with other columns starts clean. */
export function AnalysisTable(props: Props) {
  return <Table key={JSON.stringify(props.columns)} {...props} />;
}

function Table({ columns, rows }: Props) {
  const [query, setQuery] = useState('');
  const [sort, setSort] = useState<{ col: number; dir: 1 | -1 } | null>(null);
  const [all, setAll] = useState(false);
  const [metric, setMetric] = useState(-1); // -1 hides bars
  const [view, setView] = useState<View>('summary');
  const views = intradayViews(columns);
  const compact = views !== null && view !== 'all';
  const shown = compact ? views[view] : columns.map((_, i) => i);
  // A hidden column neither orders nor filters the rows; its sort returns with it.
  const sorted = sort && shown.includes(sort.col) ? sort : null;
  const searched = compact ? [...shown, columns.indexOf('Sector')] : null;
  const otherWindows = columns.filter((name, i) => /^\d+m %$/.test(name) && !shown.includes(i));

  // Numeric columns contain only numbers and nulls (Symbol excluded)
  const numeric = shown.filter(i =>
    i > 0 && rows.some(r => typeof r[i] === 'number') &&
    rows.every(r => r[i] == null || typeof r[i] === 'number'));
  const active = numeric.includes(metric) ? metric : -1;
  // Scale uses all rows so filtering does not resize bars
  const max = active < 0 ? 0 : rows.reduce((m, r) => Math.max(m, Math.abs(Number(r[active]) || 0)), 0);

  const q = query.trim().toLowerCase();
  const found = rows.filter(r => !q || r.some((v, i) => (!searched || searched.includes(i)) && String(v ?? '').toLowerCase().includes(q)));
  if (sorted) {
    found.sort((a, b) => {
      const x = a[sorted.col], y = b[sorted.col];
      if (x == null || y == null) return Number(x == null) - Number(y == null); // nulls last
      return sorted.dir * (typeof x === 'number' && typeof y === 'number'
        ? x - y
        : String(x).localeCompare(String(y), undefined, { numeric: true }));
    });
  }
  const visible = all ? found : found.slice(0, 8);
  const control = 'rounded-md border border-border bg-card px-2 py-1';
  const pad = compact ? 'px-2' : 'px-3';

  return (
    <div className="min-w-0 space-y-2 text-xs text-foreground">
      <div className="flex flex-wrap gap-2">
        {views && (
          <select value={view} onChange={e => setView(e.target.value as View)} aria-label="Columns to show" className={control}>
            {Object.entries(VIEWS).filter(([key]) => key !== "daily" || columns.includes("Close")).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select>
        )}
        <input type="search" value={query} onChange={e => setQuery(e.target.value)}
          placeholder="Search stocks" aria-label="Search stocks" className={`${control} ${views ? 'min-w-32' : 'min-w-0'} flex-1`} />
        {numeric.length > 0 && (
          <select value={active} onChange={e => setMetric(Number(e.target.value))}
            aria-label="Metric bar" className={`${control} max-w-[45%]`}>
            <option value={-1}>Bars: off</option>
            {numeric.map(i => <option key={i} value={i}>Bars: {columns[i]}</option>)}
          </select>
        )}
      </div>
      <div className="overflow-x-auto rounded-lg border border-border bg-card">
        <table className="w-full whitespace-nowrap tabular-nums">
          <caption className="sr-only">Stock analysis. Column headers sort the table.</caption>
          <thead className="bg-muted">
            <tr>
              {shown.map((i, position) => (
                <th key={i} scope="col"
                  aria-sort={sorted?.col === i ? (sorted.dir === 1 ? 'ascending' : 'descending') : 'none'}
                  className={`${position ? 'text-right' : 'sticky left-0 z-10 border-r bg-muted text-left'}${compact ? ' align-bottom whitespace-normal' : ''}`}>
                  <button type="button" className={`w-full ${pad} py-2 font-semibold [text-align:inherit]`}
                    onClick={() => setSort({ col: i, dir: sorted?.col === i && sorted.dir === 1 ? -1 : 1 })}>
                    {columns[i]} <span aria-hidden="true">{sorted?.col === i ? (sorted.dir === 1 ? '↑' : '↓') : '↕'}</span>
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {visible.map((row, r) => (
              <tr key={`${row[0]}-${r}`}>
                {shown.map((i, position) => {
                  const value = row[i];
                  if (!position) return (
                    <th key={i} scope="row" className={`sticky left-0 border-r bg-card ${pad} py-2 text-left`}>{value ?? '—'}</th>
                  );
                  const width = typeof value === 'number' && max ? (Math.abs(value) / max) * 50 : 0;
                  return (
                    <td key={i} className={`${pad} py-2 text-right`}>
                      {value ?? '—'}
                      {/* Decorative: the signed value above is the accessible text */}
                      {i === active && (
                        <span aria-hidden="true" className="relative ml-2 inline-block h-2 w-16 bg-slate-100">
                          <span className={`absolute h-full ${Number(value) < 0 ? 'right-1/2 bg-rose-500' : 'left-1/2 bg-emerald-500'}`}
                            style={{ width: `${width}%` }} />
                          <span className="absolute -top-0.5 left-1/2 h-3 w-px bg-slate-500" />
                        </span>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
        {!found.length && <p className="p-3 text-center text-muted-foreground">No matching stocks</p>}
      </div>
      {compact && (
        <p className="text-muted-foreground">
          {shown.length} of {columns.length} columns shown. {otherWindows.length ? `${otherWindows.join(', ')} and the rest are` : 'The rest are'} under All columns.
          {view === 'movement' && columns.includes('Travel change pp') ? ' Travel change pp is Travel % minus the preceding window of equal length.' : ''}
          {view === 'movement' && columns.includes('Efficiency %') ? ' Efficiency % is the net move, ignoring direction, divided by total minute travel; blank when there was no travel.' : ''}
        </p>
      )}
      <div className="flex items-center justify-between text-muted-foreground">
        <span role="status">{visible.length} of {found.length} rows</span>
        {found.length > 8 && (
          <button type="button" onClick={() => setAll(!all)} aria-expanded={all} className={control}>
            {all ? 'Show less' : 'Show all'}
          </button>
        )}
      </div>
    </div>
  );
}

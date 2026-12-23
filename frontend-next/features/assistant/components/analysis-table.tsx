'use client';

import { useState } from 'react';

type Cell = string | number | null;
type Props = { columns: string[]; rows: Cell[][] };

export function AnalysisTable({ columns, rows }: Props) {
  const [query, setQuery] = useState('');
  const [sort, setSort] = useState<{ col: number; dir: 1 | -1 } | null>(null);
  const [all, setAll] = useState(false);
  const [metric, setMetric] = useState(-1); // -1 hides bars

  // Numeric columns contain only numbers and nulls (Symbol excluded)
  const numeric = columns.map((_, i) => i).filter(i =>
    i > 0 && rows.some(r => typeof r[i] === 'number') &&
    rows.every(r => r[i] == null || typeof r[i] === 'number'));
  const active = numeric.includes(metric) ? metric : -1;
  // Scale uses all rows so filtering does not resize bars
  const max = active < 0 ? 0 : rows.reduce((m, r) => Math.max(m, Math.abs(Number(r[active]) || 0)), 0);

  const q = query.trim().toLowerCase();
  const found = rows.filter(r => !q || r.some(v => String(v ?? '').toLowerCase().includes(q)));
  if (sort) {
    found.sort((a, b) => {
      const x = a[sort.col], y = b[sort.col];
      if (x == null || y == null) return Number(x == null) - Number(y == null); // nulls last
      return sort.dir * (typeof x === 'number' && typeof y === 'number'
        ? x - y
        : String(x).localeCompare(String(y), undefined, { numeric: true }));
    });
  }
  const visible = all ? found : found.slice(0, 8);
  const control = 'rounded-md border border-border bg-card px-2 py-1';

  return (
    <div className="min-w-0 space-y-2 text-xs text-foreground">
      <div className="flex flex-wrap gap-2">
        <input type="search" value={query} onChange={e => setQuery(e.target.value)}
          placeholder="Search stocks" aria-label="Search stocks" className={`${control} min-w-0 flex-1`} />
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
              {columns.map((name, i) => (
                <th key={i} scope="col"
                  aria-sort={sort?.col === i ? (sort.dir === 1 ? 'ascending' : 'descending') : 'none'}
                  className={i ? 'text-right' : 'sticky left-0 z-10 border-r bg-muted text-left'}>
                  <button type="button" className="w-full px-3 py-2 font-semibold [text-align:inherit]"
                    onClick={() => setSort({ col: i, dir: sort?.col === i && sort.dir === 1 ? -1 : 1 })}>
                    {name} <span aria-hidden="true">{sort?.col === i ? (sort.dir === 1 ? '↑' : '↓') : '↕'}</span>
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {visible.map((row, r) => (
              <tr key={`${row[0]}-${r}`}>
                {columns.map((_, i) => {
                  const value = row[i];
                  if (!i) return (
                    <th key={i} scope="row" className="sticky left-0 border-r bg-card px-3 py-2 text-left">{value ?? '—'}</th>
                  );
                  const width = typeof value === 'number' && max ? (Math.abs(value) / max) * 50 : 0;
                  return (
                    <td key={i} className="px-3 py-2 text-right">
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

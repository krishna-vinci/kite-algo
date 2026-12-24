"use client";

import { useCallback, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Panel } from "@/components/operator/panel";
import { StatusBadge } from "@/components/operator/status-badge";
import {
  fetchIndexConstituents,
  fetchIndexStatus,
  refreshConstituents,
  refreshLiveMetrics,
  saveBaseline,
  type BaselineEntry,
  type IndexConstituentRow,
  type IndexRefreshState,
  type IndexSourceList,
} from "@/lib/settings/api";

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const INDEX_CONFIGS: {
  sourceList: IndexSourceList;
  label: string;
  shortLabel: string;
  hasBaseline: boolean;
  hasLiveRefresh: boolean;
}[] = [
  { sourceList: "Nifty50", label: "Nifty 50", shortLabel: "N50", hasBaseline: true, hasLiveRefresh: true },
  { sourceList: "NiftyBank", label: "Nifty Bank", shortLabel: "NBNK", hasBaseline: true, hasLiveRefresh: true },
  { sourceList: "Nifty500", label: "Nifty 500", shortLabel: "N500", hasBaseline: false, hasLiveRefresh: false },
];

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function formatTs(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "—";
    return d.toLocaleString("en-IN", {
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  } catch {
    return "—";
  }
}

/** The server's own message when there is one, so a rejected save says why. */
function errorText(e: unknown, fallback = "Unexpected error"): string {
  if (e instanceof Error && e.message) return e.message;
  if (typeof e === "object" && e !== null && "detail" in e && typeof e.detail === "string") return e.detail;
  return fallback;
}

const WEIGHT = /^\d+(?:\.\d+)?$/;
/** Displayed weights are rounded, so a complete basket may be a hair off 100. Anything further is a mistake, not rounding. */
const TOTAL_TOLERANCE = 0.5;

function some(symbols: string[]): string {
  return symbols.length <= 8 ? symbols.join(", ") : `${symbols.slice(0, 8).join(", ")} and ${symbols.length - 8} more`;
}

/** Every company needs a positive number and the total must be 100. Nothing is filled in or scaled for the user. */
function checkWeights(rows: { symbol: string; editedWeight: string }[]): { issues: string[]; total: number } {
  const blank: string[] = [];
  const bad: string[] = [];
  let total = 0;
  for (const r of rows) {
    const t = r.editedWeight.trim();
    if (!t) blank.push(r.symbol);
    else if (!WEIGHT.test(t) || !(Number(t) > 0)) bad.push(r.symbol);
    else total += Number(t);
  }
  const issues: string[] = [];
  if (blank.length) issues.push(`Missing a weight: ${some(blank)}.`);
  if (bad.length) issues.push(`Not a positive number: ${some(bad)}.`);
  if (!blank.length && !bad.length && Math.abs(total - 100) > TOTAL_TOLERANCE) {
    issues.push(`The weights add up to ${total.toFixed(2)}%. Check the basket against a total of 100%.`);
  }
  return { issues, total };
}

/** A pasted basket must name every company in the roster exactly once, each with a positive weight. Otherwise it is rejected whole. */
function parseBasket(text: string, roster: string[]): { weights: Map<string, string>; errors: string[] } {
  const wanted = new Map(roster.map((s) => [s.toUpperCase(), s]));
  const weights = new Map<string, string>();
  const errors: string[] = [];
  const extra: string[] = [];
  const duplicate: string[] = [];
  text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .forEach((line, i) => {
      if (!line) return;
      const parts = line.split(/[\s,;:=]+/).filter(Boolean);
      if (parts.length !== 2) return void errors.push(`Line ${i + 1}: write one company and one weight, like RELIANCE 9.12.`);
      const weight = parts[1].replace(/%$/, "");
      if (!WEIGHT.test(weight) || !(Number(weight) > 0)) return void errors.push(`Line ${i + 1}: ${parts[0]} has an invalid weight “${parts[1]}”.`);
      const symbol = wanted.get(parts[0].toUpperCase());
      if (!symbol) return void extra.push(parts[0]);
      if (weights.has(symbol)) return void duplicate.push(symbol);
      weights.set(symbol, weight);
    });
  if (extra.length) errors.push(`Not in this index: ${some(extra)}.`);
  if (duplicate.length) errors.push(`Listed more than once: ${some([...new Set(duplicate)])}.`);
  const missing = roster.filter((s) => !weights.has(s));
  if (missing.length) errors.push(`Missing from the paste: ${some(missing)}.`);
  return { weights, errors };
}

function resolveStatusTone(state: IndexRefreshState | undefined): {
  tone: "positive" | "warning" | "danger" | "neutral";
  label: string;
} {
  if (!state) return { tone: "neutral", label: "unknown" };
  if (state.last_error) return { tone: "danger", label: "error" };
  if (state.complete === false) return { tone: "warning", label: "check company list" };
  if (state.needs_review || state.pending_review_count > 0) return { tone: "warning", label: "review needed" };
  if (state.added_symbols.length > 0 || state.removed_symbols.length > 0)
    return { tone: "warning", label: "constituents changed" };
  return { tone: "positive", label: "ready" };
}

// ---------------------------------------------------------------------------
// Sub-components
// ---------------------------------------------------------------------------

function ActionButton({
  onClick,
  disabled,
  loading,
  children,
  variant = "default",
}: {
  onClick: () => void;
  disabled?: boolean;
  loading?: boolean;
  children: React.ReactNode;
  variant?: "default" | "primary" | "danger";
}) {
  const base =
    "rounded-xl border px-3 py-2 text-xs font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed";
  const variants = {
    default: "border-border/70 bg-background/60 text-muted-foreground hover:border-primary/30 hover:text-foreground",
    primary: "border-primary/40 bg-primary/10 text-primary hover:bg-primary/20",
    danger: "border-rose-400/30 bg-rose-400/10 text-rose-300 hover:bg-rose-400/20",
  };
  return (
    <button type="button" className={`${base} ${variants[variant]}`} onClick={onClick} disabled={disabled || loading}>
      {loading ? "…" : children}
    </button>
  );
}

function SymbolPills({ symbols, tone }: { symbols: string[]; tone: "positive" | "danger" }) {
  if (symbols.length === 0) return null;
  const color = tone === "positive" ? "border-emerald-400/20 text-emerald-300" : "border-rose-400/20 text-rose-300";
  return (
    <div className="flex flex-wrap gap-1.5">
      {symbols.map((s) => (
        <span key={s} className={`rounded-lg border px-2 py-0.5 font-mono text-xs ${color}`}>
          {s}
        </span>
      ))}
    </div>
  );
}

function MetricSlot({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-border/60 bg-background/60 p-2.5">
      <p className="text-xs text-dim">{label}</p>
      <p className="mt-1 font-mono text-xs text-primary">{value}</p>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Index status card
// ---------------------------------------------------------------------------

function IndexStatusCard({
  sourceList,
  label,
  hasBaseline,
  hasLiveRefresh,
  onOpenEditor,
}: {
  sourceList: IndexSourceList;
  label: string;
  hasBaseline: boolean;
  hasLiveRefresh: boolean;
  onOpenEditor: () => void;
}) {
  const queryClient = useQueryClient();
  const [error, setError] = useState<string | null>(null);

  const statusQuery = useQuery({
    queryKey: ["indexStatus", sourceList],
    queryFn: () => fetchIndexStatus(sourceList),
    staleTime: 60_000,
  });

  const state = statusQuery.data;
  const { tone, label: statusLabel } = resolveStatusTone(state);

  const refreshConst = useMutation({
    mutationFn: () => refreshConstituents([sourceList]),
    onSuccess: () => {
      toast.success(`${label} companies refreshed`);
      void queryClient.invalidateQueries({ queryKey: ["indexStatus", sourceList] });
      void queryClient.invalidateQueries({ queryKey: ["indexConstituents", sourceList] });
    },
    onMutate: () => setError(null),
    onError: (e) => {
      setError(errorText(e));
      toast.error(`Could not refresh ${label} companies`);
    },
  });

  const refreshLive = useMutation({
    mutationFn: () => refreshLiveMetrics(),
    onSuccess: () => {
      toast.success(`Live numbers refreshed`);
      void queryClient.invalidateQueries({ queryKey: ["indexStatus", sourceList] });
      void queryClient.invalidateQueries({ queryKey: ["indexConstituents", sourceList] });
    },
    onMutate: () => setError(null),
    onError: (e) => {
      setError(errorText(e));
      toast.error(`Could not refresh live numbers`);
    },
  });

  const anyLoading = refreshConst.isPending || refreshLive.isPending;

  return (
    <div className="rounded-lg border border-border/60 bg-background/60 p-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-xs text-dim">{sourceList}</p>
          <p className="mt-1 text-sm font-semibold tracking-tight">{label}</p>
        </div>
        <StatusBadge tone={tone}>{statusLabel}</StatusBadge>
      </div>

      {statusQuery.isLoading && (
        <p className="mt-3 text-xs text-dim">Loading status…</p>
      )}

      {statusQuery.isError && (
        <p className="mt-3 text-xs text-rose-300">Could not load the status</p>
      )}

      {state && (
        <>
          <div className="mt-3 grid gap-2 sm:grid-cols-2">
            <MetricSlot label="Company list refresh" value={formatTs(state.last_constituent_refresh_at)} />
            {hasLiveRefresh && (
              <MetricSlot label="Live numbers refresh" value={formatTs(state.last_live_refresh_at)} />
            )}
            {state.weight_basis && <MetricSlot label={state.weight_basis === "legacy_estimate" ? "Estimated · legacy baseline" : "Estimated · reviewed baseline"} value={state.baseline_as_of_date ?? "Unknown date"} />}
            {state.pending_review_count > 0 && (
              <MetricSlot label="Needs your review" value={`${state.pending_review_count} symbols`} />
            )}
          </div>

          {(state.added_symbols.length > 0 || state.removed_symbols.length > 0) && (
            <div className="mt-3 space-y-2">
              {state.added_symbols.length > 0 && (
                <div>
                  <p className="mb-1 text-xs text-emerald-300/70">Added</p>
                  <SymbolPills symbols={state.added_symbols} tone="positive" />
                </div>
              )}
              {state.removed_symbols.length > 0 && (
                <div>
                  <p className="mb-1 text-xs text-rose-300/70">Removed</p>
                  <SymbolPills symbols={state.removed_symbols} tone="danger" />
                </div>
              )}
            </div>
          )}

          {state.last_error && (
            <p className="mt-3 rounded-xl border border-rose-400/20 bg-rose-400/5 px-3 py-2 font-mono text-xs text-rose-300">
              {state.last_error}
            </p>
          )}
        </>
      )}

      {error && (
        <p role="alert" className="mt-3 rounded-xl border border-rose-400/20 bg-rose-400/5 px-3 py-2 text-xs text-rose-300">
          {error}
        </p>
      )}

      <div className="mt-4 flex flex-wrap gap-2">
        <ActionButton onClick={() => refreshConst.mutate()} loading={refreshConst.isPending} disabled={anyLoading}>
          Refresh companies
        </ActionButton>
        {hasLiveRefresh && (
          <ActionButton onClick={() => refreshLive.mutate()} loading={refreshLive.isPending} disabled={anyLoading}>
            Refresh live numbers
          </ActionButton>
        )}
        {hasBaseline && (
          <ActionButton onClick={onOpenEditor} variant="primary" disabled={anyLoading}>
            Edit weights
          </ActionButton>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Baseline editor
// ---------------------------------------------------------------------------

type EditRow = {
  symbol: string;
  company: string;
  sector: string;
  baselineWeight: number | null;
  liveWeight: number | null;
  needsReview: boolean;
  editedWeight: string;
};

function buildEditRows(rows: IndexConstituentRow[]): EditRow[] {
  return [...rows]
    .sort((a, b) => {
      const wa = a.baseline_index_weight ?? a.index_weight ?? 0;
      const wb = b.baseline_index_weight ?? b.index_weight ?? 0;
      return wb - wa;
    })
    .map((r) => ({
      symbol: r.tradingsymbol,
      company: r.company_name ?? "",
      sector: r.sector ?? "",
      baselineWeight: r.baseline_index_weight,
      liveWeight: r.index_weight,
      needsReview: r.needs_weight_review,
      // Only a weight that was saved is offered. A company without one starts blank, so it cannot be saved by accident.
      editedWeight: r.baseline_index_weight != null ? r.baseline_index_weight.toFixed(4) : "",
    }));
}

function BaselineEditor({
  sourceList,
  label,
  onClose,
}: {
  sourceList: IndexSourceList;
  label: string;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();

  const constitQuery = useQuery({
    queryKey: ["indexConstituents", sourceList],
    queryFn: () => fetchIndexConstituents(sourceList),
    staleTime: 60_000,
  });

  const [editRows, setEditRows] = useState<EditRow[] | null>(null);
  const [filterText, setFilterText] = useState("");
  const [showReviewOnly, setShowReviewOnly] = useState(false);
  const [pasteText, setPasteText] = useState("");
  const [pasteErrors, setPasteErrors] = useState<string[]>([]);
  const [pasted, setPasted] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);

  const statusQuery = useQuery({
    queryKey: ["indexStatus", sourceList],
    queryFn: () => fetchIndexStatus(sourceList),
    staleTime: 60_000,
  });
  const added = statusQuery.data?.added_symbols ?? [];
  const removed = statusQuery.data?.removed_symbols ?? [];

  // Build editable state from server data when it arrives
  const rows = useMemo(() => {
    if (editRows) return editRows;
    if (constitQuery.data) {
      const built = buildEditRows(constitQuery.data);
      // Defer state set so we don't update during render
      queueMicrotask(() => setEditRows(built));
      return built;
    }
    return [];
  }, [constitQuery.data, editRows]);

  const handleWeightChange = useCallback((symbol: string, value: string) => {
    setEditRows((prev) => {
      if (!prev) return prev;
      return prev.map((r) => (r.symbol === symbol ? { ...r, editedWeight: value } : r));
    });
  }, []);

  const filteredRows = useMemo(() => {
    let result = rows;
    if (showReviewOnly) {
      result = result.filter((r) => r.needsReview);
    }
    if (filterText) {
      const lower = filterText.toLowerCase();
      result = result.filter(
        (r) =>
          r.symbol.toLowerCase().includes(lower) ||
          r.company.toLowerCase().includes(lower) ||
          r.sector.toLowerCase().includes(lower),
      );
    }
    return result;
  }, [rows, filterText, showReviewOnly]);

  const { issues, total: weightSum } = useMemo(() => checkWeights(rows), [rows]);

  const applyPaste = useCallback(() => {
    const { weights, errors } = parseBasket(pasteText, rows.map((r) => r.symbol));
    setPasteErrors(errors);
    setPasted(false);
    if (errors.length) return; // rejected whole: nothing is changed
    setEditRows(rows.map((r) => ({ ...r, editedWeight: weights.get(r.symbol) ?? r.editedWeight })));
    setPasted(true);
  }, [pasteText, rows]);

  const saveMutation = useMutation({
    mutationFn: (entries: BaselineEntry[]) =>
      saveBaseline(sourceList, {
        entries,
        normalized_total: 100,
        normalize_freefloat: true,
      }),
    onSuccess: () => {
      toast.success(`${label} weights saved`);
      void queryClient.invalidateQueries({ queryKey: ["indexStatus", sourceList] });
      void queryClient.invalidateQueries({ queryKey: ["indexConstituents", sourceList] });
      onClose();
    },
    onMutate: () => setServerError(null),
    onError: (e) => {
      setServerError(errorText(e));
      toast.error(`Could not save ${label} weights`);
    },
  });

  const handleSave = useCallback(() => {
    if (!rows.length || pasteErrors.length || checkWeights(rows).issues.length) return;
    // Every company in the roster, each with the number the user typed. Never a subset, never rescaled here.
    const entries: BaselineEntry[] = rows.map((r) => ({ symbol: r.symbol, weight: Number(r.editedWeight.trim()) }));
    saveMutation.mutate(entries);
  }, [rows, pasteErrors, saveMutation]);

  return (
    <Panel
      eyebrow={`${sourceList} weights editor`}
      title={`${label}: edit weights`}
      action={
        <button
          type="button"
          onClick={onClose}
          className="rounded-xl border border-border/70 px-3 py-1.5 text-xs text-muted-foreground transition-colors hover:text-foreground"
          aria-label="Close editor"
        >
          ✕ Close
        </button>
      }
    >
      <p className="mb-4 max-w-3xl text-xs leading-5 text-muted-foreground">
        Weights are used to compare your results with the index. Enter the weight each company had at the <b>previous close</b>, from the index provider or NSE, and re-check them after the company list changes. A saved basket must list every company below exactly once, each with a positive weight, adding up to 100. The server normalizes rounding differences of up to 0.5 percentage points. A company without a saved weight starts blank.
      </p>

      {(added.length > 0 || removed.length > 0) && (
        <div className="mb-4 space-y-2 rounded-xl border border-amber-400/20 bg-amber-400/5 p-3">
          <p className="text-xs text-amber-300">
            The company list changed. Enter a weight for each added company. Removed companies are no longer in the table, so the other weights must add up to 100 without them.
          </p>
          {added.length > 0 && (
            <div>
              <p className="mb-1 text-xs text-emerald-300/70">Added</p>
              <SymbolPills symbols={added} tone="positive" />
            </div>
          )}
          {removed.length > 0 && (
            <div>
              <p className="mb-1 text-xs text-rose-300/70">Removed</p>
              <SymbolPills symbols={removed} tone="danger" />
            </div>
          )}
        </div>
      )}

      {rows.length > 0 && (
        <details className="mb-4 rounded-xl border border-border/60 bg-background/40 p-3">
          <summary className="cursor-pointer text-xs font-medium text-foreground/90">Paste a full basket</summary>
          <p className="mt-2 text-xs leading-5 text-muted-foreground">
            One company per line, like <span className="font-mono">RELIANCE 9.12</span>. Spaces, commas, tabs or = work as separators. The paste is rejected as a whole if any company is missing, repeated or not in this index, or any weight is not a positive number.
          </p>
          <label htmlFor={`paste-${sourceList}`} className="sr-only">Basket to paste</label>
          <textarea
            id={`paste-${sourceList}`}
            value={pasteText}
            rows={6}
            onChange={(e) => {
              setPasteText(e.target.value);
              if (!e.target.value.trim()) setPasteErrors([]);
              setPasted(false);
            }}
            placeholder={"RELIANCE 9.12\nHDFCBANK 11.50"}
            className="mt-2 w-full rounded-xl border border-border/60 bg-background/60 px-3 py-2 font-mono text-xs text-foreground placeholder:text-dim focus:border-primary/40 focus:outline-none"
          />
          {pasteErrors.length > 0 && (
            <ul role="alert" className="mt-2 list-disc space-y-0.5 pl-5 text-xs text-rose-300">
              {pasteErrors.map((m) => (
                <li key={m}>{m}</li>
              ))}
            </ul>
          )}
          {pasted && <p role="status" className="mt-2 text-xs text-emerald-300">Applied to all {rows.length} companies. Check the total, then save.</p>}
          <div className="mt-2">
            <ActionButton onClick={applyPaste} disabled={!pasteText.trim()}>
              Apply to the table
            </ActionButton>
          </div>
        </details>
      )}

      {/* Toolbar */}
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <input
          type="text"
          value={filterText}
          onChange={(e) => setFilterText(e.target.value)}
          placeholder="Filter by symbol, company or sector…"
          className="rounded-xl border border-border/60 bg-background/60 px-3 py-2 text-xs text-foreground placeholder:text-dim focus:border-primary/40 focus:outline-none"
          aria-label="Filter companies"
        />
        <label className="flex items-center gap-2 text-xs text-muted-foreground select-none cursor-pointer">
          <input
            type="checkbox"
            checked={showReviewOnly}
            onChange={(e) => setShowReviewOnly(e.target.checked)}
            className="accent-primary"
          />
          Needs review only
        </label>
        <div className="ml-auto flex items-center gap-3">
          <span
            className={`font-mono text-xs ${issues.length ? "text-amber-300" : "text-muted-foreground"}`}
          >
            Σ {weightSum.toFixed(2)} / 100
          </span>
        </div>
      </div>

      {/* Table */}
      {constitQuery.isLoading ? (
        <div className="flex h-32 items-center justify-center text-xs text-dim">Loading companies…</div>
      ) : constitQuery.isError ? (
        <div className="flex h-32 items-center justify-center text-xs text-rose-300">
          Could not load companies
        </div>
      ) : rows.length === 0 ? (
        <div className="flex h-32 items-center justify-center text-xs text-dim">
          No company data available
        </div>
      ) : (
        <div className="overflow-auto rounded-lg border border-border/60">
          <table className="w-full text-left text-xs">
            <thead className="sticky top-0 z-10 bg-[var(--panel)] text-xs text-dim">
              <tr>
                <th className="px-3 py-2 font-medium">#</th>
                <th className="px-3 py-2 font-medium">Symbol</th>
                <th className="px-3 py-2 font-medium">Company</th>
                <th className="px-3 py-2 font-medium">Sector</th>
                <th className="px-3 py-2 font-medium text-right">Weight</th>
                <th className="px-3 py-2 font-medium text-right" title="From today's prices. Not a previous-close weight.">Live weight</th>
                <th className="px-3 py-2 font-medium text-center">State</th>
                <th className="px-3 py-2 font-medium text-right">Edit weight</th>
              </tr>
            </thead>
            <tbody>
              {filteredRows.map((row, index) => (
                <tr
                  key={row.symbol}
                  className={`border-t border-border/40 ${row.needsReview ? "bg-amber-400/[0.03]" : ""}`}
                >
                  <td className="px-3 py-2 text-dim">{index + 1}</td>
                  <td className="px-3 py-2 font-medium text-foreground/90">{row.symbol}</td>
                  <td className="px-3 py-2 text-muted-foreground max-w-[160px] truncate" title={row.company}>
                    {row.company}
                  </td>
                  <td className="px-3 py-2 text-muted-foreground">{row.sector}</td>
                  <td className="px-3 py-2 text-right font-mono text-primary/80">
                    {row.baselineWeight != null ? row.baselineWeight.toFixed(2) : "—"}
                  </td>
                  <td className="px-3 py-2 text-right font-mono text-muted-foreground">
                    {row.liveWeight != null ? row.liveWeight.toFixed(2) : "—"}
                  </td>
                  <td className="px-3 py-2 text-center">
                    {row.needsReview ? (
                      <StatusBadge tone="warning">review</StatusBadge>
                    ) : (
                      <StatusBadge tone="positive">ok</StatusBadge>
                    )}
                  </td>
                  <td className="px-3 py-2 text-right">
                    <input
                      type="text"
                      inputMode="decimal"
                      value={row.editedWeight}
                      onChange={(e) => handleWeightChange(row.symbol, e.target.value)}
                      className="w-20 rounded-lg border border-border/50 bg-background/40 px-2 py-1 text-right font-mono text-xs text-primary focus:border-primary/50 focus:outline-none"
                      aria-label={`Weight for ${row.symbol}`}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {issues.length > 0 && rows.length > 0 && (
        <ul aria-label="Fix before saving" className="mt-3 list-disc space-y-0.5 pl-5 text-xs text-amber-300">
          {issues.map((m) => (
            <li key={m}>{m}</li>
          ))}
        </ul>
      )}
      {serverError && (
        <p role="alert" className="mt-3 rounded-xl border border-rose-400/20 bg-rose-400/5 px-3 py-2 text-xs text-rose-300">
          The server did not save the weights: {serverError}
        </p>
      )}

      {/* Save bar */}
      <div className="mt-4 flex items-center justify-between">
        <p className="text-xs text-dim">
          {filteredRows.length} of {rows.length} rows shown
        </p>
        <div className="flex items-center gap-3">
          <ActionButton onClick={onClose} disabled={saveMutation.isPending}>
            Cancel
          </ActionButton>
          <ActionButton
            onClick={handleSave}
            variant="primary"
            loading={saveMutation.isPending}
            disabled={rows.length === 0 || issues.length > 0 || pasteErrors.length > 0 || statusQuery.data?.complete === false}
          >
            Save weights
          </ActionButton>
        </div>
      </div>
    </Panel>
  );
}

// ---------------------------------------------------------------------------
// Nifty500 read-only panel
// ---------------------------------------------------------------------------

function Nifty500MembershipPanel() {
  const constitQuery = useQuery({
    queryKey: ["indexConstituents", "Nifty500"],
    queryFn: () => fetchIndexConstituents("Nifty500"),
    staleTime: 120_000,
    enabled: false, // don't auto-fetch; fetch on demand
  });

  const [expanded, setExpanded] = useState(false);

  const handleExpand = () => {
    setExpanded((prev) => !prev);
    if (!constitQuery.data) {
      void constitQuery.refetch();
    }
  };

  const sectors = useMemo(() => {
    if (!constitQuery.data) return {};
    const map: Record<string, number> = {};
    for (const row of constitQuery.data) {
      const sector = row.sector ?? "Other";
      map[sector] = (map[sector] ?? 0) + 1;
    }
    return Object.fromEntries(Object.entries(map).sort((a, b) => b[1] - a[1]));
  }, [constitQuery.data]);

  return (
    <div className="space-y-2">
      <ActionButton onClick={handleExpand}>
        {expanded ? "Hide the list" : "Show the list"}
      </ActionButton>

      {expanded && constitQuery.isLoading && (
        <p className="text-xs text-dim pl-1">Loading…</p>
      )}

      {expanded && constitQuery.isError && (
        <p className="text-xs text-rose-300 pl-1">Could not load the list</p>
      )}

      {expanded && constitQuery.data && (
        <div className="rounded-xl border border-border/60 bg-background/40 p-3">
          <p className="mb-2 text-xs text-dim">
            {constitQuery.data.length} members across {Object.keys(sectors).length} sectors
          </p>
          <div className="flex flex-wrap gap-1.5">
            {Object.entries(sectors).map(([sector, count]) => (
              <span
                key={sector}
                className="rounded-lg border border-border/50 px-2 py-0.5 text-xs text-muted-foreground"
              >
                {sector} <span className="text-primary/70">{count}</span>
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main panel export
// ---------------------------------------------------------------------------

export function IndexBaselinesPanel() {
  const [editorTarget, setEditorTarget] = useState<{ sourceList: IndexSourceList; label: string } | null>(null);

  if (editorTarget) {
    return (
      <BaselineEditor
        sourceList={editorTarget.sourceList}
        label={editorTarget.label}
        onClose={() => setEditorTarget(null)}
      />
    );
  }

  return (
    <Panel
      id="index-baselines"
      eyebrow="indices"
      title="Index lists"
      action={<StatusBadge tone="neutral">operator</StatusBadge>}
    >
      <p className="mb-4 max-w-3xl text-xs leading-5 text-muted-foreground">
        Company lists refresh daily at 08:40 IST. Nifty 50 and Nifty Bank weights are estimated from saved factors and prices. A new basket needs a complete set of previous-close weights. Nifty 500 tracks membership only.
      </p>

      <div className="grid gap-4 lg:grid-cols-2 xl:grid-cols-3">
        {INDEX_CONFIGS.map((config) => (
          <div key={config.sourceList}>
            <IndexStatusCard
              sourceList={config.sourceList}
              label={config.label}
              hasBaseline={config.hasBaseline}
              hasLiveRefresh={config.hasLiveRefresh}
              onOpenEditor={() => setEditorTarget({ sourceList: config.sourceList, label: config.label })}
            />
            {config.sourceList === "Nifty500" && (
              <div className="mt-3 pl-1">
                <Nifty500MembershipPanel />
              </div>
            )}
          </div>
        ))}
      </div>
    </Panel>
  );
}

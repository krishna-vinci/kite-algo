"use client";

import { useMemo, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { useOptionExits, usePauseResume, useSaveOptionExits } from "@/features/strategies/hooks/use-strategies-v2";
import {
  EXIT_FIELDS,
  changedKeys,
  checkForm,
  displayValue,
  errorCode,
  hasErrors,
  istMinutes,
  spotFromRules,
  toExits,
  toForm,
  type ExitForm,
  type ExitKey,
} from "@/features/strategies/lib/exits";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import type { OptionExitsResponse, StrategyRowV2 } from "@/lib/owner/strategies-v2";
import { cn } from "@/lib/utils";

type Step = "edit" | "review";

function Editor({ row, onClose }: Readonly<{ row: StrategyRowV2; onClose: () => void }>) {
  const runId = row.option_run_id as string;
  // The form is built from one reading. Later readings only move the live index used for the hints.
  const query = useOptionExits(row.strategy_id, runId, { poll: false });
  const save = useSaveOptionExits(row.strategy_id, runId);
  const pause = usePauseResume();
  const [draft, setDraft] = useState<ExitForm | null>(null);
  const [step, setStep] = useState<Step>("edit");
  const [error, setError] = useState<{ message: string; stale: boolean } | null>(null);
  // The first finished reading is the one the form and the digest come from.
  const [data, setData] = useState<OptionExitsResponse | null>(null);
  if (!data && query.data && !query.isFetching) setData(query.data);
  const base = useMemo(() => (data ? toForm(data.exits) : null), [data]);
  const form = draft ?? base;
  const nowMinutes = istMinutes(new Date());
  const checks = useMemo(
    () => (form ? checkForm(form, { spot: data ? spotFromRules(data.rules) : null, nowMinutes }) : null),
    [form, data, nowMinutes],
  );
  const changed = form && base ? changedKeys(base, form) : [];
  const canReview = form != null && checks != null && changed.length > 0 && !hasErrors(checks);

  function set(key: ExitKey, value: string) {
    if (!form) return;
    setDraft({ ...form, [key]: value });
    setError(null);
  }

  async function submit() {
    if (!data || !form) return;
    try {
      await save.mutateAsync({ digest: data.evidence_digest, exits: toExits(form) });
      toast.success(`Saved. ${row.name} now uses the new exit rules.`);
      onClose();
    } catch (failure) {
      setError({ message: hostedErrorMessage(failure), stale: errorCode(failure) === "OPTION_EXITS_STALE" });
      setStep("edit");
    }
  }

  async function reload() {
    setError(null);
    setDraft(null);
    setStep("edit");
    const result = await query.refetch();
    setData(result.data ?? null);
  }

  async function togglePause() {
    const enabled = row.schedule_enabled === false;
    try {
      await pause.mutateAsync({ strategyId: row.strategy_id, enabled });
      toast.success(enabled ? `Resumed ${row.name}.` : `Paused ${row.name}. Its exit rules keep running.`);
    } catch (failure) {
      toast.error(hostedErrorMessage(failure));
    }
  }

  return (
    <>
      <SheetHeader className="border-b px-5 py-4 pr-12">
        <SheetTitle>{step === "edit" ? "Edit exits" : "Review changes"}</SheetTitle>
        <SheetDescription className="break-words">
          {step === "edit"
            ? `${row.name}. Changes apply as soon as you save, and they are written to the timeline.`
            : "Check what will change."}
        </SheetDescription>
      </SheetHeader>

      <div className="min-h-0 flex-1 overflow-y-auto px-5 pb-4">
        {!data && query.isFetching ? (
          <div aria-busy="true" aria-label="Loading" className="space-y-4 py-4">
            {[0, 1, 2, 3].map((index) => (
              <Skeleton key={index} className="h-14" />
            ))}
          </div>
        ) : !data || !form || !base || !checks ? (
          <div role="alert" className="py-6">
            <p className="font-medium text-loss">Could not load the exit rules.</p>
            <p className="mt-1 text-sm text-muted-foreground">
              {query.error ? hostedErrorMessage(query.error) : "Nothing was changed."}
            </p>
            <Button size="sm" variant="outline" className="mt-3" onClick={() => void query.refetch()}>
              Try again
            </Button>
          </div>
        ) : step === "edit" ? (
          <>
            {error ? (
              <div role="alert" className="mt-3 rounded-md border border-loss/40 bg-[var(--red-soft)] px-3 py-2 text-sm">
                <p>{error.message}</p>
                {error.stale ? (
                  <Button size="xs" variant="outline" className="mt-2" onClick={() => void reload()}>
                    Reload the rules
                  </Button>
                ) : null}
              </div>
            ) : null}
            {EXIT_FIELDS.map((field) => {
              const check = checks[field.key];
              const isChanged = base[field.key].trim() !== form[field.key].trim();
              return (
                <div key={field.key} className="border-b py-2.5">
                  <label htmlFor={`exit-${field.key}`} className="flex items-baseline justify-between gap-2 text-sm font-medium">
                    <span>
                      {field.label}
                      {isChanged ? <span className="ml-2 text-[11px] font-medium text-blue">changed</span> : null}
                    </span>
                    <span className="text-xs font-normal text-dim">{field.unit}</span>
                  </label>
                  <Input
                    id={`exit-${field.key}`}
                    type={field.type}
                    inputMode={field.type === "number" ? "decimal" : undefined}
                    step={field.step}
                    value={form[field.key]}
                    aria-invalid={check.error ? true : undefined}
                    aria-describedby={`exit-${field.key}-note`}
                    onChange={(event) => set(field.key, event.target.value)}
                    className="mt-1.5 h-8"
                  />
                  <p id={`exit-${field.key}-note`} className={cn("mt-1 min-h-[18px] text-xs", check.error ? "text-loss" : "text-muted-foreground")}>
                    {check.error ?? check.hint}
                  </p>
                </div>
              );
            })}
            {row.schedule_enabled != null ? (
              <div className="py-3">
                <p className="text-sm font-medium">{row.schedule_enabled ? "Pause this strategy" : "Resume this strategy"}</p>
                <p className="mt-1 mb-2 text-xs text-muted-foreground">
                  {row.schedule_enabled
                    ? "It will not start new runs while paused. Exit rules keep running."
                    : "It is paused. Resume to let it start new runs again."}
                </p>
                <Button size="sm" variant="outline" onClick={() => void togglePause()} disabled={pause.isPending}>
                  {row.schedule_enabled ? "Pause" : "Resume"}
                </Button>
              </div>
            ) : null}
          </>
        ) : (
          <table className="mt-3 w-full text-sm">
            <thead>
              <tr className="border-b text-xs text-dim">
                <th className="py-1 text-left font-normal">Rule</th>
                <th className="py-1 text-right font-normal">Before</th>
                <th className="py-1 text-right font-normal">After</th>
              </tr>
            </thead>
            <tbody>
              {changed.map((key) => (
                <tr key={key} className="border-b last:border-0">
                  <td className="py-2">{EXIT_FIELDS.find((field) => field.key === key)?.label}</td>
                  <td className="py-2 text-right tabular-nums text-muted-foreground">{displayValue(key, base[key])}</td>
                  <td className="py-2 text-right font-semibold tabular-nums">{displayValue(key, form[key])}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <SheetFooter className="flex-row justify-end gap-2 border-t px-5 py-3">
        {step === "edit" ? (
          <>
            <Button variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button onClick={() => setStep("review")} disabled={!canReview}>
              Review changes
            </Button>
          </>
        ) : (
          <>
            <Button variant="outline" onClick={() => setStep("edit")}>
              Back
            </Button>
            <Button onClick={() => void submit()} disabled={save.isPending}>
              {save.isPending ? "Saving" : "Save changes"}
            </Button>
          </>
        )}
      </SheetFooter>
    </>
  );
}

/** The side sheet that edits an open options trade's exit rules, with a review step before saving. Full screen on a phone. */
export function EditExitsSheet({
  row,
  onOpenChange,
}: Readonly<{ row: StrategyRowV2 | null; onOpenChange: (open: boolean) => void }>) {
  return (
    <Sheet open={row != null} onOpenChange={onOpenChange}>
      <SheetContent className="w-full gap-0 p-0 sm:max-w-[460px]">
        {row?.option_run_id ? (
          // Reopening starts from a fresh reading.
          <Editor key={`${row.strategy_id}:${row.option_run_id}`} row={row} onClose={() => onOpenChange(false)} />
        ) : (
          <>
            <SheetHeader className="px-5 py-4">
              <SheetTitle>Edit exits</SheetTitle>
              <SheetDescription>This strategy has no open options trade to edit.</SheetDescription>
            </SheetHeader>
          </>
        )}
      </SheetContent>
    </Sheet>
  );
}

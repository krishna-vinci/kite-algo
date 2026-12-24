import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export type IntervalDraft = { atTime: string; windowEnd: string; intervalMinutes: string };

/** The first thing to correct, or null. */
export function intervalProblem(draft: IntervalDraft): string | null {
  if (!/^\d+$/.test(draft.intervalMinutes.trim()) || Number(draft.intervalMinutes) < 1) {
    return "Choose 1 minute or more between runs.";
  }
  const clock = /^([01]\d|2[0-3]):[0-5]\d$/;
  if (!clock.test(draft.atTime) || !clock.test(draft.windowEnd)) return "Enter both times like 09:20.";
  if (draft.windowEnd < draft.atTime) return "The last run must be after the first run.";
  return null;
}

export function intervalPayload(draft: IntervalDraft) {
  return { at_time: draft.atTime, window_end: draft.windowEnd, interval_minutes: Number(draft.intervalMinutes) };
}

export function IntervalFields({
  draft,
  onChange,
  idPrefix,
}: Readonly<{ draft: IntervalDraft; onChange: (change: Partial<IntervalDraft>) => void; idPrefix: string }>) {
  return (
    <div className="grid gap-4 sm:grid-cols-3 md:col-span-2">
      <div className="grid gap-1.5">
        <Label htmlFor={`${idPrefix}-every`}>Minutes between runs</Label>
        <Input
          id={`${idPrefix}-every`}
          inputMode="numeric"
          value={draft.intervalMinutes}
          onChange={(event) => onChange({ intervalMinutes: event.target.value })}
        />
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor={`${idPrefix}-first`}>First run</Label>
        <Input
          id={`${idPrefix}-first`}
          type="time"
          value={draft.atTime}
          onChange={(event) => onChange({ atTime: event.target.value })}
        />
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor={`${idPrefix}-last`}>Last run</Label>
        <Input
          id={`${idPrefix}-last`}
          type="time"
          value={draft.windowEnd}
          onChange={(event) => onChange({ windowEnd: event.target.value })}
        />
      </div>
      <p className="text-muted-foreground sm:col-span-3">
        India time, on market days. If one run is still going, the next one is skipped. You get an alert after three
        problems in a row.
      </p>
    </div>
  );
}

"use client";

/**
 * Schedules: when the strategy runs, what happened last, and when it runs next.
 *
 * Every timing fact here comes from the server: the next occurrence from the
 * scheduler's own forward rule, the last/missed occurrence from its durable
 * occurrence rows, and the misfire grace and overlap policy from the runtime's
 * configured values. Exchange sessions are requested per exchange and segment,
 * so an MCX or currency schedule is never shown NSE/CM hours.
 */

import { useState } from "react";
import { CalendarClockIcon, Loader2Icon, PlayIcon, PowerIcon } from "lucide-react";
import { toast } from "sonner";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  useHostedSchedule,
  useHostedScheduleOccurrences,
  useOperatorCalendar,
  useSaveHostedSchedule,
  useSetHostedScheduleEnabled,
} from "@/features/strategies/hooks/use-hosted-strategies-queries";
import {
  hostedErrorMessage,
  occurrenceStatusLabel,
  scheduleCadenceLabel,
  scheduleKindLabel,
  schedulePolicyCopy,
} from "@/features/strategies/lib/format";
import { HostedParamInputs, useHostedParamValues } from "@/features/strategies/components/hosted-params-editor";
import { IntervalFields, intervalPayload, intervalProblem } from "@/features/strategies/components/interval-fields";
import { environmentLabel, supportedExecutionModes } from "@/features/strategies/lib/modes";
import { istDate } from "@/features/journal/lib/ranges";
import { clockTime, dayAndTime, dayName, plainWord, sentenceCase } from "@/lib/format";
import { useNow } from "@/lib/owner/queries";
import type {
  CalendarSession,
  HostedSchedule,
  HostedStrategy,
  HostedStrategyOptions,
  HostedVersion,
  ScheduleKind,
} from "@/lib/hosted-strategies/types";

/** Reused by the composer's inline "On a schedule" run style. */
export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
export const TIMEZONES = [
  "Asia/Kolkata",
  "Asia/Dubai",
  "Asia/Singapore",
  "UTC",
  "Europe/London",
  "America/New_York",
];

type ScheduleForm = {
  versionId: string;
  environment: string;
  jobKind: string;
  scheduleKind: ScheduleKind;
  atTime: string;
  windowEnd: string;
  intervalMinutes: string;
  weekday: number;
  dayOfMonth: number;
  calendarDates: string;
  timezone: string;
  startOffsetMin: number;
  stopOffsetMin: number;
  enabled: boolean;
};

function formFromSchedule(
  schedule: HostedSchedule | null,
  fallbackEnvironment: string,
): ScheduleForm {
  return {
    versionId: schedule?.version_id ?? "",
    environment: schedule?.execution_mode ?? fallbackEnvironment,
    jobKind: schedule?.job_kind ?? "finite",
    scheduleKind: (schedule?.schedule_kind as ScheduleForm["scheduleKind"]) ?? "daily",
    atTime: schedule?.at_time ?? "09:30",
    windowEnd: schedule?.window_end ?? "15:10",
    intervalMinutes: String(schedule?.interval_minutes ?? 5),
    weekday: schedule?.weekday ?? 1,
    dayOfMonth: schedule?.day_of_month ?? 1,
    calendarDates: (schedule?.calendar_dates ?? []).join(", "),
    timezone: schedule?.timezone ?? "Asia/Kolkata",
    startOffsetMin: schedule?.start_offset_min ?? 0,
    stopOffsetMin: schedule?.stop_offset_min ?? 5,
    enabled: schedule?.enabled ?? true,
  };
}

/**
 * The backend silently falls back to UTC for a zone it cannot resolve, so an
 * unknown name is refused here. `DateTimeFormat` is the authoritative check:
 * unlike `supportedValuesOf` it accepts the aliases operators actually type
 * (Asia/Kolkata as well as Asia/Calcutta).
 */
export function knownTimezone(name: string): boolean {
  const raw = name.trim();
  if (!raw) return false;
  try {
    new Intl.DateTimeFormat("en-US", { timeZone: raw });
    return true;
  } catch {
    return false;
  }
}

/** The calendar sends "09:15:00" in IST or a full timestamp; both show as 09:15 IST. */
function wallClock(value: string): string {
  return value.includes("T")
    ? new Date(value).toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit" })
    : value.slice(0, 5);
}

/** "09:15 to 15:30", "special session, 18:00 to 19:00" or "no session", which covers weekends too. Only a verified day says more. */
function sessionText({ session_type: type, opens_at: opens, closes_at: closes, verified }: CalendarSession): string {
  if (!verified) return "not verified, no hours shown";
  if (type === "HOLIDAY") return "no session";
  if (type !== "REGULAR" && type !== "SPECIAL") return plainWord(type).toLowerCase();
  const hours = opens && closes ? `${wallClock(opens)} to ${wallClock(closes)}` : "hours not given";
  return type === "SPECIAL" ? `special session, ${hours}` : hours;
}

export function HostedSchedulePanel({
  strategy,
  versions,
  options,
}: Readonly<{
  strategy: HostedStrategy;
  versions: HostedVersion[];
  options: HostedStrategyOptions | undefined;
}>) {
  const strategyId = strategy.strategy_id;
  const scheduleQuery = useHostedSchedule(strategyId);
  const occurrencesQuery = useHostedScheduleOccurrences(strategyId, Boolean(scheduleQuery.data));
  const saveSchedule = useSaveHostedSchedule(strategyId);
  const setEnabled = useSetHostedScheduleEnabled(strategyId);

  const schedule = scheduleQuery.data ?? null;
  const now = useNow();
  const [editing, setEditing] = useState(false);
  // The editable draft is `null` until the operator touches a control, so the
  // displayed form derives from the server's stored schedule without copying it
  // into state inside an effect.
  const [draft, setDraft] = useState<ScheduleForm | null>(null);
  const [exchange, setExchange] = useState("NSE");
  const [segment, setSegment] = useState("CM");

  const baseForm = formFromSchedule(schedule, strategy.default_execution_mode);
  const form: ScheduleForm = draft ?? {
    ...baseForm,
    versionId: baseForm.versionId || (versions.length > 0 ? versions[versions.length - 1].version_id : ""),
  };
  const setForm = (update: ScheduleForm | ((current: ScheduleForm) => ScheduleForm)) =>
    setDraft((current) => (typeof update === "function" ? update(current ?? form) : update));
  const selectedVersion =
    versions.find((version) => version.version_id === form.versionId) ??
    (versions.length > 0 ? versions[versions.length - 1] : undefined);
  // The pinned version's schema drives the parameters, exactly like a manual
  // launch. Nothing is stamped into them.
  const paramValues = useHostedParamValues(
    selectedVersion?.parameters_schema,
    schedule?.params_snapshot,
  );

  // The four days shown, in India. One uncovered day fails the whole range, so ask for no more.
  // The dates are part of the query's key, so it is read again only when the day changes.
  const calendarQuery = useOperatorCalendar({
    exchange,
    segment,
    from: istDate(now),
    to: istDate(new Date(now.getTime() + 3 * 24 * 3600 * 1000)),
  });

  async function save() {
    if (!selectedVersion) {
      toast.error("Add the strategy code before scheduling.");
      return;
    }
    if (!knownTimezone(form.timezone)) {
      toast.error(`"${form.timezone}" is not a timezone this browser knows.`);
      return;
    }
    const interval = form.scheduleKind === "interval";
    const problem = interval ? intervalProblem(form) : null;
    if (problem) {
      toast.error(problem);
      return;
    }
    if (!paramValues.valid) {
      toast.error(Object.values(paramValues.errors)[0] ?? "Check the settings.");
      return;
    }
    try {
      await saveSchedule.mutateAsync({
        version_id: selectedVersion.version_id,
        execution_mode: form.environment,
        job_kind: interval ? "finite" : form.jobKind,
        params: paramValues.value,
        schedule_kind: form.scheduleKind,
        at_time: form.atTime,
        weekday: form.scheduleKind === "weekly" ? form.weekday : null,
        day_of_month: form.scheduleKind === "monthly" ? form.dayOfMonth : null,
        calendar_dates:
          form.scheduleKind === "calendar"
            ? form.calendarDates
                .split(",")
                .map((entry) => entry.trim())
                .filter(Boolean)
            : null,
        timezone: interval ? "Asia/Kolkata" : form.timezone,
        ...(interval ? intervalPayload(form) : {}),
        start_offset_min: form.scheduleKind === "market_session" ? form.startOffsetMin : null,
        stop_offset_min: form.scheduleKind === "market_session" ? form.stopOffsetMin : null,
        enabled: form.enabled,
      });
      toast.success("Schedule saved.");
      setEditing(false);
      setDraft(null);
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  async function toggleEnabled(next: boolean) {
    try {
      await setEnabled.mutateAsync(next);
      toast.success(
        next
          ? "Schedule is on. The strategy starts at the next planned time."
          : "Schedule paused. Nothing new will start from it.",
      );
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  if (scheduleQuery.isLoading) {
    return <Skeleton className="h-32 w-full rounded-md" />;
  }
  if (scheduleQuery.isError) {
    return (
      <Alert variant="destructive">
        <AlertTitle>Could not load the schedule</AlertTitle>
        <AlertDescription>{hostedErrorMessage(scheduleQuery.error)}</AlertDescription>
      </Alert>
    );
  }

  const showForm = !schedule || editing;

  return (
    <div className="flex flex-col gap-5">
      {schedule ? (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="flex items-center gap-2 text-sm font-semibold">
              <CalendarClockIcon className="size-4" aria-hidden />
              {scheduleCadenceLabel(schedule)}
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="outline" onClick={() => setEditing((value) => !value)}>
                {editing ? "Cancel" : "Edit schedule"}
              </Button>
              <Button
                size="sm"
                variant={schedule.enabled ? "outline" : "default"}
                onClick={() => toggleEnabled(!schedule.enabled)}
                disabled={setEnabled.isPending}
              >
                {setEnabled.isPending ? (
                  <Loader2Icon className="size-4 animate-spin" aria-hidden />
                ) : (
                  <PowerIcon className="size-4" aria-hidden />
                )}
                {schedule.enabled ? "Pause schedule" : "Resume schedule"}
              </Button>
            </div>
          </div>
          <dl className="grid gap-2 text-xs text-muted-foreground sm:grid-cols-2">
            <div>
              <dt className="font-medium text-foreground">State</dt>
              <dd data-testid="schedule-state">
                {schedule.enabled && !schedule.manually_paused ? "On" : "Paused"}
              </dd>
            </div>
            <div>
              <dt className="font-medium text-foreground">Next run</dt>
              <dd data-testid="schedule-next">
                {schedule.next_occurrence_at
                  ? sentenceCase(dayAndTime(schedule.next_occurrence_at, now))
                  : "No more dates"}
              </dd>
            </div>
            <div>
              <dt className="font-medium text-foreground">Last time</dt>
              <dd data-testid="schedule-last">
                {schedule.last_occurrence
                  ? `${occurrenceStatusLabel(schedule.last_occurrence.status)}, ${dayAndTime(
                      schedule.last_occurrence.due_at,
                      now,
                    )}${schedule.last_occurrence.skip_reason ? ` (${schedule.last_occurrence.skip_reason})` : ""}`
                  : "Nothing has run yet"}
              </dd>
            </div>
            <div>
              <dt className="font-medium text-foreground">Runs</dt>
              <dd>
                {environmentLabel(schedule.execution_mode)}, version {schedule.version_number ?? "not known"},{" "}
                {schedule.job_kind === "continuous" ? "keeps running" : "runs once and stops"}
              </dd>
            </div>
            <div className="sm:col-span-2">
              <dt className="font-medium text-foreground">If a run is missed</dt>
              <dd data-testid="schedule-policy">{schedulePolicyCopy(schedule)}</dd>
            </div>
          </dl>
          {!schedule.enabled ? (
            <p className="text-xs text-muted-foreground">
              Nothing starts while the schedule is paused. When you resume it, the strategy starts at the
              next planned time.
            </p>
          ) : null}
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          <p className="text-sm font-semibold">No schedule yet</p>
          <p className="text-xs text-muted-foreground">
            A schedule starts the strategy by itself at the time you choose. It does nothing while the strategy is switched off.
          </p>
        </div>
      )}

      {occurrencesQuery.data && occurrencesQuery.data.length > 0 ? (
        <div className="flex flex-col gap-2">
          <p className="text-sm font-medium">Earlier runs</p>
          <ul className="flex flex-col gap-1 text-xs text-muted-foreground">
            {occurrencesQuery.data.slice(0, 5).map((row) => (
              <li key={row.occurrence_key} className="flex flex-wrap items-center justify-between gap-2">
                <span>
                  {sentenceCase(dayAndTime(row.due_at, now))}: {occurrenceStatusLabel(row.status)}
                  {row.skip_reason ? ` (${row.skip_reason})` : ""}
                </span>
                <span>{row.fired_at ? `Started ${clockTime(row.fired_at)}` : ""}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {showForm ? (
        <div className="flex flex-col gap-4 rounded-lg border border-border/70 p-4">
          <div className="grid gap-4 md:grid-cols-2">
            <div className="grid gap-1.5">
              <Label htmlFor="schedule-kind">Repeats</Label>
              <Select
                value={form.scheduleKind}
                onValueChange={(value) =>
                  setForm((current) => ({
                    ...current,
                    scheduleKind: value as ScheduleForm["scheduleKind"],
                  }))
                }
              >
                <SelectTrigger id="schedule-kind" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(["daily", "weekly", "monthly", "calendar", "interval", "market_session"] as const).map((kind) => (
                    <SelectItem key={kind} value={kind}>
                      {scheduleKindLabel(kind)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            {form.scheduleKind === "interval" ? (
              <IntervalFields
                idPrefix="schedule-interval"
                draft={form}
                onChange={(change) => setForm((current) => ({ ...current, ...change }))}
              />
            ) : null}
            {form.scheduleKind !== "market_session" && form.scheduleKind !== "interval" ? (
              <div className="grid gap-1.5">
                <Label htmlFor="schedule-time">Time (24-hour, like 09:30)</Label>
                <Input
                  id="schedule-time"
                  value={form.atTime}
                  placeholder="09:30"
                  onChange={(event) => setForm((current) => ({ ...current, atTime: event.target.value }))}
                />
              </div>
            ) : null}
            {form.scheduleKind === "market_session" ? (
              <div className="grid gap-4 sm:grid-cols-2 md:col-span-2">
                <div className="grid gap-1.5">
                  <Label htmlFor="schedule-start-offset">Start, minutes after the market opens</Label>
                  <Input
                    id="schedule-start-offset"
                    inputMode="numeric"
                    value={String(form.startOffsetMin)}
                    onChange={(event) =>
                      setForm((current) => ({
                        ...current,
                        startOffsetMin: Number(event.target.value) || 0,
                      }))
                    }
                  />
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="schedule-stop-offset">Stop, minutes before the market closes</Label>
                  <Input
                    id="schedule-stop-offset"
                    inputMode="numeric"
                    value={String(form.stopOffsetMin)}
                    onChange={(event) =>
                      setForm((current) => ({
                        ...current,
                        stopOffsetMin: Number(event.target.value) || 0,
                      }))
                    }
                  />
                </div>
                <p className="text-xs text-muted-foreground sm:col-span-2">
                  Runs through every trading day and skips holidays.
                </p>
              </div>
            ) : null}
            {form.scheduleKind === "weekly" ? (
              <div className="grid gap-1.5">
                <Label htmlFor="schedule-weekday">Day of week</Label>
                <Select
                  value={String(form.weekday)}
                  onValueChange={(value) =>
                    setForm((current) => ({ ...current, weekday: Number(value) }))
                  }
                >
                  <SelectTrigger id="schedule-weekday" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {WEEKDAYS.map((label, index) => (
                      <SelectItem key={label} value={String(index)}>
                        {label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            ) : null}
            {form.scheduleKind === "monthly" ? (
              <div className="grid gap-1.5">
                <Label htmlFor="schedule-day">Day of month</Label>
                <Input
                  id="schedule-day"
                  inputMode="numeric"
                  value={String(form.dayOfMonth)}
                  onChange={(event) =>
                    setForm((current) => ({ ...current, dayOfMonth: Number(event.target.value) }))
                  }
                />
                <p className="text-xs text-muted-foreground">
                  A short month uses its last day (31 becomes 30 or 28).
                </p>
              </div>
            ) : null}
            {form.scheduleKind === "calendar" ? (
              <div className="grid gap-1.5 md:col-span-2">
                <Label htmlFor="schedule-dates">Dates (like 2026-12-14, separated by commas)</Label>
                <Input
                  id="schedule-dates"
                  value={form.calendarDates}
                  onChange={(event) =>
                    setForm((current) => ({ ...current, calendarDates: event.target.value }))
                  }
                />
              </div>
            ) : null}
          </div>

          <div className="flex flex-col gap-2">
            <p className="text-sm font-medium">Settings for these runs</p>
            <HostedParamInputs params={paramValues} idPrefix="schedule-param" />
          </div>

          <details>
            <summary className="w-fit cursor-pointer text-muted-foreground hover:text-foreground">Advanced</summary>
            <div className="mt-3 flex flex-col gap-4">
              <div className="grid gap-4 md:grid-cols-2">
            <div className="grid gap-1.5">
              <Label htmlFor="schedule-version">Version</Label>
              <Select
                value={selectedVersion?.version_id ?? ""}
                onValueChange={(value) => setForm((current) => ({ ...current, versionId: value }))}
              >
                <SelectTrigger id="schedule-version" className="w-full">
                  <SelectValue placeholder="Select a version" />
                </SelectTrigger>
                <SelectContent>
                  {versions.map((version) => (
                    <SelectItem key={version.version_id} value={version.version_id}>
                      Version {version.version}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="schedule-environment">Trades with</Label>
              <Select
                value={form.environment}
                onValueChange={(value) => setForm((current) => ({ ...current, environment: value }))}
              >
                <SelectTrigger id="schedule-environment" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {supportedExecutionModes(options).map((mode) => (
                    <SelectItem key={mode} value={mode}>
                      {environmentLabel(mode)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="schedule-timezone">Timezone</Label>
              <Select
                value={TIMEZONES.includes(form.timezone) ? form.timezone : "other"}
                onValueChange={(value) =>
                  setForm((current) => ({
                    ...current,
                    timezone: value === "other" ? current.timezone : value,
                  }))
                }
              >
                <SelectTrigger id="schedule-timezone" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {TIMEZONES.map((zone) => (
                    <SelectItem key={zone} value={zone}>
                      {zone}
                    </SelectItem>
                  ))}
                  <SelectItem value="other">Other…</SelectItem>
                </SelectContent>
              </Select>
              {!TIMEZONES.includes(form.timezone) ? (
                <Input
                  aria-label="Timezone name"
                  value={form.timezone}
                  placeholder="Asia/Kolkata"
                  onChange={(event) =>
                    setForm((current) => ({ ...current, timezone: event.target.value }))
                  }
                />
              ) : null}
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="schedule-jobkind">Each run</Label>
              <Select
                value={form.jobKind}
                onValueChange={(value) => setForm((current) => ({ ...current, jobKind: value }))}
              >
                <SelectTrigger id="schedule-jobkind" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(options?.job_kinds ?? ["finite", "continuous"]).map((kind) => (
                    <SelectItem key={kind} value={kind}>
                      {kind === "continuous" ? "Keeps running until stopped" : "Runs once and stops"}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
              </div>
          <div className="flex flex-col gap-2">
            <p className="text-sm font-medium">Market days</p>
            <div className="flex flex-wrap items-end gap-3">
              <div className="grid gap-1.5">
                <Label htmlFor="schedule-exchange">Exchange</Label>
                <Input
                  id="schedule-exchange"
                  className="w-28"
                  value={exchange}
                  onChange={(event) => setExchange(event.target.value.toUpperCase())}
                />
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="schedule-segment">Segment</Label>
                <Input
                  id="schedule-segment"
                  className="w-28"
                  value={segment}
                  onChange={(event) => setSegment(event.target.value.toUpperCase())}
                />
              </div>
            </div>
            {calendarQuery.isLoading ? (
              <p className="text-xs text-muted-foreground">Loading sessions…</p>
            ) : calendarQuery.isError ? (
              <p role="alert" className="text-xs text-warn" data-testid="calendar-unavailable">
                Market days could not be checked. {hostedErrorMessage(calendarQuery.error)}
              </p>
            ) : calendarQuery.data?.sessions.length === 0 ? (
              <p className="text-xs text-warn">The calendar lists no days for this exchange and segment.</p>
            ) : calendarQuery.data ? (
              <>
                <ul className="flex flex-col gap-1 text-xs text-muted-foreground tabular-nums" data-testid="calendar-sessions">
                  {calendarQuery.data.sessions.slice(0, 4).map((session) => (
                    <li key={session.session_date}>
                      {sentenceCase(dayName(session.session_date, now))}:{" "}
                      <span className={!session.verified ? "text-warn" : session.session_type === "SPECIAL" ? "font-medium text-foreground" : undefined}>
                        {sessionText(session)}
                      </span>
                    </li>
                  ))}
                </ul>
                <p className="text-xs text-muted-foreground">From the exchange calendar. Times are IST.</p>
              </>
            ) : null}
          </div>
            </div>
          </details>

          <div className="flex items-center gap-3">
            <Button onClick={save} disabled={saveSchedule.isPending}>
              {saveSchedule.isPending ? (
                <Loader2Icon className="size-4 animate-spin" aria-hidden />
              ) : (
                <PlayIcon className="size-4" aria-hidden />
              )}
              {schedule ? "Save schedule" : "Create schedule"}
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

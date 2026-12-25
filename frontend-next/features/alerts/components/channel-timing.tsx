"use client";

/** When one destination may be messaged, and whether it gets news about strategies. */

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SELECT_CLASS } from "@/features/alerts/components/rule-fields";
import { useAlertsChannelMutations } from "@/features/alerts/hooks/use-alerts-queries";
import { alertsErrorMessage } from "@/features/alerts/lib/errors";
import type { AlertsChannel, ChannelPreferences } from "@/features/alerts/types";

export const preferencesOf = (channel: AlertsChannel): ChannelPreferences =>
  (channel.destination?.preferences ?? {}) as ChannelPreferences;

/** Whether this destination ever keeps a normal message waiting. */
export const holdsMessages = (channel: AlertsChannel) =>
  Boolean(preferencesOf(channel).quiet_from || preferencesOf(channel).daily_at);

export function describeTiming(preferences: ChannelPreferences): string {
  return [
    preferences.daily_at ? `Normal messages once a day at ${preferences.daily_at}` : "Messages right away",
    preferences.quiet_from ? `quiet from ${preferences.quiet_from} to ${preferences.quiet_to}` : null,
    preferences.strategy === "all" ? "all strategy news" : preferences.strategy === "problems" ? "strategy failures" : null,
  ].filter(Boolean).join(" · ");
}

function TimeInput({ label, value, onChange }: Readonly<{ label: string; value: string; onChange: (next: string) => void }>) {
  return <Input type="time" aria-label={label} className="w-32 max-sm:h-11 max-sm:w-40" value={value} onChange={(event) => onChange(event.target.value)} />;
}

export function ChannelTiming({ channel, scope, onClose }: Readonly<{ channel: AlertsChannel; scope: string | null; onClose: () => void }>) {
  const saved = preferencesOf(channel);
  const [draft, setDraft] = useState<ChannelPreferences>(saved);
  const { prefer } = useAlertsChannelMutations(scope);
  const quiet = draft.quiet_from !== undefined;
  const daily = draft.daily_at !== undefined;
  return (
    <form
      aria-label={`When to message ${channel.name}`} className="flex w-full flex-col gap-3 border-t pt-3 text-sm"
      onSubmit={(event) => {
        event.preventDefault();
        prefer.mutate({ channelId: channel.channel_id, preferences: draft }, { onSuccess: onClose });
      }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-2 max-sm:min-h-11">
          <input
            type="checkbox" className="size-4 accent-current" checked={quiet}
            onChange={(event) => setDraft({ ...draft, quiet_from: event.target.checked ? "22:00" : undefined, quiet_to: event.target.checked ? "07:00" : undefined })}
          />
          Quiet hours
        </label>
        {quiet ? (
          <>
            from <TimeInput label="Quiet from" value={draft.quiet_from ?? ""} onChange={(quiet_from) => setDraft({ ...draft, quiet_from })} />
            to <TimeInput label="Quiet to" value={draft.quiet_to ?? ""} onChange={(quiet_to) => setDraft({ ...draft, quiet_to })} />
          </>
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-2 max-sm:min-h-11">
          <input
            type="checkbox" className="size-4 accent-current" checked={daily}
            onChange={(event) => setDraft({ ...draft, daily_at: event.target.checked ? "18:00" : undefined })}
          />
          One message a day for normal alerts
        </label>
        {daily ? <>at <TimeInput label="Daily message at" value={draft.daily_at ?? ""} onChange={(daily_at) => setDraft({ ...draft, daily_at })} /></> : null}
      </div>
      <label className="flex flex-wrap items-center gap-2">
        News about strategies
        <select
          className={SELECT_CLASS} value={draft.strategy ?? "off"}
          onChange={({ target }) => setDraft({ ...draft, strategy: target.value as ChannelPreferences["strategy"] })}
        >
          <option value="off">none</option>
          <option value="problems">only when a run fails</option>
          <option value="all">every start, stop and failure</option>
        </select>
      </label>
      <p className="text-xs text-muted-foreground">
        Times are in India. Messages that wait arrive together as one. Urgent alerts and strategy failures always arrive right away.
        Messages already waiting keep their time.
      </p>
      {prefer.error ? <p role="alert" className="text-loss">{alertsErrorMessage(prefer.error, "This could not be saved.")}</p> : null}
      <div className="flex gap-2">
        <Button size="sm" className="max-sm:h-11" disabled={prefer.isPending}>{prefer.isPending ? "Saving…" : "Save times"}</Button>
        <Button type="button" size="sm" variant="ghost" className="max-sm:h-11" onClick={onClose}>Cancel</Button>
      </div>
    </form>
  );
}

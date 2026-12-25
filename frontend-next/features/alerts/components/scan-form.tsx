"use client";

/** One form for a new scan and for changing a saved one. Trying it stores and sends nothing. */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { activateAlertsWorkflow, createAlertsWorkflow, patchAlertsWorkflow, triggerAlertsScreenerRun } from "@/features/alerts/api";
import { AlertsPageHeader } from "@/features/alerts/components/alerts-page-header";
import { holdsMessages } from "@/features/alerts/components/channel-timing";
import { Choices, SELECT_CLASS } from "@/features/alerts/components/rule-fields";
import { PeriodSuggestions, RuleList, RulePicker, ValuePicker } from "@/features/alerts/components/scan-rules";
import { ScanTrial } from "@/features/alerts/components/scan-trial";
import { UniverseTargetingEditor } from "@/features/alerts/components/universe-targeting-editor";
import { describeSchedule } from "@/features/alerts/components/watching-list";
import { alertsKeys } from "@/features/alerts/hooks/keys";
import { useAlertsCapabilities, useAlertsChannels } from "@/features/alerts/hooks/use-alerts-queries";
import { alertsErrorMessage } from "@/features/alerts/lib/errors";
import {
  OPTION_READY_MADE,
  READY_MADE,
  applyReadyMade,
  emptyScan,
  isOptionScan,
  scanIssues,
  scanToDocument,
  suggestedScanName,
  type CandleSize,
  type ScanDraft,
} from "@/features/alerts/lib/scan";
import { screenerLinks } from "@/features/alerts/lib/screener-links";
import { useDirtyGuard } from "@/features/alerts/lib/use-dirty-guard";
import type { AlertsCapabilities } from "@/features/alerts/types";
import { newIdempotencyKey } from "@/lib/ids";

type Editing = { workflowId: string; revision: number; name: string };
type Failure = { text: string; href?: string; action?: string };

const DAILY = { every: "1d", at: "session_close" };
const REPEATS = [["5m", "every 5 minutes in market hours"], ["15m", "every 15 minutes in market hours"], ["1h", "every hour in market hours"]] as const;
/** "15m" as written, "900s" as stored. */
const REPEAT_SECONDS: Record<string, string> = { "5m": "300s", "15m": "900s", "1h": "3600s" };
const repeatOf = (schedule: ScanDraft["schedule"]) =>
  schedule && !schedule.at ? REPEATS.find(([every]) => schedule.every === every || schedule.every === REPEAT_SECONDS[every])?.[0] : undefined;
const scheduleKey = (schedule: ScanDraft["schedule"]) => (schedule ? `${schedule.every}|${schedule.at}` : "");
const isDaily = (schedule: ScanDraft["schedule"]) => schedule?.at === "session_close" && ["1d", "86400s"].includes(schedule.every);

function Section({ title, about, children }: Readonly<{ title: string; about?: string; children: React.ReactNode }>) {
  return (
    <section aria-label={title} className="flex min-w-0 flex-col gap-3 border-t pt-5">
      <div>
        <h2 className="text-base font-semibold">{title}</h2>
        {about ? <p className="text-sm text-muted-foreground">{about}</p> : null}
      </div>
      {children}
    </section>
  );
}

function Rules({ draft, setDraft, capabilities }: Readonly<{
  draft: ScanDraft; setDraft: (next: ScanDraft) => void; capabilities: AlertsCapabilities;
}>) {
  const [extra, setExtra] = useState({ some: draft.some.length > 0, none: draft.none.length > 0 });
  const showSome = extra.some || draft.some.length > 0;
  const showNone = extra.none || draft.none.length > 0;
  const empty = !draft.must.length && !draft.some.length;
  const options = isOptionScan(draft);
  const place = options ? "option" as const : "day" as const;
  const sizes = Object.entries(capabilities.scan_timeframes ?? {});

  return (
    <Section title="Rules" about={options
      ? "Checked on the samples of the nearest expiry recorded every 5 minutes. Changes are since the day’s first sample."
      : draft.live ? "Checked on daily candles, with today’s price so far as the latest one." : "Checked on completed daily candles."}>
      {!options && sizes.length ? (
        <label className="flex w-fit items-start gap-2 text-sm max-sm:min-h-11">
          <input type="checkbox" className="mt-0.5 size-4 accent-current" checked={draft.live} onChange={(event) => setDraft({ ...draft, live: event.target.checked })} />
          <span>
            Use today’s price so far
            <span className="block text-xs text-muted-foreground">In market hours. Volume is only what has traded until then, and a match can disappear before the close.</span>
          </span>
        </label>
      ) : null}
      {empty ? (
        <div>
          <h3 className="text-sm font-medium">Start from a ready-made scan</h3>
          <ul className="mt-1 grid sm:grid-cols-2 sm:gap-x-4 lg:grid-cols-3">
            {(options ? OPTION_READY_MADE : READY_MADE).filter((ready) => !(ready.live && !sizes.length)).map((ready) => (
              <li key={ready.title}>
                <button
                  type="button" onClick={() => setDraft(applyReadyMade(draft, ready, capabilities.features))}
                  className="flex h-full w-full flex-col justify-start rounded-md px-2 py-2.5 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <span className="block text-sm font-medium">{ready.title}</span>
                  <span className="block text-xs text-muted-foreground">{ready.about}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <div className="flex flex-col gap-2">
        {draft.must.length ? <h3 className="text-sm font-medium">All of these must be true</h3> : null}
        <RuleList label="Required rules" place={place} rules={draft.must} capabilities={capabilities} onChange={(must) => setDraft({ ...draft, must })} />
        <RulePicker place={place} capabilities={capabilities} onPick={(rule) => setDraft({ ...draft, must: [...draft.must, rule] })}>
          {empty ? "Choose your own rule" : "Add a rule"}
        </RulePicker>
      </div>
      {showSome ? (
        <div className="flex flex-col gap-2">
          <label className="flex flex-wrap items-center gap-2 text-sm font-medium">
            At least
            <Input
              type="number" inputMode="numeric" aria-label="How many of these" className="w-20 px-2 max-sm:h-11" min={1} max={Math.max(1, draft.some.length)}
              value={Number.isFinite(draft.atLeast) ? draft.atLeast : ""}
              onChange={(event) => setDraft({ ...draft, atLeast: event.target.value === "" ? Number.NaN : Number(event.target.value) })}
            />
            of these must be true
          </label>
          <RuleList
            label="Optional rules" place={place} rules={draft.some} capabilities={capabilities}
            onChange={(some) => setDraft({ ...draft, some, atLeast: Math.max(1, Math.min(draft.atLeast || 1, some.length)) })}
          />
          <RulePicker place={place} capabilities={capabilities} onPick={(rule) => setDraft({ ...draft, some: [...draft.some, rule] })}>Add to this group</RulePicker>
        </div>
      ) : null}
      {showNone ? (
        <div className="flex flex-col gap-2">
          <h3 className="text-sm font-medium">None of these may be true</h3>
          <RuleList label="Ruled out" place={place} rules={draft.none} capabilities={capabilities} onChange={(none) => setDraft({ ...draft, none })} />
          <RulePicker place={place} capabilities={capabilities} onPick={(rule) => setDraft({ ...draft, none: [...draft.none, rule] })}>Add to this group</RulePicker>
        </div>
      ) : null}
      {!empty && (!showSome || !showNone) ? (
        <div className="flex flex-wrap gap-2">
          {!showSome ? <Button type="button" size="sm" variant="ghost" className="max-sm:h-11" onClick={() => setExtra({ ...extra, some: true })}>Score by several rules</Button> : null}
          {!showNone ? <Button type="button" size="sm" variant="ghost" className="max-sm:h-11" onClick={() => setExtra({ ...extra, none: true })}>Rule stocks out</Button> : null}
        </div>
      ) : null}
      {draft.inside.rules.length || (!options && !empty && sizes.length) ? (
        <div className="flex flex-col gap-2 border-t pt-4">
          <h3 className="text-sm font-medium">Then, within the day</h3>
          <p className="text-xs text-muted-foreground">
            Checked on finished candles, for the 60 best-ranked stocks that meet the rules above. Each stock takes about half a second.
          </p>
          {draft.inside.rules.length ? (
            <label className="flex w-fit items-center gap-2 text-sm">
              Candles
              <select
                aria-label="Candles within the day" className={SELECT_CLASS} value={draft.inside.size}
                onChange={({ target }) => setDraft({ ...draft, inside: { ...draft.inside, size: target.value as CandleSize } })}
              >
                {sizes.map(([size, words]) => <option key={size} value={size}>{words}</option>)}
              </select>
            </label>
          ) : null}
          <RuleList
            label="Rules within the day" place="inside" rules={draft.inside.rules} capabilities={capabilities}
            onChange={(rules) => setDraft({ ...draft, inside: { ...draft.inside, rules } })}
          />
          <RulePicker place="inside" capabilities={capabilities} onPick={(rule) => setDraft({ ...draft, inside: { ...draft.inside, rules: [...draft.inside.rules, rule] } })}>
            Add a rule within the day
          </RulePicker>
        </div>
      ) : null}
      <PeriodSuggestions />
    </Section>
  );
}

/** Joins and leaves only. Other stored messages are kept whole. */
function Messages({ draft, setDraft, scope }: Readonly<{ draft: ScanDraft; setDraft: (next: ScanDraft) => void; scope: string | null }>) {
  const channels = (useAlertsChannels(scope).data?.channels ?? []).filter((channel) => channel.enabled);
  const simple = draft.messages.filter((item) => item.trigger === "entry" || item.trigger === "exit");
  const chosen = String((simple[0]?.channels as string[] | undefined)?.[0] ?? channels[0]?.name ?? "");
  const others = draft.messages.length - simple.length;
  const several = simple.some((item) => (item.channels as string[] | undefined)?.length !== 1 || (item.channels as string[])[0] !== chosen);

  const toggle = (trigger: "entry" | "exit", on: boolean) => setDraft({
    ...draft,
    messages: on
      ? [...draft.messages, { id: draft.messages.some((item) => item.id === trigger) ? `${trigger}-list` : trigger, trigger, channels: [chosen] }]
      : draft.messages.filter((item) => item.trigger !== trigger),
  });
  if (!channels.length && !draft.messages.length) {
    return <p className="text-sm text-muted-foreground">No messages: no phone destination is set up. Results stay in the app.</p>;
  }
  return (
    <div className="flex flex-col gap-2 text-sm">
      {([["entry", `Message me when a ${isOptionScan(draft) ? "contract" : "stock"} joins the list`], ["exit", `Message me when a ${isOptionScan(draft) ? "contract" : "stock"} leaves the list`]] as const).map(([trigger, text]) => (
        <label key={trigger} className="flex w-fit items-center gap-2 max-sm:min-h-11">
          <input
            type="checkbox" className="size-4 accent-current" checked={simple.some((item) => item.trigger === trigger)}
            disabled={!chosen} onChange={(event) => { if (chosen) toggle(trigger, event.target.checked); }}
          />
          {text}
        </label>
      ))}
      {simple.length && channels.length > 1 && !several ? (
        <label className="flex items-center gap-2">
          Send to
          <select
            className={SELECT_CLASS} value={chosen}
            onChange={({ target }) => setDraft({ ...draft, messages: draft.messages.map((item) => (simple.includes(item) ? { ...item, channels: [target.value] } : item)) })}
          >
            {channels.map((channel) => <option key={channel.name} value={channel.name}>{channel.name}</option>)}
          </select>
        </label>
      ) : null}
      {simple.length && (simple.some((item) => item.urgent) || channels.some((channel) => channel.name === chosen && holdsMessages(channel))) ? (
        <label className="flex w-fit items-center gap-2 max-sm:min-h-11">
          <input
            type="checkbox" className="size-4 accent-current" checked={simple.every((item) => item.urgent === true)}
            onChange={({ target }) => setDraft({ ...draft, messages: draft.messages.map((item) => {
              if (!simple.includes(item)) return item;
              const next = { ...item, urgent: true };
              return target.checked ? next : Object.fromEntries(Object.entries(next).filter(([key]) => key !== "urgent")) as typeof item;
            }) })}
          />
          Urgent: send it right away, also in quiet hours
        </label>
      ) : null}
      {simple.length ? <p className="text-xs text-muted-foreground">The first full run sends nothing. It records what already matches.</p> : null}
      {others ? <p className="text-xs text-muted-foreground">{others} other {others === 1 ? "message" : "messages"} from this scan stay as they are.</p> : null}
    </div>
  );
}

export function ScanForm({ scope, initial, editing }: Readonly<{ scope: string | null; initial?: ScanDraft; editing?: Editing }>) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { classic, scopeQuery } = screenerLinks(scope);
  const capabilitiesQuery = useAlertsCapabilities(scope);
  const capabilities = capabilitiesQuery.data?.capabilities;
  const [draft, setDraft] = useState<ScanDraft>(() => initial ?? emptyScan());
  const [start] = useState(() => JSON.stringify(draft));
  const [keys] = useState(() => ({ create: newIdempotencyKey("screener"), run: newIdempotencyKey("screener-run") }));
  const [failure, setFailure] = useState<Failure | null>(null);
  const { attemptExit, dialog } = useDirtyGuard(JSON.stringify(draft) !== start);

  const features = capabilities?.features ?? {};
  const suggested = capabilities ? suggestedScanName(draft, features) : "";
  const full = { ...draft, name: draft.name.trim() || suggested };
  const issues = capabilities ? scanIssues(draft, features) : [];
  const document = scanToDocument(full);
  const back = editing ? `/alerts/screeners/${editing.workflowId}${scopeQuery}` : classic;

  const save = useMutation({
    mutationFn: async (): Promise<{ href: string } | Failure> => {
      if (editing) {
        const patched = await patchAlertsWorkflow(editing.workflowId, { document, expected_revision: editing.revision }, scope);
        await activateAlertsWorkflow(editing.workflowId, { revision: patched.revision ?? editing.revision + 1, scope, keepState: true });
        return { href: back };
      }
      const created = await createAlertsWorkflow({ name: full.name, document, idempotency_key: keys.create }, scope);
      const href = `/alerts/screeners/${created.workflow_id}${scopeQuery}`;
      try {
        await activateAlertsWorkflow(created.workflow_id, { scope });
      } catch (error) {
        // It is saved; saving again would make a second one.
        return { text: `The scan is saved but could not be switched on. ${alertsErrorMessage(error, "The change was refused.")}`, href, action: "Open the scan" };
      }
      try {
        await triggerAlertsScreenerRun(created.workflow_id, { idempotencyKey: keys.run, scope });
      } catch (error) {
        return { text: `The scan is saved but its first run did not start. ${alertsErrorMessage(error, "Try again from its page.")}`, href, action: "Open the scan" };
      }
      return { href };
    },
    onMutate: () => setFailure(null),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: alertsKeys.all }),
    onSuccess: (result) => { if ("text" in result) setFailure(result); else if (result.href) router.push(result.href); },
    onError: (error) => setFailure(
      (error as { status?: number } | null)?.status === 409 && editing
        ? { text: "This scan was changed somewhere else. Your changes here are not saved.", href: back, action: "See the saved scan" }
        : { text: alertsErrorMessage(error, "The scan could not be saved.") },
    ),
  });

  if (capabilitiesQuery.isLoading) return <Skeleton className="h-96 w-full rounded-lg" />;
  if (!capabilities) {
    return (
      <div role="alert" className="flex flex-col items-start gap-2 py-4">
        <p className="font-medium">Could not load the scan options</p>
        <p className="text-sm text-muted-foreground">{alertsErrorMessage(capabilitiesQuery.error, "The app did not answer.")}</p>
        <Button size="sm" variant="outline" onClick={() => void capabilitiesQuery.refetch()}>Try again</Button>
      </div>
    );
  }
  const saved = failure?.href && !editing;

  return (
    <div className="flex min-w-0 flex-col gap-6 pb-8">
      <div>
        <AlertsPageHeader backHref={back} onBack={attemptExit} trail={[{ label: editing ? editing.name : "Screeners", href: back }, { label: editing ? "Change scan" : "New scan" }]} />
        <h1 className="mt-3 text-xl font-semibold tracking-tight">{editing ? "Change scan" : "New scan"}</h1>
      </div>

      <section aria-label="Stocks" className="flex min-w-0 flex-col gap-3">
        <h2 className="text-base font-semibold">Stocks to check</h2>
        {draft.instruments.length ? (
          <p className="text-sm">
            {draft.instruments.length} chosen one by one: {draft.instruments.slice(0, 5).map((key) => key.split(":").pop()).join(", ")}{draft.instruments.length > 5 ? " and more" : ""}.{" "}
            <button type="button" className="underline" onClick={() => setDraft({ ...draft, instruments: [], universe: draft.universe.union.length ? draft.universe : emptyScan().universe })}>
              Use a stock list instead
            </button>
          </p>
        ) : null}
        {draft.universe.union.length ? (
          <UniverseTargetingEditor
            scope={scope} value={draft.universe}
            onChange={(universe) => {
              const next = { ...draft, universe };
              const options = isOptionScan(next);
              // The two kinds of scan share no values, so the ranking follows the list.
              setDraft(options === isOptionScan(draft) ? next : {
                ...next, live: options ? false : next.live,
                rank: { ...next.rank, by: { kind: "field", name: options ? "option.oi_change_pct" : "change_pct" } },
              });
            }}
          />
        ) : null}
      </section>

      <Rules draft={draft} setDraft={setDraft} capabilities={capabilities} />

      <Section title="Order">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Choices
            label="Order" value={draft.rank.direction} onChange={(direction) => setDraft({ ...draft, rank: { ...draft.rank, direction: direction as "asc" | "desc" } })}
            options={[{ value: "desc", label: "Highest first" }, { value: "asc", label: "Lowest first" }]}
          />
          <ValuePicker label="Rank by" place={isOptionScan(draft) ? "option" : "day"} value={draft.rank.by} capabilities={capabilities} onChange={(by) => setDraft({ ...draft, rank: { ...draft.rank, by } })} />
        </div>
        <label className="flex flex-wrap items-center gap-2 text-sm">
          Keep the first
          <Input
            type="number" inputMode="numeric" aria-label="Stocks to keep" className="w-24 max-sm:h-11" min={1} max={1000}
            value={Number.isFinite(draft.topN) ? draft.topN : ""}
            onChange={(event) => setDraft({ ...draft, topN: event.target.value === "" ? Number.NaN : Number(event.target.value) })}
          />
          {isOptionScan(draft) ? "contracts" : "stocks"}
        </label>
      </Section>

      <ScanTrial document={document} ready={!issues.length} name={full.name} scope={scope} draft={draft} />

      <Section title="Save">
        <div className="flex max-w-xl flex-col gap-1">
          <Label htmlFor="scan-name">Name</Label>
          <Input id="scan-name" className="max-sm:h-11" maxLength={120} value={draft.name} placeholder={suggested || "Named from your rules"} onChange={(event) => setDraft({ ...draft, name: event.target.value })} />
        </div>
        <label className="flex flex-wrap items-center gap-2 text-sm">
          Run it
          <select
            aria-label="Run it" className={SELECT_CLASS} value={repeatOf(draft.schedule) ?? scheduleKey(draft.schedule)}
            onChange={({ target }) => setDraft({
              ...draft,
              schedule: target.value === scheduleKey(DAILY) ? DAILY : target.value === "" ? null
                : REPEATS.some(([every]) => every === target.value) ? { every: target.value, at: "" } : draft.schedule,
            })}
          >
            <option value="">only when I ask</option>
            <option value={isDaily(draft.schedule) ? scheduleKey(draft.schedule) : scheduleKey(DAILY)}>every trading day after the close</option>
            {REPEATS.map(([every, words]) => <option key={every} value={every}>{words}</option>)}
            {draft.schedule && !isDaily(draft.schedule) && !repeatOf(draft.schedule) ? <option value={scheduleKey(draft.schedule)}>as saved: {describeSchedule(draft.schedule).toLowerCase()}</option> : null}
          </select>
        </label>
        {repeatOf(draft.schedule) && !draft.live && !draft.inside.rules.length && !isOptionScan(draft) ? (
          <p className="text-sm text-warn">Completed daily candles change once a day. Turn on today’s price so far, or run it after the close.</p>
        ) : null}
        <Messages draft={draft} setDraft={setDraft} scope={scope} />
        {issues.length ? <ul role="status" className="flex flex-col gap-1 text-sm text-muted-foreground">{issues.map((issue) => <li key={issue}>{issue}</li>)}</ul> : null}
        {failure ? (
          <p role="alert" className="text-sm text-loss">{failure.text} {failure.href ? <Link className="underline" href={failure.href}>{failure.action}</Link> : null}</p>
        ) : null}
        <div className="flex flex-wrap items-center gap-3">
          <Button type="button" className="max-sm:h-11" disabled={issues.length > 0 || save.isPending || Boolean(saved)} onClick={() => save.mutate()}>
            {save.isPending ? "Saving…" : editing ? "Save changes" : "Save and run"}
          </Button>
          {editing ? <p className="text-xs text-muted-foreground">Changed rules start a new comparison: the next full run sends nothing.</p> : null}
        </div>
      </Section>
      {dialog}
    </div>
  );
}

"use client";

/**
 * The one alert form, for creating and editing.
 *
 * It reads top to bottom: what to watch, when to tell, how often, and where to
 * send it, then one sentence saying exactly what will be saved. Everything
 * uncommon is under Advanced, and a definition the form cannot show is edited as
 * text on the same page instead of being silently trimmed.
 *
 * Nothing here re-implements server authority: options come from the server's
 * capabilities, and the server checks the definition while it is being written
 * and again on save.
 */

import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useMemo, useState, type ReactNode } from "react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { AdvancedDefinitionEditor } from "@/features/alerts/components/advanced-definition-editor";
import { AlertsPageHeader } from "@/features/alerts/components/alerts-page-header";
import { ConditionEditor } from "@/features/alerts/components/condition-editor";
import { holdsMessages } from "@/features/alerts/components/channel-timing";
import { InstrumentPicker } from "@/features/alerts/components/instrument-picker";
import { Choices, RuleFields, SELECT_CLASS, ruleKind } from "@/features/alerts/components/rule-fields";
import { UniverseTargetingEditor } from "@/features/alerts/components/universe-targeting-editor";
import { OptionsPicker, PositionPicker, WatchRuleFields, useWatchablePositions } from "@/features/alerts/components/watch-fields";
import {
  activateAlertsWorkflow,
  createAlertsWorkflow,
  fetchAlertsUniverse,
  fetchAlertsWorkflow,
  patchAlertsWorkflow,
  validateAlertsWorkflow,
  watchAlertsWorkflowAgain,
} from "@/features/alerts/api";
import { alertsKeys } from "@/features/alerts/hooks/keys";
import { useAlertsCapabilities, useAlertsChannels } from "@/features/alerts/hooks/use-alerts-queries";
import { useDefinitionValidation } from "@/features/alerts/hooks/use-definition-validation";
import { useMarketQuote, useQuotePresentation } from "@/features/alerts/hooks/use-market-stream";
import {
  OPERATOR_LABELS,
  type AlertDraft,
  type AlertTriggerDraft,
  type Condition,
  type Operand,
  buildDocument,
  exchangeOf,
  levelOnlyWarning,
  watchesNumber,
  type AlertTargeting,
} from "@/features/alerts/lib/authoring";
import { alertsErrorMessage } from "@/features/alerts/lib/errors";
import {
  EVALUATION_OPTIONS,
  FREQUENCY_OPTIONS,
  applyFrequency,
  describeFrequency,
  describeTarget,
  formatPercent,
  formatPrice,
  frequencyOf,
  inferSession,
  isPriceLevel, isTodaysChange,
  needsTimeframe,
  suggestName,
  summarizeAlert,
  timeframeOptions,
  type FrequencyChoice,
} from "@/features/alerts/lib/plain-language";
import { describeWatchRule, findPosition, newWatchRule, optionMeasure, watchRuleIssue } from "@/features/alerts/lib/watch";
import type { LifecycleState } from "@/features/alerts/lib/status";
import type { AlertsCapabilities } from "@/features/alerts/types";
import { useDirtyGuard } from "@/features/alerts/lib/use-dirty-guard";
import { newIdempotencyKey } from "@/lib/ids";

const LEVEL_OPERATORS = [
  "crosses_above",
  "crosses_below",
  "gt",
  "lt",
  "gte",
  "lte",
  "rises_pct",
  "falls_pct",
];

/** A missing operand, and the row the operator has to touch to fix it. */
type EditorIssue = { message: string; anchor: string };

/**
 * What is missing from one condition's right side.
 *
 * The right side is what the rule compares against, and it can be a level, a
 * bar field or an indicator. Only a level has a value to type, so asking for
 * "the value this alert compares against" made a complete
 * indicator-vs-indicator rule impossible to save.
 *
 * `placeholder` marks the untouched level a brand-new alert opens with: nobody
 * entered that 0, and a meaningless rule must not look ready.
 */
function rightSideIssue(
  condition: Condition,
  placeholder: boolean,
  features: AlertsCapabilities["features"] | undefined,
): string | null {
  const right = condition.right;
  if (right.kind === "field") {
    return right.name.trim() === "" ? "choose the bar field it compares against" : null;
  }
  if (right.kind === "indicator") {
    if (right.name.trim() === "") return "choose the indicator it compares against";
    if (!features?.[right.name]?.params?.period) return null;
    return Number.isFinite(right.period) ? null : "enter the indicator's period";
  }
  return placeholder || !Number.isFinite(right.value) ? "enter the number it compares with" : null;
}

/** Exchanges where everything traded is a contract with an expiry date. */
const DATED_EXCHANGES = new Set(["NFO", "BFO", "MCX", "CDS", "BCD"]);

/** The first rule has its own fields, so what is missing is asked for in their words. */
function firstRuleIssue(
  condition: Condition,
  placeholder: boolean,
  features: AlertsCapabilities["features"] | undefined,
): string | null {
  if (condition.op === "") return "Choose the direction: up or down.";
  for (const side of [condition.left, condition.right]) {
    if (side.kind === "indicator" && features?.[side.name]?.params?.period && !Number.isFinite(side.period)) {
      return "Enter the indicator’s period.";
    }
  }
  const problem = rightSideIssue(condition, placeholder, features);
  if (!problem) {
    const right = condition.right;
    if (isTodaysChange(condition) && right.kind === "constant" && right.value === 0) return "Enter a number above zero.";
    const positive = isPriceLevel(condition) || condition.op.endsWith("_pct");
    return positive && right.kind === "constant" && right.value <= 0 ? "Enter a number above zero." : null;
  }
  if (condition.right.kind !== "constant") return `Rule: ${problem}.`;
  if (condition.op.endsWith("_pct") || isTodaysChange(condition)) return "Enter the percentage.";
  return isPriceLevel(condition) ? "Enter the price." : "Enter the number to compare with.";
}

type Outcome =
  | { kind: "draft-saved"; workflowId: string }
  | { kind: "activation-failed"; workflowId: string; reason: string }
  | { kind: "conflict"; reason?: string };

export type UnifiedEditorMode =
  | { kind: "create" }
  | {
      kind: "edit";
      workflowId: string;
      expectedRevision: number;
      baseDocument: Record<string, unknown> | null;
      workflowName: string;
      yaml?: string | null;
      /** Decides what saving does: a running or paused alert stays as it is. */
      state?: LifecycleState;
    };

export function UnifiedAlertEditor({
  scope,
  mode,
  initialDraft,
  conversionError,
}: {
  scope: string | null;
  mode: UnifiedEditorMode;
  initialDraft: AlertDraft;
  /** Set when the stored document cannot be represented structurally. */
  conversionError?: string;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const isEdit = mode.kind === "edit";
  const capabilitiesQuery = useAlertsCapabilities(scope);
  const channelsQuery = useAlertsChannels(scope);

  const [draft, setDraft] = useState<AlertDraft>(initialDraft);
  const [view, setView] = useState<"form" | "code">(conversionError ? "code" : "form");
  const [nameTouched, setNameTouched] = useState(Boolean(initialDraft.name));
  const [expectedRevision, setExpectedRevision] = useState(
    isEdit ? mode.expectedRevision : 1,
  );
  // The merge target for a structured save: a conflict reload replaces it with
  // the newer revision so the next save is based on what is actually stored.
  const [baseDocument, setBaseDocument] = useState<Record<string, unknown> | null>(
    mode.kind === "edit" ? mode.baseDocument : null,
  );
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [idempotencyKey] = useState(() => newIdempotencyKey("alert"));
  // A stored alert that uses the uncommon controls opens with them in view.
  const [moreOpen, setMoreOpen] = useState(() => usesAdvanced(initialDraft));
  // A brand-new alert opens with a placeholder level of 0 that nobody entered,
  // and the value alone cannot say whether it was typed. The first render's
  // operands are captured and compared — the same first-render snapshot the
  // dirty guard uses — so an untouched placeholder is never read as a target.
  const [initialRightOperands] = useState(() =>
    initialDraft.conditions.map((condition) => condition.right),
  );

  const capabilities = capabilitiesQuery.data?.capabilities;
  const enabledChannels = (channelsQuery.data?.channels ?? []).filter((channel) => channel.enabled);
  // Sending anywhere is a choice, never a default. A stored destination that was
  // since turned off stays visible, because it is still part of this alert.
  const channels = draft.alert.channels;
  const missingChannels = channels.filter((name) => !enabledChannels.some((channel) => channel.name === name));

  const targetingUniverse = draft.targeting === "universe";
  // A calculated number: options together, or one of the open positions.
  const numeric = watchesNumber(draft.targeting);
  const watch = numeric ? draft.watch ?? null : null;
  const positionsQuery = useWatchablePositions(scope, draft.targeting === "position");
  const positions = positionsQuery.data?.positions ?? [];
  const position = findPosition(watch, positions);
  const primaryInstrument = targetingUniverse || numeric ? "" : (draft.instruments[0] ?? "");
  const single = !targetingUniverse && !numeric && draft.instruments.length === 1;

  // Live price for the instrument being configured. Multi-instrument and
  // universe alerts never pretend one price speaks for the whole definition.
  const { quote, status } = useMarketQuote(single ? primaryInstrument : null);
  const presentation = useQuotePresentation(quote, status);

  const universeProbe = useQuery({
    queryKey: ["alerts", "editor-universe-probe", scope, targetingUniverse ? draft.universe.union[0]?.name ?? "" : ""],
    queryFn: () => fetchAlertsUniverse(draft.universe.union[0]?.name ?? "", scope),
    enabled: Boolean(scope && targetingUniverse && draft.universe.union[0]?.name),
    staleTime: 5 * 60_000,
  });

  const inference = useMemo(() => {
    if (!capabilities) return { session: "", exchange: "", error: null };
    if (targetingUniverse) {
      const members = universeProbe.data?.latest_members ?? [];
      const exchanges = new Set(members.map((key) => exchangeOf(String(key))));
      if (exchanges.size === 1) {
        const single = inferSession(`X:${[...exchanges][0]}`, capabilities.session_exchanges);
        return { ...single, exchange: [...exchanges][0] };
      }
      if (members.length > 1) {
        return {
          session: "",
          exchange: "",
          error:
            "This list covers more than one exchange, so it cannot be checked in one trading session. Use a list from a single exchange.",
        };
      }
      return { session: "", exchange: "", error: null };
    }
    // Every contract a calculated number is made of trades in one session.
    return inferSession(numeric ? "NFO:" : primaryInstrument, capabilities.session_exchanges);
  }, [capabilities, targetingUniverse, numeric, universeProbe.data, primaryInstrument]);

  const instrumentLabel = targetingUniverse
    ? draft.universe.union[0]?.name ?? ""
    : draft.instruments.map((key) => key.split(":").slice(1).join(":")).slice(0, 3).join(", ") +
      (draft.instruments.length > 3 ? ` and ${draft.instruments.length - 3} more` : "");
  const firstCondition = draft.conditions[0];

  const isPlaceholderTarget = (index: number, right: Operand): boolean => {
    if (mode.kind !== "create") return false;
    if (right.kind !== "constant" || right.value !== 0) return false;
    const initial = initialRightOperands[index];
    // A row the operator adds opens as the same untouched 0.
    if (!initial) return true;
    return initial.kind === "constant" && initial.value === 0;
  };

  // Alert conditions stay crossing/level/percentage. `breaks_prev_high` and
  // `within` are screener vocabulary, and offering them here would promise
  // behaviour the alert compiler does not have.
  const alertOperators = Object.fromEntries(
    LEVEL_OPERATORS.filter((op) => op in OPERATOR_LABELS).map((op) => [
      op,
      capabilities?.operators[op] ?? null,
    ]),
  );

  const operator = firstCondition?.op ?? "";
  const operatorText = OPERATOR_LABELS[operator] ?? operator;

  // The level the rest of the page explains. The price ladder, the preview
  // sentence and the rearm direction only mean something when the rule compares
  // against a level, so an operand on the right leaves them nothing to say.
  const priceRule = !numeric && firstCondition && isPriceLevel(firstCondition);
  const targetValue =
    priceRule && firstCondition.right.kind === "constant" &&
    Number.isFinite(firstCondition.right.value) &&
    !isPlaceholderTarget(0, firstCondition.right)
      ? firstCondition.right.value
      : null;

  const watchRule = watch && firstCondition ? describeWatchRule(watch, firstCondition, position) : "";
  const effectiveName =
    nameTouched && draft.name.trim()
      ? draft.name
      : numeric ? watchRule.slice(0, 120)
      : suggestName(instrumentLabel, operatorText, targetValue, firstCondition);

  const target = describeTarget(targetValue, presentation.price, operator);

  // What gets validated and saved: the inferred session (never a control the
  // operator has to understand, and an ambiguous exchange is reported instead of
  // guessed) and the generated name (a saved document must not carry an empty
  // name just because the operator never typed one).
  const effectiveDraft: AlertDraft = {
    ...draft,
    session: inference.session || draft.session,
    name: effectiveName,
  };

  // The unsaved-work guard compares the draft as first loaded with what the
  // operator sees now. useState captures the first render's value without
  // touching refs during render.
  const dirtySnapshot = JSON.stringify({ draft, nameTouched });
  const [initialSnapshot] = useState(dirtySnapshot);
  const isDirty = dirtySnapshot !== initialSnapshot;
  const { attemptExit, dialog: dirtyDialog } = useDirtyGuard(isDirty);

  const patchAlert = (patch: Partial<AlertTriggerDraft>) =>
    setDraft((current) => ({ ...current, alert: { ...current.alert, ...patch } }));

  /** The first rule has its own fields; the others are edited as a list. */
  const simpleRule = ruleKind(firstCondition) !== null;
  const frequency = frequencyOf(draft.alert);

  const setTargeting = (targeting: AlertTargeting) =>
    setDraft((current) => {
      if (targeting === current.targeting) return current;
      const next = { ...current, targeting, watch: null };
      // A price level means nothing for a premium or a profit, and the reverse.
      if (watchesNumber(targeting) || watchesNumber(current.targeting)) {
        return {
          ...next, clock: "ltp", conditions: [newWatchRule("level")], anyConditions: [], notConditions: [],
          consecutiveBars: null,
        };
      }
      return next;
    });

  const setClock = (clock: string) =>
    setDraft((current) => {
      const [first, ...rest] = current.conditions;
      // A plain price rule reads the live price or the candle's close, whichever
      // is being checked. Any other rule keeps the sides it was given.
      const conditions = first && ruleKind(first) === "price"
        ? [{ ...first, left: { kind: "field" as const, name: clock === "ltp" ? "ltp" : "close" } }, ...rest]
        : current.conditions;
      return { ...current, clock, conditions };
    });

  // -- save ------------------------------------------------------------

  const save = useMutation({
    mutationFn: async (intent: "draft" | "activate") => {
      const document = buildDocument(effectiveDraft, baseDocument);
      if (mode.kind === "create") {
        const created = await createAlertsWorkflow(
          { name: effectiveName, document, idempotency_key: idempotencyKey },
          scope,
        );
        if (intent === "draft") {
          return { kind: "draft-saved" as const, workflowId: created.workflow_id };
        }
        try {
          await activateAlertsWorkflow(created.workflow_id, { scope });
        } catch (error) {
          // The draft IS saved; saying otherwise would be a lie and retrying the
          // create would duplicate it.
          return {
            kind: "activation-failed" as const,
            workflowId: created.workflow_id,
            reason: alertsErrorMessage(error, "activation was refused"),
          };
        }
        router.push(`/alerts/${created.workflow_id}`);
        return { kind: "saved" as const, workflowId: created.workflow_id };
      }

      const patched = await patchAlertsWorkflow(
        mode.workflowId,
        { document, expected_revision: expectedRevision },
        scope,
      );
      const revision = patched.revision ?? expectedRevision + 1;
      if (intent === "activate") {
        await activateAlertsWorkflow(mode.workflowId, { revision, scope, keepState: true });
        // Saving a finished alert without a change restarts the same rule.
        if (mode.state === "triggered" && revision === expectedRevision) {
          await watchAlertsWorkflowAgain(mode.workflowId, scope);
        }
      }
      router.push(`/alerts/${mode.workflowId}`);
      return { kind: "saved" as const, workflowId: mode.workflowId };
    },
    // Whatever was saved, the lists and the alert's own page must show it now.
    onSettled: () => void queryClient.invalidateQueries({ queryKey: alertsKeys.all }),
    onSuccess: (result) => {
      if (result.kind === "draft-saved" || result.kind === "activation-failed") {
        setOutcome(result);
      }
    },
    onError: (error) => {
      const status = (error as { status?: number } | null)?.status;
      if (status === 409) {
        // Keep every entered value: the operator decides what to do with the
        // newer revision rather than losing work to it.
        setOutcome({ kind: "conflict" });
      }
    },
  });

  const reloadLatest = useMutation({
    mutationFn: async () => {
      if (mode.kind !== "edit") return null;
      return fetchAlertsWorkflow(mode.workflowId, { scope });
    },
    onSuccess: (payload) => {
      if (!payload) return;
      setExpectedRevision(
        payload.latest_revision?.revision ?? payload.active_revision?.revision ?? expectedRevision + 1,
      );
      setBaseDocument(payload.document ?? null);
      setOutcome(null);
    },
    onError: (error) => setOutcome({ kind: "conflict", reason: alertsErrorMessage(error, "reload failed") }),
  });

  // -- completeness ----------------------------------------------------

  const issues: EditorIssue[] = [];
  if (numeric && !watch) {
    issues.push({
      message: draft.targeting === "position" ? "Choose a position." : "Choose the contracts.", anchor: "section-instrument",
    });
  } else if (watch) {
    const problem = watchRuleIssue(watch, firstCondition, position);
    if (problem) issues.push({ message: problem, anchor: "section-rule" });
  } else if (!targetingUniverse && draft.instruments.length === 0) {
    issues.push({ message: "Choose what to watch.", anchor: "section-instrument" });
  }
  if (targetingUniverse && draft.universe.union.every((ref) => !ref.name.trim())) {
    issues.push({ message: "Choose a stock list.", anchor: "section-instrument" });
  }
  if (!numeric) draft.conditions.forEach((condition, index) => {
    const placeholder = isPlaceholderTarget(index, condition.right);
    if (index === 0 && simpleRule) {
      const problem = firstRuleIssue(condition, placeholder, capabilities?.features);
      if (problem) issues.push({ message: problem, anchor: "section-rule" });
      return;
    }
    // The message names the row, so the fix is never ambiguous.
    const problem = rightSideIssue(condition, placeholder, capabilities?.features);
    if (problem) issues.push({ message: `Condition ${index + 1}: ${problem}`, anchor: `condition-row-${index}` });
  });
  if (inference.error) {
    issues.push({ message: inference.error, anchor: "section-instrument" });
  }

  const ready = issues.length === 0;
  const pending = save.isPending;

  // Background validation: only a draft that is complete enough to mean anything
  // is sent, and the live price is the preview sample.
  const validationDocument = ready
    ? buildDocument(effectiveDraft, mode.kind === "edit" ? baseDocument : null)
    : null;
  const validation = useDefinitionValidation({
    scope,
    document: validationDocument,
    enabled: ready,
    quote,
    instrumentKey: primaryInstrument,
    clock: draft.clock,
    crossed: Boolean(target?.alreadyBeyond),
  });

  if (capabilitiesQuery.isLoading) {
    return <p className="text-sm text-muted-foreground">Loading alert options…</p>;
  }
  if (capabilitiesQuery.error || !capabilities) {
    return (
      <Alert variant="destructive" role="alert">
        <AlertTitle>Could not load alert options</AlertTitle>
        <AlertDescription>
          {alertsErrorMessage(capabilitiesQuery.error, "the server did not return alert options")}
        </AlertDescription>
      </Alert>
    );
  }

  const editState = mode.kind === "edit" ? (mode.state ?? "draft") : null;
  // A running or paused alert has one button, because saving changes nothing else.
  const inForce = editState === "active" || editState === "paused";
  const levelWarning = levelOnlyWarning(draft.conditions, draft.alert.trigger, capabilities.operators, {
    anyConditions: draft.anyConditions,
    notConditions: draft.notConditions,
    notifyIfAlreadyTrue: draft.alert.notify_if_already_true,
    consecutiveBars: draft.consecutiveBars,
  });

  return (
    <div className="mx-auto flex w-full max-w-2xl flex-col gap-6 pb-8">
      <AlertsPageHeader
        backHref={isEdit ? `/alerts/${mode.workflowId}` : "/alerts"}
        onBack={attemptExit}
        trail={
          isEdit
            ? [
                { label: "Alerts", href: "/alerts" },
                { label: mode.workflowName, href: `/alerts/${mode.workflowId}` },
                { label: "Edit" },
              ]
            : [
                { label: "Alerts", href: "/alerts" },
                { label: "New alert" },
              ]
        }
        right={
          view === "code" && !conversionError ? (
            <Button type="button" size="sm" variant="ghost" onClick={() => setView("form")}>Back to the form</Button>
          ) : null
        }
      />

      {conversionError ? (
        <Alert role="status">
          <AlertTitle>Editing as text</AlertTitle>
          <AlertDescription>
            {conversionError} The definition is shown as it is saved, so nothing is dropped.
          </AlertDescription>
        </Alert>
      ) : null}
      {outcome?.kind === "draft-saved" ? (
        <Alert role="status">
          <AlertTitle>Draft saved</AlertTitle>
          <AlertDescription>
            Nothing is being checked yet.{" "}
            <Link className="underline" href={`/alerts/${outcome.workflowId}`}>Open it and switch it on</Link>{" "}
            when you are ready.
          </AlertDescription>
        </Alert>
      ) : null}
      {outcome?.kind === "activation-failed" ? (
        <Alert variant="destructive" role="alert">
          <AlertTitle>Saved as a draft. Turning it on failed</AlertTitle>
          <AlertDescription className="flex flex-col gap-2">
            <span>{outcome.reason}</span>
            <Link className="underline" href={`/alerts/${outcome.workflowId}`}>Open the draft to try again</Link>
          </AlertDescription>
        </Alert>
      ) : null}
      {outcome?.kind === "conflict" ? (
        <Alert variant="destructive" role="alert">
          <AlertTitle>This alert changed while you were editing</AlertTitle>
          <AlertDescription className="flex flex-col items-start gap-2">
            <span>Your changes are still here. Load the newer version, then save again.</span>
            <Button
              type="button" size="sm" variant="secondary"
              disabled={reloadLatest.isPending} onClick={() => reloadLatest.mutate()}
            >
              {reloadLatest.isPending ? "Loading" : "Load the newer version"}
            </Button>
            {outcome.reason ? <span className="text-xs">{outcome.reason}</span> : null}
          </AlertDescription>
        </Alert>
      ) : null}

      {view === "code" ? (
        mode.kind === "edit" ? (
          <AdvancedDefinitionEditor
            workflowId={mode.workflowId}
            scope={scope}
            name={mode.workflowName}
            expectedRevision={expectedRevision}
            initialYaml={mode.yaml ?? null}
            initialDocument={mode.baseDocument}
            reason={conversionError}
          />
        ) : (
          <CodeViewCreate draft={effectiveDraft} scope={scope} name={effectiveName} idempotencyKey={idempotencyKey} />
        )
      ) : (
        <>
          <Section id="section-instrument" title="What to watch">
            <Choices
              label="What to watch" value={targetingUniverse ? "instruments" : draft.targeting}
              options={[
                { value: "instruments", label: "Stock or contract" },
                { value: "options", label: "Options" },
                { value: "position", label: "My position" },
              ]}
              onChange={(next) => {
                if (next !== "instruments" || !targetingUniverse) setTargeting(next as AlertTargeting);
              }}
            />
            {draft.targeting === "options" ? (
              <OptionsPicker scope={scope} watch={watch} onChange={(next) => setDraft((current) => ({
                ...current, watch: next,
                // Another number needs its own level, in its own unit.
                ...(optionMeasure(next) !== optionMeasure(current.watch) ? { conditions: [newWatchRule("level")] } : {}),
              }))} />
            ) : draft.targeting === "position" ? (
              <PositionPicker
                scope={scope} watch={watch}
                onChange={(next) => setDraft((current) => ({ ...current, watch: next, conditions: [newWatchRule("level")] }))}
              />
            ) : targetingUniverse ? (
              <UniverseTargetingEditor
                scope={scope} value={draft.universe}
                onChange={(universe) => setDraft({ ...draft, universe })}
              />
            ) : (
              <InstrumentPicker
                selected={draft.instruments}
                onChange={(instruments) => setDraft({ ...draft, instruments })}
                acceptedExchanges={
                  inference.session ? capabilities.session_exchanges[inference.session] ?? [] : null
                }
              />
            )}
            {single ? (
              <p className="text-sm">
                {presentation.price === null ? (
                  <span className="text-muted-foreground">No price for {instrumentLabel} yet.</span>
                ) : (
                  <>
                    <span className="font-semibold tabular-nums">{formatPrice(presentation.price)}</span>{" "}
                    <span className="text-xs text-muted-foreground">
                      {presentation.label}
                      {quote?.change_percent != null ? ` · ${formatPercent(quote.change_percent)} today` : ""}
                    </span>
                  </>
                )}
              </p>
            ) : null}
            {!targetingUniverse && !numeric && draft.instruments.some((key) => DATED_EXCHANGES.has(exchangeOf(key))) ? (
              <p className="text-xs text-muted-foreground">
                The alert ends when the contract expires, and tells you. It does not move to the next contract.
              </p>
            ) : null}
            {numeric ? null : (
              <button
                type="button" className="self-start text-xs text-muted-foreground underline underline-offset-2"
                onClick={() => setTargeting(targetingUniverse ? "instruments" : "universe")}
              >
                {targetingUniverse ? "Choose single stocks instead" : "Watch a stock list instead"}
              </button>
            )}
            <SectionIssues issues={validation.bySection.instrument} />
          </Section>

          <Section id="section-rule" title="Tell me when">
            {numeric ? (
              <WatchRuleFields draft={draft} onChange={setDraft} positions={positions} />
            ) : simpleRule ? (
              <RuleFields
                draft={draft} onChange={setDraft} capabilities={capabilities}
                price={single ? presentation.price : null}
              />
            ) : (
              <ConditionEditor
                conditions={draft.conditions} capabilities={capabilities} operators={alertOperators}
                onChange={(conditions) => setDraft((current) => ({ ...current, conditions }))}
              />
            )}
            {levelWarning ? (
              <p role="status" className="text-xs text-warn">
                This rule is about where the price is, not about crossing a level, so it will not fire with “
                {FREQUENCY_OPTIONS.find((option) => option.value === frequency)?.label}”. Choose “Keep reminding”, or a
                crossing.
              </p>
            ) : null}
            <SectionIssues issues={validation.bySection.rule} />
          </Section>

          <Section id="section-frequency" title="How often">
            <Choices
              label="How often" value={frequency} options={FREQUENCY_OPTIONS}
              onChange={(choice) => setDraft({ ...draft, alert: applyFrequency(draft.alert, choice as FrequencyChoice) })}
            />
            <p className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              {FREQUENCY_OPTIONS.find((option) => option.value === frequency)?.hint}
              {frequency === "reminder" ? (
                <label className="flex items-center gap-2">
                  Every
                  <Input
                    type="number" min={1} inputMode="numeric" className="w-20" aria-label="Minutes between reminders"
                    value={Math.round((draft.alert.reminder_interval_s ?? 900) / 60)}
                    onChange={(event) =>
                      patchAlert({ reminder_interval_s: Math.max(1, Math.round(Number(event.target.value) || 1)) * 60 })
                    }
                  />
                  minutes
                </label>
              ) : null}
            </p>
            <SectionIssues issues={validation.bySection.frequency} />
          </Section>

          <Section id="section-destinations" title="Send to">
            <p className="text-sm">In the app, always.</p>
            {channelsQuery.isLoading ? (
              <p className="text-xs text-muted-foreground">Loading your phone and email destinations</p>
            ) : null}
            {[...enabledChannels.map((channel) => ({ name: channel.name, note: channel.provider })),
              ...missingChannels.map((name) => ({ name, note: channelsQuery.data ? "turned off" : "not checked" }))].map(
              ({ name, note }) => (
                <label key={name} className="flex w-fit items-center gap-2 text-sm max-sm:py-1.5">
                  <Checkbox
                    checked={channels.includes(name)}
                    onCheckedChange={(checked) =>
                      patchAlert({
                        channels: checked === true ? [...channels, name] : channels.filter((item) => item !== name),
                      })
                    }
                  />
                  {name} <span className="text-xs text-muted-foreground">{note}</span>
                </label>
              ),
            )}
            {draft.alert.urgent || enabledChannels.some((channel) => channels.includes(channel.name) && holdsMessages(channel)) ? (
              <label className="flex w-fit items-center gap-2 border-t pt-3 text-sm max-sm:py-1.5">
                <Checkbox
                  checked={Boolean(draft.alert.urgent)}
                  onCheckedChange={(checked) => patchAlert({ urgent: checked === true })}
                />
                Urgent: send it right away, also in quiet hours
              </label>
            ) : null}
            {channelsQuery.error ? (
              <p role="alert" className="text-xs text-destructive">
                {alertsErrorMessage(channelsQuery.error, "Your destinations could not be loaded.")}
              </p>
            ) : channels.length === 0 && !channelsQuery.isLoading ? (
              <p className="text-xs text-muted-foreground">
                No message will reach your phone.
                {enabledChannels.length === 0 ? (
                  <> <Link className="underline" href="/alerts/operations">Set up Telegram or ntfy</Link> to change that.</>
                ) : null}
              </p>
            ) : null}
            <SectionIssues issues={validation.bySection.destinations} />
          </Section>

          <details
            className="border-t pt-4" open={moreOpen}
            onToggle={(event) => setMoreOpen(event.currentTarget.open)}
          >
            <summary className="cursor-pointer text-sm font-medium">Advanced</summary>
            <div className="mt-4 flex flex-col gap-6">
              <div className="grid gap-4 sm:grid-cols-2">
                <Field id="alert-name" label="Name">
                  <Input
                    id="alert-name" value={nameTouched ? draft.name : ready ? effectiveName : ""}
                    placeholder="Named after the rule"
                    onChange={(event) => {
                      setNameTouched(true);
                      setDraft({ ...draft, name: event.target.value });
                    }}
                  />
                </Field>
                {numeric ? null : <Field
                  id="alert-evaluation" label="Check on"
                  hint={
                    ruleKind(firstCondition) === "day"
                      ? "Today’s change is always read from the live price."
                      : EVALUATION_OPTIONS.find((option) => option.value === draft.clock)?.hint
                  }
                >
                  <select
                    id="alert-evaluation" className={SELECT_CLASS} value={draft.clock}
                    disabled={ruleKind(firstCondition) === "day"}
                    onChange={(event) => setClock(event.target.value)}
                  >
                    {EVALUATION_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>{option.label}</option>
                    ))}
                  </select>
                </Field>}
                {!numeric && !simpleRule && needsTimeframe(draft) ? (
                  <Field id="alert-timeframe" label="Candle">
                    <select
                      id="alert-timeframe" className={SELECT_CLASS} value={draft.timeframe}
                      onChange={(event) => setDraft({ ...draft, timeframe: event.target.value })}
                    >
                      {timeframeOptions(capabilities.timeframes ?? []).map((option) => (
                        <option key={option.value} value={option.value}>{option.label}</option>
                      ))}
                    </select>
                  </Field>
                ) : null}
                {numeric ? null : <Field
                  id="alert-consecutive" label="Candles in a row"
                  hint="The rule must hold for this many completed candles."
                >
                  <OptionalNumber
                    id="alert-consecutive" placeholder="1" value={draft.consecutiveBars}
                    onChange={(consecutiveBars) => setDraft({ ...draft, consecutiveBars })}
                  />
                </Field>}
                {frequency !== "once" || draft.alert.cooldown_s ? (
                  <Field id="alert-cooldown" label="Wait between messages (minutes)">
                    <OptionalNumber
                      id="alert-cooldown" placeholder="No wait"
                      value={draft.alert.cooldown_s === null ? null : Math.round(draft.alert.cooldown_s / 60)}
                      onChange={(minutes) => patchAlert({ cooldown_s: minutes === null ? null : minutes * 60 })}
                    />
                  </Field>
                ) : null}
                {frequency !== "once" || draft.alert.max_per_session ? (
                  <Field id="alert-max" label="Most messages in a day">
                    <OptionalNumber
                      id="alert-max" placeholder="No limit" value={draft.alert.max_per_session}
                      onChange={(max_per_session) => patchAlert({ max_per_session })}
                    />
                  </Field>
                ) : null}
                {(frequency !== "once" && !numeric) || draft.alert.rearm_level !== null ? (
                  <Field
                    id="alert-rearm" label="Fire again only after the price returns to"
                    hint={
                      draft.alert.rearm_level === null ? "Leave empty to fire on every new crossing."
                      : `Ready again once the price is ${draft.alert.rearm_direction ?? "above"} this level.`
                    }
                  >
                    <OptionalNumber
                      id="alert-rearm" step="any" placeholder="No level" value={draft.alert.rearm_level}
                      onChange={(rearm_level) =>
                        patchAlert({
                          rearm_level,
                          rearm_direction: rearm_level === null ? null
                            : draft.alert.rearm_direction ??
                              ((targetValue ?? 0) >= (presentation.price ?? 0) ? "below" : "above"),
                        })
                      }
                    />
                  </Field>
                ) : null}
              </div>
              <label className="flex items-center gap-2 text-sm">
                <Checkbox
                  checked={draft.alert.notify_if_already_true}
                  onCheckedChange={(checked) => patchAlert({ notify_if_already_true: checked === true })}
                />
                Tell me straight away if it is already true
              </label>
              {numeric ? null : <>
              {simpleRule ? (
                <ConditionEditor
                  title="Only when all of these are true too" allowEmpty startIndex={1}
                  conditions={draft.conditions.slice(1)} capabilities={capabilities} operators={alertOperators}
                  onChange={(rest) =>
                    setDraft((current) => ({ ...current, conditions: [...current.conditions.slice(0, 1), ...rest] }))
                  }
                />
              ) : null}
              <ConditionEditor
                title="And at least one of these is true" allowEmpty group="any"
                conditions={draft.anyConditions} capabilities={capabilities} operators={alertOperators}
                onChange={(anyConditions) => setDraft((current) => ({ ...current, anyConditions }))}
              />
              <ConditionEditor
                title="And none of these is true" allowEmpty group="none"
                conditions={draft.notConditions} capabilities={capabilities} operators={alertOperators}
                onChange={(notConditions) => setDraft((current) => ({ ...current, notConditions }))}
              />
              </>}
              <SectionIssues issues={validation.bySection.evaluation} />
              <SectionIssues issues={validation.bySection.other} />
              <Button
                type="button" size="sm" variant="outline" className="self-start" onClick={() => setView("code")}
              >
                Edit as text
              </Button>
            </div>
          </details>

          <div className="flex flex-col gap-3 border-t pt-4">
            {issues.length ? (
              <ul role="status" aria-label="Still needed" className="flex flex-col gap-1 text-sm">
                {issues.map((issue) => (
                  <li key={issue.message}>
                    <a className="underline underline-offset-2" href={`#${issue.anchor}`}>{issue.message}</a>
                  </li>
                ))}
              </ul>
            ) : (
              <p data-testid="alert-summary" className="text-sm">
                {watch ? describeFrequency(draft.alert, watchRule) : summarizeAlert(draft, instrumentLabel)}{" "}
                {channels.length ? `Shown in the app and sent to ${channels.join(", ")}.` : "Shown in the app only."}
              </p>
            )}
            {validation.state === "invalid" ? (
              <p role="alert" className="text-sm text-destructive">Fix the problem shown above before saving.</p>
            ) : null}
            {validation.error ? (
              <p role="status" className="text-xs text-warn">
                This could not be checked yet: {validation.error} What you entered is kept.
              </p>
            ) : null}
            {save.error && (save.error as { status?: number } | null)?.status !== 409 ? (
              <p role="alert" className="text-sm text-destructive">
                <strong className="font-medium">Could not save.</strong>{" "}
                {alertsErrorMessage(save.error, "The server refused it.")}
              </p>
            ) : null}
            <div className="flex flex-wrap gap-2">
              <Button
                type="button" disabled={!ready || pending || validation.state === "invalid"}
                onClick={() => save.mutate("activate")}
              >
                {pending ? "Saving"
                  : !isEdit ? "Create alert"
                  : inForce ? "Save changes"
                  : editState === "triggered" || editState === "expired" ? "Save and watch again"
                  : "Save and switch on"}
              </Button>
              {inForce ? null : (
                <Button
                  type="button" variant="ghost" disabled={!ready || pending}
                  onClick={() => save.mutate("draft")}
                >
                  {isEdit ? "Save without switching on" : "Save as draft"}
                </Button>
              )}
            </div>
            <p className="text-xs text-muted-foreground">
              {editState === "paused" ? "This alert is paused and stays paused. " : ""}Alerts never place orders.
            </p>
          </div>
        </>
      )}
      {dirtyDialog}
    </div>
  );
}

/** Whether a stored alert uses anything that only the Advanced part shows. */
function usesAdvanced(draft: AlertDraft): boolean {
  const { alert } = draft;
  return Boolean(
    draft.conditions.length > 1 || draft.anyConditions.length || draft.notConditions.length ||
    draft.consecutiveBars || alert.cooldown_s || alert.max_per_session || alert.rearm_level !== null ||
    alert.notify_if_already_true,
  );
}

function Section({ id, title, children }: Readonly<{ id: string; title: string; children: ReactNode }>) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="flex scroll-mt-20 flex-col gap-3">
      <h2 id={`${id}-title`} className="text-sm font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function Field({
  id, label, hint, children,
}: Readonly<{ id: string; label: string; hint?: string; children: ReactNode }>) {
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      {children}
      {hint ? <p className="text-xs text-muted-foreground">{hint}</p> : null}
    </div>
  );
}

function OptionalNumber({
  id, value, onChange, placeholder, step,
}: Readonly<{
  id: string;
  value: number | null;
  onChange: (next: number | null) => void;
  placeholder: string;
  step?: string;
}>) {
  return (
    <Input
      id={id} type="number" min={step ? undefined : 1} step={step} placeholder={placeholder} value={value ?? ""}
      onChange={(event) => onChange(event.target.value === "" ? null : Number(event.target.value))}
    />
  );
}

/** Server-reported problems for one section, shown where they can be fixed. */
function SectionIssues({ issues }: { issues: string[] | undefined }) {
  if (!issues || issues.length === 0) return null;
  return (
    <ul className="flex flex-col gap-1 text-xs text-destructive" role="alert">
      {issues.map((issue) => <li key={issue}>{issue}</li>)}
    </ul>
  );
}

/**
 * Code view for a NEW alert: the canonical document as JSON, or YAML if the
 * operator pastes it. Both are lossless — the text is what gets stored, and the
 * server validates it either way.
 */
function CodeViewCreate({
  draft,
  scope,
  name,
  idempotencyKey,
}: {
  draft: AlertDraft;
  scope: string | null;
  name: string;
  idempotencyKey: string;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [text, setText] = useState(() => JSON.stringify(buildDocument(draft), null, 2));
  const [issues, setIssues] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const parse = (): { document?: Record<string, unknown>; yaml_text?: string } => {
    try {
      const parsed = JSON.parse(text) as Record<string, unknown>;
      if (parsed && typeof parsed === "object") return { document: parsed };
    } catch {
      // not JSON: the server owns YAML parsing, and it reports what is wrong
    }
    return { yaml_text: text };
  };

  const validate = useMutation({
    mutationFn: async () => validateAlertsWorkflow(parse(), scope),
    onSuccess: (response) => {
      setError(null);
      setIssues((response.issues ?? []).map((issue) => issue.message || issue.code || "issue"));
    },
    onError: (issue) => {
      setIssues(null);
      setError(alertsErrorMessage(issue, "the definition could not be validated"));
    },
  });

  const create = useMutation({
    mutationFn: async (activate: boolean) => {
      const created = await createAlertsWorkflow(
        { name, ...parse(), idempotency_key: idempotencyKey },
        scope,
      );
      if (activate) {
        await activateAlertsWorkflow(created.workflow_id, { scope });
      }
      return created.workflow_id;
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: alertsKeys.all }),
    onSuccess: (workflowId) => router.push(`/alerts/${workflowId}`),
    onError: (issue) => setError(alertsErrorMessage(issue, "creation failed")),
  });

  return (
    <div className="flex flex-col gap-3">
      <span className="text-sm font-medium">Definition (JSON or YAML)</span>
      <p className="text-xs text-muted-foreground">
        This is the saved definition. Use JSON, or paste YAML if you prefer it. Both are checked the same way.
      </p>
      <textarea
        aria-label="Alert definition"
        className="min-h-[24rem] w-full rounded-lg border border-border/60 bg-background/60 p-3 font-mono text-xs"
        value={text}
        onChange={(event) => setText(event.target.value)}
        spellCheck={false}
      />
      {issues ? (
        <ul className="flex flex-col gap-1 text-xs text-warn">
          {issues.length === 0 ? <li>No issues found.</li> : issues.map((issue) => <li key={issue}>{issue}</li>)}
        </ul>
      ) : null}
      {error ? (
        <p className="text-xs text-destructive" role="alert">
          {error}
        </p>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" onClick={() => validate.mutate()}>
          Check
        </Button>
        <Button type="button" size="sm" variant="secondary" onClick={() => create.mutate(false)}>
          Save as draft
        </Button>
        <Button type="button" size="sm" onClick={() => create.mutate(true)}>
          Create alert
        </Button>
      </div>
    </div>
  );
}

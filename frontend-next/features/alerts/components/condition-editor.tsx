"use client";

import { PlusIcon, Trash2Icon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  alertIndicators,
  indicatorOperand,
  operatorGroup,
  operatorLabel,
  type Condition,
  type Operand,
} from "@/features/alerts/lib/authoring";
import { describeOperand } from "@/features/alerts/lib/plain-language";
import type { AlertsCapabilities } from "@/features/alerts/types";

type OperandEditorProps = Readonly<{
  value: Operand;
  onChange: (next: Operand) => void;
  capabilities: AlertsCapabilities;
  label: string;
}>;

function OperandEditor({ value, onChange, capabilities, label }: OperandEditorProps) {
  const indicators = alertIndicators(capabilities.features, value.kind === "indicator" ? value.name : undefined);
  const indicatorOptions = indicators.map(({ name }) => name);
  const indicatorBounds =
    value.kind === "indicator" ? capabilities.features[value.name]?.params?.period : undefined;

  return (
    <div className="flex flex-wrap items-start gap-2">
      <Select
        value={value.kind}
        onValueChange={(kind) => {
          if (kind === "constant") onChange({ kind: "constant", value: 0 });
          else if (kind === "field") onChange({ kind: "field", name: capabilities.fields[0] ?? "close" });
          else onChange(indicatorOperand(indicatorOptions.includes("rsi") ? "rsi" : indicatorOptions[0] ?? "rsi", capabilities.features));
        }}
      >
        <SelectTrigger size="sm" aria-label={`${label} kind`} className="w-[9rem]">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="constant">a number</SelectItem>
          <SelectItem value="field">price or volume</SelectItem>
          <SelectItem value="indicator">an indicator</SelectItem>
        </SelectContent>
      </Select>

      {value.kind === "constant" ? (
        <Input
          type="number"
          step="any"
          aria-label={`${label} value`}
          className="w-[9rem]"
          value={value.value}
          onChange={(event) => onChange({ kind: "constant", value: Number(event.target.value) })}
        />
      ) : null}

      {value.kind === "field" ? (
        <Select value={value.name} onValueChange={(name) => onChange({ kind: "field", name })}>
          <SelectTrigger size="sm" aria-label={`${label} field`} className="w-[11rem]">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {capabilities.fields.map((field) => (
              <SelectItem key={field} value={field}>
                {describeOperand({ kind: "field", name: field })}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : null}

      {value.kind === "indicator" ? (
        <>
          <Select
            value={value.name}
            onValueChange={(name) => onChange(indicatorOperand(name, capabilities.features))}
          >
            <SelectTrigger size="sm" aria-label={`${label} indicator`} className="w-[9rem]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {indicators.map(({ name, title }) => (
                <SelectItem key={name} value={name}>
                  {title}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {indicatorBounds ? (
            <div>
              <Input
                type="number"
                aria-label={`${label} indicator period`}
                className="w-[7rem]"
                min={indicatorBounds.min}
                max={indicatorBounds.max}
                value={value.period ?? ""}
                onChange={(event) =>
                  onChange({ kind: "indicator", name: value.name, period: Number(event.target.value) })
                }
              />
              {/* Bounds come from the registry, never invented here. */}
              <p className="mt-1 text-xs text-muted-foreground">
                {indicatorBounds.min}–{indicatorBounds.max}
              </p>
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

type ConditionEditorProps = Readonly<{
  conditions: Condition[];
  onChange: (next: Condition[]) => void;
  capabilities: AlertsCapabilities;
  /**
   * The operators this surface may offer, when it is narrower than everything
   * the backend advertises — the alerts editor offers only the crossing/level/
   * percentage subset, while the screener editors keep the full list.
   *
   * This narrows the CHOICES only. Grouping stays on `capabilities.operators`,
   * because level-versus-crossing is the backend's classification and a
   * restricted list must not change how an operator is read.
   */
  operators?: Record<string, string | null>;
  /** Shown above the list, e.g. "Any of" / "None of". */
  title?: string;
  /** A group may be empty when it is optional (any/not); the `all` group may not. */
  allowEmpty?: boolean;
  addLabel?: string;
  /** Row number of the first condition, when an earlier one is edited elsewhere. */
  startIndex?: number;
  /** Keeps ids and labels apart when one page shows several groups. */
  group?: string;
}>;

/**
 * Condition group editor.
 *
 * The operator list is grouped by the backend's own classification, and each
 * option is labelled with whether it reports a *level* or a *crossing* — the
 * distinction that caused a live Phase 4 failure (handoff §7). The same editor
 * backs the `all`, `any` and `not` groups so their wording cannot drift.
 */
export function ConditionEditor({
  conditions,
  onChange,
  capabilities,
  operators,
  title,
  allowEmpty = false,
  addLabel = "Add condition",
  startIndex = 0,
  group: groupName,
}: ConditionEditorProps) {
  const prefix = groupName ? `${groupName}-` : "";
  const operatorEntries = Object.entries(operators ?? capabilities.operators);

  const updateAt = (index: number, next: Condition) => {
    const copy = [...conditions];
    copy[index] = next;
    onChange(copy);
  };

  return (
    <div className="flex flex-col gap-3">
      {title ? (
        <p className="text-sm font-medium">{title}</p>
      ) : null}

      {conditions.map((condition, position) => {
        const index = position + startIndex;
        const spoken = `${groupName ? `${groupName} ` : ""}condition ${index + 1}`;
        const group = operatorGroup(condition.op, capabilities.operators);
        const hysteresisAllowed = group === "level" && condition.right.kind === "constant";
        return (
          <div
            key={position}
            // The anchor the editor's own issue list links back to, so a
            // missing operand is one click from the row that can fix it.
            id={`${prefix}condition-row-${index}`}
            className="flex flex-col gap-2 rounded-lg border border-border/60 bg-background/40 p-3"
          >
            <div className="flex flex-wrap items-end gap-3">
              <div className="flex flex-col gap-1">
                <Label className="text-xs text-muted-foreground">
                  Compare
                </Label>
                <OperandEditor
                  label={`${spoken} left`}
                  value={condition.left}
                  capabilities={capabilities}
                  onChange={(left) => updateAt(position, { ...condition, left })}
                />
              </div>

              <div className="flex flex-col gap-1">
                <Label
                  htmlFor={`${prefix}condition-op-${index}`}
                  className="text-xs text-muted-foreground"
                >
                  Rule
                </Label>
                <Select
                  value={condition.op}
                  onValueChange={(op) => updateAt(position, { ...condition, op })}
                >
                  <SelectTrigger id={`${prefix}condition-op-${index}`} size="sm" className="w-[16rem]">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {operatorEntries.map(([op, kind]) => (
                      <SelectItem key={op} value={op}>
                        {operatorLabel(op)}
                        {kind ? <span className="text-muted-foreground"> · {kind}</span> : null}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              <div className="flex flex-col gap-1">
                <Label className="text-xs text-muted-foreground">
                  With
                </Label>
                <OperandEditor
                  label={`${spoken} right`}
                  value={condition.right}
                  capabilities={capabilities}
                  onChange={(right) => updateAt(position, { ...condition, right })}
                />
              </div>

              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label={`Remove ${spoken}`}
                disabled={!allowEmpty && conditions.length === 1}
                onClick={() => onChange(conditions.filter((_, i) => i !== position))}
              >
                <Trash2Icon className="size-4" />
              </Button>
            </div>

            {group === "level" ? (
              <p className="text-xs text-muted-foreground">
                True whenever this holds, not only at the moment it changes.
              </p>
            ) : null}

            {hysteresisAllowed ? (
              <div className="flex flex-wrap items-center gap-2">
                <Checkbox
                  id={`${prefix}condition-hysteresis-${index}`}
                  checked={Boolean(condition.hysteresis)}
                  onCheckedChange={(checked) =>
                    updateAt(position, {
                      ...condition,
                      hysteresis: checked === true ? { release: 0 } : null,
                    })
                  }
                />
                <Label htmlFor={`${prefix}condition-hysteresis-${index}`} className="text-xs">
                  Stay matched until it passes back beyond a second level
                </Label>
                {condition.hysteresis ? (
                  <Input
                    type="number"
                    step="any"
                    aria-label={`${spoken} hysteresis release`}
                    className="w-[9rem]"
                    value={condition.hysteresis.release}
                    onChange={(event) =>
                      updateAt(position, {
                        ...condition,
                        hysteresis: { release: Number(event.target.value) },
                      })
                    }
                  />
                ) : null}
              </div>
            ) : null}
          </div>
        );
      })}

      {conditions.length === 0 && !allowEmpty ? (
        <p className="text-xs text-muted-foreground">A condition is required.</p>
      ) : null}

      <Button
        type="button"
        variant="outline"
        size="sm"
        className="self-start"
        disabled={conditions.length >= capabilities.limits.max_conditions_per_group}
        onClick={() =>
          onChange([
            ...conditions,
            { left: { kind: "field", name: "close" }, op: "crosses_above", right: { kind: "constant", value: 0 } },
          ])
        }
      >
        <PlusIcon className="size-4" />
        {addLabel}
      </Button>
      {conditions.length >= capabilities.limits.max_conditions_per_group ? (
        <p className="text-xs text-muted-foreground">
          Limit reached: {capabilities.limits.max_conditions_per_group} conditions per group.
        </p>
      ) : null}
    </div>
  );
}

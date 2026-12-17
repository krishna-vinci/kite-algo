"use client";

import { useEffect } from "react";

import { useIdeas, useSetupMatch } from "@/features/ideas/hooks/use-ideas";
import { entryDescription, exitsDescription, matchBody, type LaunchChoice, type LaunchContext } from "@/features/options/lib/launch";
import { modeWord } from "@/features/ideas/lib/model";

const NEW = "__new__";

type Props = Readonly<{
  /** Null until the trade is complete enough to match. */
  context: LaunchContext | null;
  structure: string | null;
  /** The structure's name, which prefills a new strategy. */
  structureName: string;
  choice: LaunchChoice;
  onChoice: (choice: LaunchChoice) => void;
}>;

/** Strategy → Setup → Review, in the builder's trade panel. */
export function LaunchPicker({ context, structure, structureName, choice, onChoice }: Props) {
  const ideas = useIdeas("active", structure ?? undefined, true);
  const items = ideas.data?.items ?? [];
  const body = context ? matchBody(context) : null;
  const bodyKey = body ? JSON.stringify(body) : "";
  const match = useSetupMatch(choice.ideaId, body, bodyKey);
  const suggested = match.data?.suggested_label ?? "";
  const matched = match.data?.setup ?? null;

  // Default: the last strategy used for this structure, else a new one named from the structure.
  useEffect(() => {
    if (ideas.isLoading || choice.ideaId || choice.newName) return;
    if (items[0]) onChoice({ ...choice, ideaId: items[0].id });
    else if (structureName) onChoice({ ...choice, newName: structureName });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ideas.isLoading, items.length, structureName]);

  // Reuse the matching setup; otherwise a new one with the suggested label.
  useEffect(() => {
    if (!choice.ideaId || match.isFetching) return;
    const setupId = matched?.id ?? null;
    const label = setupId ? "" : suggested;
    if (choice.setupId !== setupId || (!setupId && !choice.setupLabel && label)) onChoice({ ...choice, setupId, setupLabel: choice.setupId === setupId && choice.setupLabel ? choice.setupLabel : label });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [matched?.id, suggested, match.isFetching, choice.ideaId]);

  const pickValue = choice.ideaId ?? NEW;
  const field = "h-8 rounded-md border bg-transparent px-2 text-[13px] text-foreground";
  const reusing = Boolean(choice.setupId);
  return (
    <div className="flex flex-col gap-2 rounded-lg border p-3" data-testid="launch-picker">
      <div className="grid gap-2 sm:grid-cols-2">
        <label className="flex flex-col gap-1 text-xs text-muted-foreground">
          Strategy
          <select
            aria-label="Strategy"
            value={pickValue}
            onChange={(event) => {
              const id = event.target.value === NEW ? null : event.target.value;
              onChoice({ ideaId: id, newName: id ? "" : structureName, setupId: null, setupLabel: "" });
            }}
            className={field}
          >
            {items.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
            <option value={NEW}>New strategy</option>
          </select>
          {choice.ideaId ? null : (
            <input aria-label="Strategy name" value={choice.newName} onChange={(event) => onChoice({ ...choice, newName: event.target.value })} className={field} />
          )}
        </label>
        <label className="flex flex-col gap-1 text-xs text-muted-foreground">
          Setup
          {reusing ? (
            <span className="flex h-8 items-center text-[13px] text-foreground">{matched?.label ?? choice.setupLabel} · reused</span>
          ) : (
            <input
              aria-label="Setup name"
              value={choice.setupLabel}
              placeholder={suggested || "Named from its differences"}
              onChange={(event) => onChoice({ ...choice, setupLabel: event.target.value })}
              className={field}
            />
          )}
        </label>
      </div>
      {context ? (
        <p className="text-xs text-muted-foreground" data-testid="launch-review">
          {context.params.underlying} · {entryDescription()} · {exitsDescription(context.params)} · {modeWord(context.money === "paper" ? "paper" : "live")}
        </p>
      ) : null}
    </div>
  );
}

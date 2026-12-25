"use client";

import { useState, type ReactNode } from "react";

import { useAssistant } from "@/features/assistant/components/assistant-provider";

/** Compact model choice for the composer. Absent when the server lists no models. */
export function ModelPicker() {
  const a = useAssistant();
  const models = a?.status?.models;
  if (!a || !models?.length) return null;
  return (
    <select
      aria-label="AI model"
      title="AI model"
      value={a.model ?? ""}
      aria-invalid={a.modelGone || undefined}
      onChange={(e) => a.setModel(e.target.value)}
      className="h-11 min-w-0 max-w-44 truncate rounded-md border border-transparent bg-transparent px-1.5 text-[13px] text-muted-foreground outline-none hover:bg-secondary hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring aria-invalid:text-warn lg:h-8"
    >
      {a.model ? null : <option value="" disabled>Default model</option>}
      {a.model && a.modelGone ? <option value={a.model} disabled>{a.model} (unavailable)</option> : null}
      {models.map((model) => <option key={model} value={model}>{model}</option>)}
    </select>
  );
}

/** Mounted only during an outage, so an old "checked" note never shows up in the next one. */
function Unavailable({ text, onCheck, children }: Readonly<{ text: string; onCheck: () => Promise<void>; children?: ReactNode }>) {
  const [stage, setStage] = useState<"idle" | "busy" | "checked">("idle");
  async function check() {
    setStage("busy");
    await onCheck();
    setStage("checked");
  }
  return (
    <div className="flex flex-col gap-1.5 text-[13px]">
      <div className="flex flex-wrap items-center gap-x-2 text-warn">
        <p role="status">{text}{stage === "checked" ? " Still unavailable." : ""}</p>
        <button type="button" disabled={stage === "busy"} onClick={() => void check()} className="min-h-11 underline underline-offset-2 disabled:opacity-50 lg:min-h-7">
          {stage === "busy" ? "Checking…" : "Check again"}
        </button>
      </div>
      {children ? <div className="flex flex-wrap gap-1.5">{children}</div> : null}
    </div>
  );
}

/** Says when AI, or the remembered model, is unavailable. It never picks another model. `children` are what works without AI. */
export function ModelNotice({ children }: Readonly<{ children?: ReactNode }>) {
  const a = useAssistant();
  if (!a?.status || (a.status.chat && !a.modelGone)) return null;
  return (
    <Unavailable
      text={a.modelGone ? `${a.model} is unavailable. Choose another model to continue.` : "AI is unavailable. Local checks still work."}
      onCheck={a.refreshStatus}
    >
      {a.status.chat ? null : children}
    </Unavailable>
  );
}

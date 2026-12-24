"use client";

import { useEffect, useRef, useState } from "react";

import { useAssistant } from "@/features/assistant/components/assistant-provider";

const btn = "inline-flex h-7 items-center rounded-md border px-2 text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const INDEXES = ["NIFTY", "BANKNIFTY"];
const sentence = (scope: string) => `Prefer published results for ${scope} news`;

/** Optional, never automatic: explain what leaves Kite, then save only on an explicit press. */
export function ResultsPreference({ scope }: Readonly<{ scope: string }>) {
  const a = useAssistant();
  const [stage, setStage] = useState<"idle" | "ask" | "saving">("idle");
  const [failed, setFailed] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const group = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (stage === "ask") group.current?.focus();
  }, [stage]);

  if (!a?.status?.memory || INDEXES.includes(scope)) return null;
  if (a.prefs.includes(scope)) return <SavedLine scope={scope} />;

  function cancel() {
    setStage("idle");
    setFailed(false);
    queueMicrotask(() => opener.current?.focus());
  }

  async function save() {
    if (!a || stage === "saving") return;
    setStage("saving");
    const ok = await a.savePref(scope);
    setFailed(!ok);
    setStage(ok ? "idle" : "ask");
  }

  if (stage === "idle") {
    return (
      <button ref={opener} type="button" onClick={() => setStage("ask")} className={`${btn} self-start text-muted-foreground`}>
        Remember for {scope}…
      </button>
    );
  }
  return (
    <div
      ref={group}
      tabIndex={-1}
      role="group"
      aria-label={`Remember preference for ${scope}`}
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.stopPropagation(); // closes this note, not the whole panel
        cancel();
      }}
      className="flex flex-col gap-2 rounded-md border bg-card p-3 text-[13px]"
    >
      <p>
        Only this preference is sent to Hindsight. “{sentence(scope)}”.
      </p>
      <p className="text-xs text-dim">Nothing is saved unless you press Save. You can forget it later under History.</p>
      {failed ? <p role="alert" className="text-warn">Could not confirm sync. Reopen History to check the local preference.</p> : null}
      <div className="flex gap-2">
        <button type="button" onClick={save} disabled={stage === "saving"} className={`${btn} border-transparent bg-primary font-medium text-primary-foreground hover:bg-primary`}>
          {stage === "saving" ? "Saving…" : "Save preference"}
        </button>
        <button type="button" onClick={cancel} className={btn}>Cancel</button>
      </div>
    </div>
  );
}

function SavedLine({ scope }: Readonly<{ scope: string }>) {
  const a = useAssistant();
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  async function forget() {
    if (!a || busy) return;
    setBusy(true);
    setFailed(!(await a.forgetPref(scope)));
    setBusy(false);
  }
  return (
    <p className="flex flex-wrap items-center gap-2 text-[13px] text-muted-foreground">
      {sentence(scope)}.
      <button type="button" disabled={busy} onClick={forget} aria-label={`Forget preference for ${scope}`} className={btn}>
        Forget
      </button>
      {failed ? <span role="alert" className="text-warn">Could not forget it.</span> : null}
    </p>
  );
}

/** Every saved preference, with Forget. Shown in History. */
export function SavedPreferences() {
  const a = useAssistant();
  if (!a?.status?.memory || a.prefs.length === 0) return null;
  return (
    <section aria-label="Saved preferences" className="flex flex-col gap-1.5">
      <h3 className="text-xs font-medium text-dim">Saved preferences</h3>
      <ul className="flex flex-col gap-1.5">
        {a.prefs.map((scope) => (
          <li key={scope}>
            <SavedLine scope={scope} />
          </li>
        ))}
      </ul>
    </section>
  );
}

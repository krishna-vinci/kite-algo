"use client";

import { useRef, useState } from "react";
import { Check, ChevronRight, Copy, Terminal } from "lucide-react";

const COMMANDS = [
  "python -m pip install kite-algo-worker==0.15.1",
  "kite-algo init etf --skills",
  "kite-algo validate strategy.py --target hosted",
  "kite-algo upload strategy.py --schema schema.json --trade",
].join("\n");

const FOCUS_RING =
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-current";

type CopyState = "idle" | "copied" | "blocked";

const STATUS: Record<CopyState, string> = {
  idle: "",
  copied: "Commands copied.",
  blocked: "Copy was blocked. Select the commands and press Ctrl+C or ⌘C.",
};

export function SdkDraftGuide() {
  const [copyState, setCopyState] = useState<CopyState>("idle");
  const commandsRef = useRef<HTMLPreElement>(null);
  const selectCommands = () => {
    const node = commandsRef.current;
    const selection = window.getSelection();
    if (!node || !selection) return;
    node.focus();
    const range = document.createRange();
    range.selectNodeContents(node);
    selection.removeAllRanges();
    selection.addRange(range);
  };

  const handleCopy = async () => {
    setCopyState("idle");
    try {
      await navigator.clipboard.writeText(COMMANDS);
      setCopyState("copied");
    } catch {
      selectCommands();
      setCopyState("blocked");
    }
  };

  const copied = copyState === "copied";

  return (
    <details className="group min-w-0 text-sm">
      <summary
        className={`inline-flex max-w-full cursor-pointer list-none items-center gap-1.5 rounded-sm py-1 text-muted-foreground transition-colors hover:text-foreground [&::-webkit-details-marker]:hidden ${FOCUS_RING}`}
      >
        <ChevronRight
          aria-hidden="true"
          className="h-3.5 w-3.5 shrink-0 transition-transform group-open:rotate-90 motion-reduce:transition-none"
        />
        <span>Create a review file with the Python SDK</span>
      </summary>

      <div className="mt-2 min-w-0 space-y-3 text-muted-foreground">
        <p className="leading-relaxed">
          In an empty folder, activate a fresh Python 3.9+ virtual environment,
          then run these commands in order.
        </p>

        <div className="overflow-hidden rounded-lg border border-border bg-muted">
          <div className="flex items-center justify-between gap-2 border-b border-border py-1 pl-3 pr-1">
            <span className="inline-flex items-center gap-1.5 text-xs">
              <Terminal aria-hidden="true" className="h-3.5 w-3.5" />
              Terminal
            </span>
            <button
              type="button"
              onClick={handleCopy}
              aria-label="Copy commands"
              className={`inline-flex min-h-8 items-center gap-1.5 rounded-md px-2 text-xs font-medium transition-colors hover:text-foreground ${FOCUS_RING}`}
            >
              {copied ? (
                <Check aria-hidden="true" className="h-3.5 w-3.5" />
              ) : (
                <Copy aria-hidden="true" className="h-3.5 w-3.5" />
              )}
              <span aria-hidden="true">{copied ? "Copied" : "Copy"}</span>
            </button>
          </div>
          <pre
            ref={commandsRef}
            tabIndex={0}
            role="region"
            aria-label="Commands to create a review file"
            className={`select-text overflow-x-auto whitespace-pre-wrap break-words p-3 font-mono text-xs leading-6 text-foreground focus-visible:ring-inset ${FOCUS_RING}`}
          >
            <code>{COMMANDS}</code>
          </pre>
        </div>

        <p
          role="status"
          aria-live="polite"
          aria-atomic="true"
          className={copyState === "blocked" ? "text-xs text-foreground" : "sr-only"}
        >
          {STATUS[copyState]}
        </p>

        <div className="space-y-2 text-xs leading-relaxed">
          <p>
            The last command creates{" "}
            <code className="font-mono text-foreground">strategy.kite.json</code>{" "}
            on your computer. It sends nothing and leaves out your local{" "}
            <code className="font-mono text-foreground">params.json</code>. Review
            the file, then choose it below.
          </p>

          <p>
            Before you run the ETF sample, set{" "}
            <code className="font-mono text-foreground">budget_inr</code>. It also
            needs an open NSE market session.
          </p>
        </div>
      </div>
    </details>
  );
}

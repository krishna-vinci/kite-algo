"use client";

import { cn } from "@/lib/utils";

type Option<T extends string> = { value: T; label: string; hint?: string };

type SegmentedProps<T extends string> = Readonly<{
  label: string;
  options: Option<T>[];
  value: T;
  onChange: (value: T) => void;
  className?: string;
}>;

/** A row of mutually exclusive buttons (index, interval, tab). */
export function Segmented<T extends string>({ label, options, value, onChange, className }: SegmentedProps<T>) {
  return (
    <div role="group" aria-label={label} className={cn("inline-flex items-center gap-0.5 rounded-md bg-muted p-0.5", className)}>
      {options.map((option) => {
        const active = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            aria-pressed={active}
            onClick={() => onChange(option.value)}
            className={cn(
              "inline-flex h-7 items-center gap-1.5 rounded-[5px] px-2.5 text-[13px] whitespace-nowrap transition-colors",
              active ? "bg-card font-medium text-foreground shadow-sm ring-1 ring-border" : "text-muted-foreground hover:text-foreground",
            )}
          >
            {option.label}
            {option.hint ? (
              <kbd aria-hidden className="font-sans text-[11px] text-dim">
                {option.hint}
              </kbd>
            ) : null}
          </button>
        );
      })}
    </div>
  );
}

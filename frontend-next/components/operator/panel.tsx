import type { HTMLAttributes, ReactNode } from "react";
import { cn } from "@/lib/utils";

type PanelProps = HTMLAttributes<HTMLElement> & {
  eyebrow?: string;
  title?: string;
  action?: ReactNode;
  tone?: "default" | "subtle";
};

/** A titled block. Flat on purpose: one border, no shadow, never nested. */
export function Panel({ eyebrow, title, action, tone = "default", className, children, ...props }: PanelProps) {
  const heading = title ?? eyebrow;
  return (
    <section
      className={cn("rounded-lg border p-4 lg:p-5", tone === "subtle" ? "bg-transparent" : "bg-card", className)}
      {...props}
    >
      {heading || action ? (
        <div className="mb-3 flex items-start justify-between gap-3">
          {heading ? <h3 className="text-base font-semibold first-letter:uppercase">{heading}</h3> : <span />}
          {action}
        </div>
      ) : null}
      {children}
    </section>
  );
}

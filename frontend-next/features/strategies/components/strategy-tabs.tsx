"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import type { ComponentProps, ReactNode } from "react";

import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";

export type StrategySection = { value: string; label: string; content: ReactNode };
export type StrategyTab = { label: string; sections: [StrategySection, ...StrategySection[]] };

/** Other names a link may use. The section values themselves are the older tab names, so old links open as before. */
const ALIASES: Record<string, string> = {
  timeline: "activity",
  manage: "setup",
  money: "limits",
  options: "advanced",
  code: "advanced",
};

/** What the page itself was opened for. It must survive a change of tab. */
function sectionQuery(params: URLSearchParams, section: string | null) {
  const query = new URLSearchParams();
  for (const key of ["idea", "intervention", "fromMode"]) {
    const kept = params.get(key);
    if (kept) query.set(key, kept);
  }
  if (section) query.set("tab", section);
  return query.toString();
}

/** The checklist and shortcuts keep the same context as the tab bar. */
export function StrategySectionLink({ section, ...props }: Omit<ComponentProps<typeof Link>, "href"> & { section: string }) {
  const params = useSearchParams();
  return <Link scroll={false} {...props} href={`?${sectionQuery(params, section)}`} />;
}

/**
 * The strategy page's tabs. `?tab=` names a section, and the tab that holds it opens.
 * Only the open section is mounted, so only its data is read.
 */
export function StrategyTabs({ tabs }: Readonly<{ tabs: [StrategyTab, ...StrategyTab[]] }>) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const wanted = params.get("tab") ?? "";
  const value = ALIASES[wanted] ?? wanted;
  const open = tabs.find((tab) => tab.sections.some((section) => section.value === value)) ?? tabs[0];
  const current = open.sections.find((section) => section.value === value) ?? open.sections[0];

  function hrefFor(next: string) {
    const text = sectionQuery(params, next === tabs[0].sections[0].value ? null : next);
    return text ? `${pathname}?${text}` : pathname;
  }

  return (
    <Tabs
      value={open.sections[0].value}
      onValueChange={(next) => router.replace(hrefFor(next), { scroll: false })}
      className="gap-6"
    >
      <div className="-mx-4 overflow-x-auto border-b px-4 [scrollbar-width:none] lg:mx-0 lg:px-0">
        <TabsList variant="line" aria-label="Strategy" className="h-10! gap-5 p-0">
          {tabs.map((tab) => (
            <TabsTrigger key={tab.label} value={tab.sections[0].value} className="flex-none px-0 after:bottom-0!">
              {tab.label}
            </TabsTrigger>
          ))}
        </TabsList>
      </div>
      <TabsContent key={open.label} value={open.sections[0].value} className="flex min-w-0 flex-col gap-6">
        {open.sections.length > 1 ? (
          <nav aria-label={open.label} className="flex flex-wrap gap-1">
            {open.sections.map((section) => (
              <Link
                key={section.value}
                href={hrefFor(section.value)}
                replace
                scroll={false}
                aria-current={section === current ? "page" : undefined}
                className={cn(
                  "inline-flex min-h-9 items-center rounded-md px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  section === current
                    ? "bg-secondary font-medium text-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {section.label}
              </Link>
            ))}
          </nav>
        ) : null}
        <div key={current.value} className="min-w-0">
          {current.content}
        </div>
      </TabsContent>
    </Tabs>
  );
}

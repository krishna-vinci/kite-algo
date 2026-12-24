"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import type { ReactNode } from "react";

import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

export type UrlTab = { value: string; label: string; content: ReactNode };

/**
 * Tabs whose choice lives in the address, so a link can open the right one and
 * Back works. Only the open tab is mounted, so only its data is fetched.
 */
export function UrlTabs({ tabs, label }: Readonly<{ tabs: UrlTab[]; label: string }>) {
  const router = useRouter();
  const pathname = usePathname();
  const wanted = useSearchParams().get("tab");
  const value = tabs.some((tab) => tab.value === wanted) ? (wanted as string) : tabs[0].value;

  function change(next: string) {
    router.replace(next === tabs[0].value ? pathname : `${pathname}?tab=${next}`, { scroll: false });
  }

  return (
    <Tabs value={value} onValueChange={change} className="gap-6">
      <div className="-mx-4 overflow-x-auto border-b px-4 [scrollbar-width:none] lg:mx-0 lg:px-0">
        <TabsList variant="line" aria-label={label} className="h-10! gap-5 p-0">
          {tabs.map((tab) => (
            <TabsTrigger key={tab.value} value={tab.value} className="flex-none px-0 after:bottom-0!">
              {tab.label}
            </TabsTrigger>
          ))}
        </TabsList>
      </div>
      {tabs.map((tab) => (
        <TabsContent key={tab.value} value={tab.value} className="min-w-0">
          {tab.content}
        </TabsContent>
      ))}
    </Tabs>
  );
}

import type { ReactNode } from "react";

import { BottomTabs, LeftRail } from "@/components/left-rail";
import { RunDrawerProvider } from "@/features/ideas/components/run-drawer";
import { AssistantPanel } from "@/features/assistant/components/assistant-panel";
import { AssistantProvider } from "@/features/assistant/components/assistant-provider";
import { BottomDeck } from "@/features/deck/components/bottom-deck";
import { cn } from "@/lib/utils";
import { TopBar } from "@/components/top-bar";
import type { NavigationItem } from "@/lib/navigation";

type AppShellProps = Readonly<{
  navigation: NavigationItem[];
  activeHref: string;
  children: ReactNode;
}>;

export function AppShell({ navigation, activeHref, children }: AppShellProps) {
  // The Market page is a full-screen grid: it uses the whole width and the whole height.
  const fullWidth = activeHref === "/dashboard" || activeHref === "/options";
  return (
    <RunDrawerProvider>
      <AssistantProvider>
        <div className="flex min-h-dvh">
          <a
            href="#main"
            className="sr-only z-50 rounded-md bg-primary px-3 py-2 font-medium text-primary-foreground focus:not-sr-only focus:fixed focus:top-2 focus:left-2"
          >
            Skip to content
          </a>
          <LeftRail navigation={navigation} activeHref={activeHref} />
          <div className="flex min-w-0 flex-1 flex-col">
            <TopBar />
            <div className="flex min-w-0 flex-1">
              <main
                id="main"
                className={cn(
                  "w-full min-w-0 flex-1",
                  fullWidth
                    ? "pb-24 lg:pb-0"
                    : "mx-auto max-w-[1280px] px-4 pt-5 pb-32 lg:px-8 lg:pt-7 lg:pb-12",
                )}
              >
                {children}
              </main>
              <AssistantPanel />
            </div>
            <BottomDeck />
          </div>
          <BottomTabs navigation={navigation} activeHref={activeHref} />
        </div>
      </AssistantProvider>
    </RunDrawerProvider>
  );
}

"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import {
  BellRing,
  BookOpen,
  BriefcaseBusiness,
  Ellipsis,
  ScanSearch,
  House,
  Layers,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  ShieldAlert,
  Sparkles,
  Workflow,
  type LucideIcon,
} from "lucide-react";

import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { usePendingApprovals } from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { isActive, type NavigationItem } from "@/lib/navigation";
import { cn } from "@/lib/utils";

const ICONS: Record<string, LucideIcon> = {
  "/dashboard": House,
  "/strategies": Workflow,
  "/portfolio": BriefcaseBusiness,
  "/alerts": BellRing,
  "/alerts/screeners": ScanSearch,
  "/assistant": Sparkles,
  "/options": Layers,
  "/journal": BookOpen,
  "/safety": ShieldAlert,
  "/settings": Settings,
};

type NavProps = Readonly<{ navigation: NavigationItem[]; activeHref: string }>;

function ApprovalCount({ className }: Readonly<{ className?: string }>) {
  const count = usePendingApprovals().data?.count ?? 0;
  if (count === 0) return null;
  return (
    <span
      aria-label={`${count} ${count === 1 ? "approval" : "approvals"} waiting`}
      className={cn(
        "flex h-5 min-w-5 items-center justify-center rounded-full bg-warn px-1.5 text-xs font-semibold text-primary-foreground",
        className,
      )}
    >
      {count > 99 ? "99+" : count}
    </span>
  );
}

function NavLink({
  item,
  active,
  onNavigate,
  iconOnly = false,
}: Readonly<{ item: NavigationItem; active: boolean; onNavigate?: () => void; iconOnly?: boolean }>) {
  const Icon = ICONS[item.href] ?? Layers;
  return (
    <Link
      href={item.href}
      onClick={onNavigate}
      aria-current={active ? "page" : undefined}
      aria-label={iconOnly ? item.label : undefined}
      title={iconOnly ? item.label : undefined}
      className={cn(
        "relative flex min-h-11 items-center gap-3 rounded-md px-3 font-medium transition-colors lg:min-h-9",
        iconOnly && "justify-center px-0",
        active
          ? "bg-secondary text-foreground"
          : "text-muted-foreground hover:bg-secondary/60 hover:text-foreground",
      )}
    >
      <Icon className="size-[18px] shrink-0" strokeWidth={1.75} aria-hidden />
      {iconOnly ? null : item.label}
      {item.href === "/strategies" ? (
        <ApprovalCount className={iconOnly ? "absolute -top-1 -right-1 h-4 min-w-4 px-1 text-[10px]" : "ml-auto"} />
      ) : null}
    </Link>
  );
}

const AI_ITEM: NavigationItem = { label: "AI", href: "/assistant", group: "trade" };

/** The assistant's home page. Absent unless the server reports the assistant enabled. Chart Ask buttons still open the panel. */
function AiNav({ iconOnly = false, onNavigate }: Readonly<{ iconOnly?: boolean; onNavigate?: () => void }>) {
  const assistant = useAssistant();
  const active = isActive(AI_ITEM, usePathname() ?? "");
  if (!assistant?.status) return null;
  return <NavLink item={AI_ITEM} active={active} iconOnly={iconOnly} onNavigate={onNavigate} />;
}

const COLLAPSED_KEY = "kite-algo:rail-collapsed";

/** Desktop menu: labelled, grouped by what the owner is doing. Folds to icons to give pages more width. */
export function LeftRail({ navigation, activeHref }: NavProps) {
  const [collapsed, setCollapsed] = useState(false);
  useEffect(() => {
    try {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- read the saved choice once, after hydration
      setCollapsed(window.localStorage.getItem(COLLAPSED_KEY) === "1");
    } catch {
      // Storage blocked: stay expanded.
    }
  }, []);
  function toggle() {
    const next = !collapsed;
    setCollapsed(next);
    try {
      window.localStorage.setItem(COLLAPSED_KEY, next ? "1" : "0");
    } catch {
      // Storage blocked: the choice lasts until reload.
    }
  }
  useEffect(() => {
    document.documentElement.style.setProperty("--rail-w", collapsed ? "56px" : "208px");
    return () => { document.documentElement.style.removeProperty("--rail-w"); };
  }, [collapsed]);
  const ToggleIcon = collapsed ? PanelLeftOpen : PanelLeftClose;
  return (
    <aside
      className={cn(
        "sticky top-0 hidden h-dvh shrink-0 flex-col border-r bg-rail py-4 lg:flex",
        collapsed ? "w-[56px] px-2" : "w-[208px] px-3",
      )}
    >
      <Link
        href="/dashboard"
        aria-label="Kite Algo"
        className={cn("mb-5 text-base font-semibold tracking-tight", collapsed ? "text-center" : "px-3")}
      >
        {collapsed ? "K" : "Kite Algo"}
      </Link>
      <nav aria-label="Primary" className="flex flex-1 flex-col gap-0.5">
        {navigation.map((item, index) => (
          <div key={item.href} className={cn(index > 0 && navigation[index - 1].group !== item.group && "mt-5")}>
            <NavLink item={item} active={isActive(item, activeHref)} iconOnly={collapsed} />
            {item.href === "/alerts" ? <AiNav iconOnly={collapsed} /> : null}
          </div>
        ))}
      </nav>
      <button
        type="button"
        onClick={toggle}
        aria-label={collapsed ? "Expand menu" : "Collapse menu"}
        title={collapsed ? "Expand menu" : "Collapse menu"}
        className={cn(
          "flex min-h-9 items-center gap-3 rounded-md text-[13px] text-muted-foreground outline-none hover:bg-secondary/60 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring",
          collapsed ? "justify-center" : "px-3",
        )}
      >
        <ToggleIcon className="size-[18px] shrink-0" strokeWidth={1.75} aria-hidden />
        {collapsed ? null : "Collapse"}
      </button>
    </aside>
  );
}

/** Phone menu: four everyday pages in reach of a thumb, the rest under More. */
export function BottomTabs({ navigation, activeHref }: NavProps) {
  const [open, setOpen] = useState(false);
  const primary = navigation.filter((item) => item.primary);
  const more = navigation.filter((item) => !item.primary);
  const moreActive = more.some((item) => isActive(item, activeHref)) || isActive(AI_ITEM, activeHref);
  const tab = "relative flex h-14 flex-col items-center justify-center gap-0.5 text-xs font-medium";

  return (
    <>
      <nav
        aria-label="Primary"
        className="fixed inset-x-0 bottom-0 z-40 grid grid-cols-5 border-t bg-rail pb-[env(safe-area-inset-bottom)] lg:hidden"
      >
        {primary.map((item) => {
          const Icon = ICONS[item.href] ?? Layers;
          const active = isActive(item, activeHref);
          return (
            <Link
              key={item.href}
              href={item.href}
              aria-current={active ? "page" : undefined}
              className={cn(tab, active ? "text-foreground" : "text-muted-foreground")}
            >
              <Icon className="size-5" strokeWidth={active ? 2.25 : 1.75} aria-hidden />
              {item.label}
              {item.href === "/strategies" ? <ApprovalCount className="absolute top-0.5 left-1/2 ml-2 h-4 min-w-4 px-1" /> : null}
            </Link>
          );
        })}
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-expanded={open}
          className={cn(tab, moreActive ? "text-foreground" : "text-muted-foreground")}
        >
          <Ellipsis className="size-5" strokeWidth={moreActive ? 2.25 : 1.75} aria-hidden />
          More
        </button>
      </nav>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent side="bottom" aria-describedby={undefined} className="gap-0 rounded-t-xl pb-[max(1rem,env(safe-area-inset-bottom))]">
          <SheetHeader>
            <SheetTitle>More</SheetTitle>
          </SheetHeader>
          <div className="flex flex-col gap-1 px-3">
            <AiNav onNavigate={() => setOpen(false)} />
            {more.map((item) => (
              <NavLink
                key={item.href}
                item={item}
                active={isActive(item, activeHref)}
                onNavigate={() => setOpen(false)}
              />
            ))}
          </div>
        </SheetContent>
      </Sheet>
    </>
  );
}

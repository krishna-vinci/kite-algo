export type NavigationItem = {
  label: string;
  href: string;
  /** Shown in the phone's bottom bar; the rest are under "More". */
  primary?: boolean;
  group: "trade" | "study" | "control";
};

export const navigation: NavigationItem[] = [
  { label: "Market", href: "/dashboard", primary: true, group: "trade" },
  { label: "Strategies", href: "/strategies", primary: true, group: "trade" },
  { label: "Portfolio", href: "/portfolio", primary: true, group: "trade" },
  { label: "Alerts", href: "/alerts", primary: true, group: "trade" },
  { label: "Options", href: "/options", group: "study" },
  { label: "Journal", href: "/journal", group: "study" },
  { label: "Safety", href: "/safety", group: "control" },
  { label: "Settings", href: "/settings", group: "control" },
];

export function isActive(item: NavigationItem, pathname: string): boolean {
  return pathname === item.href || pathname.startsWith(`${item.href}/`);
}

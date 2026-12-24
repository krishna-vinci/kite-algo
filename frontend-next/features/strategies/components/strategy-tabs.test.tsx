import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { StrategySectionLink, StrategyTabs } from "./strategy-tabs";

const nav = vi.hoisted(() => ({ search: "", replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: nav.replace, push: vi.fn() }),
  usePathname: () => "/strategies/s-1",
  useSearchParams: () => new URLSearchParams(nav.search),
}));

const section = (value: string, label: string) => ({ value, label, content: <p>{`${value} body`}</p> });

function show(search: string) {
  nav.search = search;
  return render(
    <StrategyTabs
      tabs={[
        { label: "Overview", sections: [section("overview", "Overview")] },
        { label: "Timeline", sections: [section("activity", "Timeline")] },
        { label: "Performance", sections: [section("performance", "Performance")] },
        {
          label: "Manage",
          sections: [
            section("setup", "Checklist"),
            section("schedule", "Schedule"),
            section("limits", "Money"),
            section("advanced", "Controls and code"),
          ],
        },
      ]}
    />,
  );
}

describe("StrategyTabs", () => {
  beforeEach(() => nav.replace.mockReset());

  it.each([
    ["", "Overview", "overview"],
    ["tab=overview", "Overview", "overview"],
    ["tab=activity", "Timeline", "activity"],
    ["tab=timeline", "Timeline", "activity"],
    ["tab=performance", "Performance", "performance"],
    ["tab=setup", "Manage", "setup"],
    ["tab=manage", "Manage", "setup"],
    ["tab=schedule", "Manage", "schedule"],
    ["tab=limits", "Manage", "limits"],
    ["tab=money", "Manage", "limits"],
    ["tab=advanced", "Manage", "advanced"],
    ["tab=options", "Manage", "advanced"],
    ["tab=something-else", "Overview", "overview"],
  ])("opens %s in %s, and mounts only that section", (search, tab, body) => {
    show(search);
    expect(screen.getByRole("tab", { name: tab })).toHaveAttribute("aria-selected", "true");
    expect(screen.getAllByText(/ body$/).map((node) => node.textContent)).toEqual([`${body} body`]);
  });

  it("links every Manage section and marks the open one", () => {
    show("tab=limits");
    const manage = within(screen.getByRole("navigation", { name: "Manage" }));
    expect(manage.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
      "/strategies/s-1?tab=setup",
      "/strategies/s-1?tab=schedule",
      "/strategies/s-1?tab=limits",
      "/strategies/s-1?tab=advanced",
    ]);
    expect(manage.getByRole("link", { name: "Money" })).toHaveAttribute("aria-current", "page");
    expect(manage.getByRole("link", { name: "Schedule" })).not.toHaveAttribute("aria-current");
  });

  it("keeps the idea and an open intervention when the tab changes, and drops one-time values", async () => {
    show("idea=i-1&intervention=run-9&fromMode=paper&ask=1");
    render(<StrategySectionLink section="schedule">Edit setup</StrategySectionLink>);
    expect(screen.getByRole("link", { name: "Edit setup" })).toHaveAttribute("href", "?idea=i-1&intervention=run-9&fromMode=paper&tab=schedule");
    await userEvent.setup().click(screen.getByRole("tab", { name: "Timeline" }));
    expect(nav.replace).toHaveBeenCalledWith("/strategies/s-1?idea=i-1&intervention=run-9&fromMode=paper&tab=activity", { scroll: false });
  });

  it("goes back to the plain address for Overview", async () => {
    show("tab=schedule");
    await userEvent.setup().click(screen.getByRole("tab", { name: "Overview" }));
    expect(nav.replace).toHaveBeenCalledWith("/strategies/s-1", { scroll: false });
  });
});

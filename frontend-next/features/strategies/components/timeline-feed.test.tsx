import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import { TimelineFeed } from "./timeline-feed";

vi.mock("@/lib/owner/queries", () => ({ useNow: () => Date.parse("2026-12-16T10:15:00Z") }));

it("offers no warning filter when nothing warned and keeps every event", () => {
  render(<TimelineFeed loading={false} error={false} events={[
    { key: "a", at: "2026-12-16T10:10:00Z", tone: "ok", text: "Data resumed" },
    { key: "b", at: "2026-12-16T10:00:00Z", tone: "dim", text: "Run queued" },
  ]} />);
  expect(screen.queryByRole("button", { name: /Warnings only/ })).not.toBeInTheDocument();
  expect(screen.getByText("Data resumed")).toBeInTheDocument();
  expect(screen.getByText("Run queued")).toBeInTheDocument();
});

it("finds older warnings before applying the visible row limit and restores history", async () => {
  const user = userEvent.setup();
  render(<TimelineFeed loading={false} error={false} limit={1} events={[
    { key: "new", at: "2026-12-16T10:10:00Z", tone: "ok", text: "Data resumed" },
    { key: "old", at: "2026-12-16T10:00:00Z", tone: "warn", text: "Stale data" },
  ]} />);
  expect(screen.getByText("Data resumed")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Warnings only (1)" }));
  expect(screen.getByText("Stale data")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Show all" }));
  expect(screen.getByText("Data resumed")).toBeInTheDocument();
});

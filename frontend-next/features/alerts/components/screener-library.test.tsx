import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { confirmWorkflow, getWorkflows, previewAnalysis, workflowAction } from "@/features/assistant/lib/api";

import { ScreenerLibrary } from "./screener-library";

const env = vi.hoisted(() => ({ query: "", watches: true, replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: env.replace, push: vi.fn() }),
  usePathname: () => "/alerts/screeners",
  useSearchParams: () => new URLSearchParams(env.query),
}));
vi.mock("@/features/assistant/components/assistant-provider", () => ({
  useAssistant: () => ({ phase: env.watches ? "ready" : "disabled", status: env.watches ? { watches: true } : null }),
}));
vi.mock("@/features/alerts/components/alerts-list-page", () => ({ ClassicScreeners: () => <p>classic list</p> }));
vi.mock("@/features/assistant/components/workflows", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/features/assistant/components/workflows")>()),
  AssistantWorkflows: ({ section }: { section: string }) => <p>saved {section}</p>,
}));
vi.mock("@/features/assistant/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/features/assistant/lib/api")>()),
  getWorkflows: vi.fn(),
  previewAnalysis: vi.fn(),
  confirmWorkflow: vi.fn(),
  workflowAction: vi.fn(),
}));

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getWorkflows).mockResolvedValue({ workflows: [], notices: [] } as never);
  env.query = "";
  env.watches = true;
});
afterEach(cleanup);

describe("Screeners page", () => {
  it("keeps classic screeners reachable without the assistant", () => {
    env.watches = false;
    env.query = "view=rankings";
    render(<ScreenerLibrary />);

    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByText("classic list")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Assistant screeners are unavailable");
    expect(screen.queryByText("saved rankings")).not.toBeInTheDocument();
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
    expect(getWorkflows).not.toHaveBeenCalled();
    expect(env.replace).not.toHaveBeenCalled();
  });

  it.each([["rankings", "Rankings", "saved rankings"], ["classic", "Classic", "classic list"]])(
    "opens ?view=%s in one row of tabs without redirecting",
    (view, tab, content) => {
      env.query = `view=${view}`;
      render(<ScreenerLibrary />);

      expect(screen.getByText(content)).toBeInTheDocument();
      expect(screen.getAllByRole("tablist")).toHaveLength(1);
      expect(screen.getByRole("tab", { name: tab })).toHaveAttribute("aria-selected", "true");
      expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
      expect(screen.queryByRole("button", { name: "New screener" })).not.toBeInTheDocument();
      expect(getWorkflows).not.toHaveBeenCalled();
      expect(env.replace).not.toHaveBeenCalled();
    },
  );

  it("switches views in the address, keeps an open form and writes nothing", async () => {
    env.query = "scope=paper-b";
    const user = userEvent.setup();
    const view = render(<ScreenerLibrary />);
    await user.click(screen.getByRole("button", { name: "New screener" }));
    await user.type(screen.getByLabelText("Name (optional)"), "Kept");
    await user.click(screen.getByRole("tab", { name: "Classic" }));
    expect(env.replace).toHaveBeenLastCalledWith("/alerts/screeners?scope=paper-b&view=classic");

    env.query = "scope=paper-b&view=classic";
    view.rerender(<ScreenerLibrary />);
    expect(screen.queryByRole("group", { name: "New screener" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "My screeners" }));
    expect(env.replace).toHaveBeenLastCalledWith("/alerts/screeners?scope=paper-b");

    env.query = "scope=paper-b";
    view.rerender(<ScreenerLibrary />);
    expect(screen.getByLabelText("Name (optional)")).toHaveValue("Kept");
    for (const write of [previewAnalysis, confirmWorkflow, workflowAction]) expect(write).not.toHaveBeenCalled();
  });
});

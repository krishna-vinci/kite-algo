import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { MarketPage } from "@/features/market/components/market-page";

const state = vi.hoisted(() => ({ layout: "phone" }));
vi.mock("@/features/assistant/components/assistant-provider", () => ({ useAssistant: () => null }));
vi.mock("@/features/market/hooks/use-layout-mode", () => ({ useLayoutMode: () => state.layout }));
vi.mock("@/features/market/hooks/use-market-hotkeys", () => ({ useMarketHotkeys: () => undefined }));
vi.mock("@/features/market/hooks/use-market-view", () => ({
  useMarketView: () => ({ view: { index: "NIFTY", pair: false, straddle: false, interval: "5m", movers: "1D", sigma: "hist" }, update: vi.fn() }),
}));
vi.mock("@/features/platform/hooks/use-safety-queries", () => ({ useSafetyReadiness: () => ({ data: undefined }) }));
vi.mock("@/features/market/components/market-briefing", () => ({ MarketBriefing: () => <p>Briefing</p> }));
vi.mock("@/features/market/components/market-charts", () => ({ MarketCharts: () => <p>Chart</p> }));
vi.mock("@/features/market/components/movers-panel", () => ({ MoversPanel: () => <p>Movers</p> }));
vi.mock("@/features/market/components/sigma-panel", () => ({ SigmaPanel: () => <p>Sigma panel</p> }));
vi.mock("@/features/market/components/options-panel", () => ({ OptionsPanel: () => <p>Options panel</p> }));
vi.mock("@/features/market/components/global-panel", () => ({ GlobalPanel: () => <p>Global panel</p> }));
vi.mock("@/features/market/components/events-panel", () => ({ EventsPanel: () => <p>Events panel</p> }));

const PANELS = ["Sigma", "Options", "Global", "Events"];

describe("MarketPage", () => {
  beforeEach(() => {
    state.layout = "phone";
  });

  it("mounts one extra panel at a time on a phone, only when asked", async () => {
    const user = userEvent.setup();
    render(<MarketPage />);
    expect(screen.getByText("Briefing")).toBeInTheDocument();
    for (const name of PANELS) expect(screen.queryByText(`${name} panel`)).not.toBeInTheDocument();

    for (const name of PANELS) {
      await user.click(screen.getByRole("button", { name }));
      expect(screen.getByRole("button", { name })).toHaveAttribute("aria-pressed", "true");
      expect(screen.getAllByText(/ panel$/)).toHaveLength(1);
      expect(screen.getByText(`${name} panel`)).toBeInTheDocument();
    }
    await user.click(screen.getByRole("button", { name: "Events" }));
    expect(screen.queryByText("Events panel")).not.toBeInTheDocument();
  });

  it("keeps the laptop tabs with Sigma open", () => {
    state.layout = "tabs";
    render(<MarketPage />);
    expect(screen.getAllByText("Briefing")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Sigma" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("Sigma panel")).toBeInTheDocument();
  });

  it("keeps every panel on a wide screen", () => {
    state.layout = "wide";
    render(<MarketPage />);
    expect(screen.getAllByText("Briefing")).toHaveLength(1);
    for (const name of PANELS) expect(screen.getByText(`${name} panel`)).toBeInTheDocument();
  });
});

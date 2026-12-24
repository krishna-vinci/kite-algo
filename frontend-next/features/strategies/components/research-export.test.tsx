import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ResearchExport, researchExport } from "@/features/strategies/components/research-export";
import type { StrategyReport } from "@/features/strategies/components/strategy-reports";

const report = (over: Partial<StrategyReport> = {}): StrategyReport => ({
  title: "private title",
  summary: "account AB1234",
  metrics: { "Data cutoff": "2026-12-18", price_basis: "split adjusted", "Cash": 5000, account_id: "AB1234" },
  rows: [
    { Stock: "NSE:INFY", close: 1500.5, rank: 1, "Target weight": 0.1, target_quantity: 6, side: "BUY", fee: null, order_id: "ord-secret" },
    { Stock: "token=abc", close: 1 },
  ],
  series: { drift: [1] },
  decision_id: "dec-secret",
  recorded_at: "2026-12-21T04:42:00Z",
  job_id: "job-secret",
  run_id: "run-secret",
  version_id: "ver-secret",
  mode: "paper",
  ...over,
});

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("researchExport", () => {
  it("keeps only comparable fields and no private identifiers or free text", async () => {
    const data = await researchExport(report());
    expect(data).toEqual({
      format: "portfolio-decision/1",
      mode: "paper",
      recorded_at: "2026-12-21T04:42:00Z",
      strategy_version: expect.stringMatching(/^sha256:[0-9a-f]{64}$/),
      cutoff: "2026-12-18",
      price_basis: "split adjusted",
      universe_digest: null,
      rows: [{ symbol: "NSE:INFY", close: 1500.5, rank: 1, target_weight: 0.1, target_quantity: 6, side: "BUY" }],
    });
    expect(JSON.stringify(data)).not.toMatch(/secret|AB1234|private/);
    expect((await researchExport(report())).strategy_version).toBe(data.strategy_version);
    expect((await researchExport(report({ version_id: "other" }))).strategy_version).not.toBe(data.strategy_version);
  });

  it("leaves missing or unclear details unknown instead of guessing", async () => {
    const data = await researchExport(report({
      metrics: { data_cutoff: "2026-12-18T10:15:00+05:30" },
      rows: [{ symbol: "TCS", Target: 10, close: null }],
      version_id: "",
    }));
    expect(data).toMatchObject({ strategy_version: null, cutoff: null, price_basis: null, universe_digest: null });
    expect(data.rows).toEqual([{ symbol: "TCS" }]);
  });
});

describe("ResearchExport", () => {
  it("downloads a local file only when the user asks", async () => {
    const create = vi.fn(() => "blob:decision");
    Object.assign(URL, { createObjectURL: create, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      expect(this.download).toBe("decision-2026-12-18.json");
    });
    const fetch = vi.spyOn(globalThis, "fetch");

    render(<ResearchExport report={report()} />);
    expect(create).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Download for research" }));
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    expect(create).toHaveBeenCalledTimes(1);
    expect(fetch).not.toHaveBeenCalled();
  });
});

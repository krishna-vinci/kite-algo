import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { confirmShareChange, dismissShareChange } from "@/lib/owner/api";

import { ShareChanges } from "./share-changes";

vi.mock("@/lib/owner/api", () => ({
  confirmShareChange: vi.fn().mockResolvedValue({}),
  dismissShareChange: vi.fn().mockResolvedValue({}),
}));

const change = {
  id: "case-1",
  strategy_id: "hs_1",
  tradingsymbol: "ABC",
  before: { quantity: 10, average_price: 1000 },
  after: { quantity: 100, average_price: 100 },
  proposed_ratio: "10:1",
};

describe("ShareChanges", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ShareChanges changes={[change]} names={new Map([["hs_1", "Trend"]])} />
      </QueryClientProvider>,
    );
  });

  it("confirms with new shares first, as the server reads it", async () => {
    expect(screen.getByLabelText("Every")).toHaveValue("1");
    expect(screen.getByLabelText("became")).toHaveValue("10");
    fireEvent.click(screen.getByRole("button", { name: "Yes, correct it" }));
    await waitFor(() => expect(confirmShareChange).toHaveBeenCalledWith("case-1", "10:1"));
  });

  it("can be dismissed without a correction", async () => {
    fireEvent.click(screen.getByRole("button", { name: "No, nothing happened" }));
    await waitFor(() => expect(dismissShareChange).toHaveBeenCalledWith("case-1"));
    expect(confirmShareChange).not.toHaveBeenCalled();
  });
});

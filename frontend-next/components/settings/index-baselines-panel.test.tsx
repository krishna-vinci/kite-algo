import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import { IndexBaselinesPanel } from "@/components/settings/index-baselines-panel";
import { saveBaseline } from "@/lib/settings/api";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

vi.mock("@/lib/settings/api", () => ({
  fetchIndexStatus: async () => ({ complete: true, added_symbols: ["BBB"], removed_symbols: ["CCC"], pending_review_count: 2 }),
  fetchIndexConstituents: async () => ["AAA", "BBB"].map((tradingsymbol) => ({ tradingsymbol, needs_weight_review: true, index_weight: null, baseline_index_weight: null })),
  saveBaseline: vi.fn(async () => ({ status: "success" })),
  refreshLiveMetrics: vi.fn(),
  refreshConstituents: vi.fn(),
}));

it("requires a complete current basket before saving a new baseline", async () => {
  const user = userEvent.setup();
  renderWithQueryClient(<IndexBaselinesPanel />);
  await user.click((await screen.findAllByText("Edit weights"))[0]);
  await user.click(await screen.findByText("Paste a full basket"));
  const paste = screen.getByLabelText("Basket to paste");
  fireEvent.change(paste, {target:{value:"AAA 60\nAAA 20\nCCC 20"}});
  await user.click(screen.getByText("Apply to the table"));
  expect(screen.getByText(/Listed more than once/)).toBeTruthy();
  expect(screen.getByText(/Missing from the paste/)).toBeTruthy();
  expect(screen.getByText(/Not in this index/)).toBeTruthy();
  expect(screen.getByText("Save weights")).toBeDisabled();
  fireEvent.change(paste, {target:{value:"AAA 60%\nBBB 40%"}});
  await user.click(screen.getByText("Apply to the table"));
  expect(saveBaseline).not.toHaveBeenCalled();
  await user.click(screen.getByText("Save weights"));
  await waitFor(() => expect(saveBaseline).toHaveBeenCalledWith("Nifty50", expect.objectContaining({entries:[{symbol:"AAA",weight:60},{symbol:"BBB",weight:40}]})));
});

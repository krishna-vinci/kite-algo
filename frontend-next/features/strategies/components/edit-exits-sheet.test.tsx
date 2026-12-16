import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClientError } from "@/lib/api/client";
import { EditExitsSheet } from "@/features/strategies/components/edit-exits-sheet";
import { fetchOptionExits, saveOptionExits, type OptionExitsResponse } from "@/lib/owner/strategies-v2";
import { setHostedScheduleEnabled } from "@/lib/hosted-strategies/api";
import { renderWithQueryClient } from "@/tests/render-with-query-client";
import { lowerRule, strategyRowV2 } from "@/tests/strategy-v2";

vi.mock("@/lib/owner/strategies-v2", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/owner/strategies-v2")>()),
  fetchOptionExits: vi.fn(),
  saveOptionExits: vi.fn(),
}));
vi.mock("@/lib/hosted-strategies/api", () => ({ setHostedScheduleEnabled: vi.fn() }));

const response: OptionExitsResponse = {
  strategy_id: "hs_condor",
  run_id: "opt_run_1",
  evidence_digest: "digest-1",
  exits: { index_lower: 25733, index_upper: 25836, premium_stop_pct: 100, premium_target_pct: 80, trailing_pct: { activate_pct: 80, giveback_pct: 30 }, time_exit: "23:59", max_loss_inr: 3000 },
  rules: [lowerRule],
};

function open(onOpenChange = vi.fn(), row = strategyRowV2()) {
  renderWithQueryClient(<EditExitsSheet row={row} onOpenChange={onOpenChange} />);
  return onOpenChange;
}

describe("Edit exits sheet", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchOptionExits).mockResolvedValue(response);
    vi.mocked(saveOptionExits).mockResolvedValue({ ...response, evidence_digest: "digest-2" });
  });

  it("shows the current rules, with the distance of each limit from the index", async () => {
    open();
    expect(await screen.findByLabelText(/Range lower/)).toHaveValue(25733);
    expect(screen.getByText("45 pts below the index now.")).toBeInTheDocument();
    expect(screen.getByLabelText(/Time exit/)).toHaveValue("23:59");
    expect(screen.getByRole("button", { name: "Review changes" })).toBeDisabled();
  });

  it("holds Review back while a field is wrong, and says what is wrong", async () => {
    const user = userEvent.setup();
    open();
    const lower = await screen.findByLabelText(/Range lower/);
    await user.clear(lower);
    await user.type(lower, "25800");
    expect(await screen.findByText(/Must be below the index now \(25,778\)/)).toBeInTheDocument();
    expect(lower).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("button", { name: "Review changes" })).toBeDisabled();
  });

  it("reviews the changes before saving, then sends the digest it read", async () => {
    const user = userEvent.setup();
    const onOpenChange = open();
    const lower = await screen.findByLabelText(/Range lower/);
    await user.clear(lower);
    await user.type(lower, "25700");
    expect(screen.getByText("changed")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Review changes" }));

    const sheet = screen.getByRole("dialog");
    expect(within(sheet).getByText("Review changes", { selector: "h2" })).toBeInTheDocument();
    expect(within(sheet).getByText("25,733")).toBeInTheDocument();
    expect(within(sheet).getByText("25,700")).toBeInTheDocument();
    expect(saveOptionExits).not.toHaveBeenCalled();

    await user.click(within(sheet).getByRole("button", { name: "Save changes" }));
    await waitFor(() =>
      expect(saveOptionExits).toHaveBeenCalledWith(
        "hs_condor",
        "opt_run_1",
        "digest-1",
        expect.objectContaining({ index_lower: 25700, index_upper: 25836, trailing_pct: { activate_pct: 80, giveback_pct: 30 }, max_loss_inr: 3000 }),
      ),
    );
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });

  it("goes back to editing from the review, and clearing a field switches that rule off", async () => {
    const user = userEvent.setup();
    open();
    const stop = await screen.findByLabelText(/Premium stop/);
    await user.clear(stop);
    await user.click(screen.getByRole("button", { name: "Review changes" }));
    expect(screen.getByText("Off")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(await screen.findByLabelText(/Premium stop/)).toHaveValue(null);
    await user.click(screen.getByRole("button", { name: "Review changes" }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saveOptionExits).toHaveBeenCalledWith("hs_condor", "opt_run_1", "digest-1", expect.objectContaining({ premium_stop_pct: null })));
  });

  it("shows the server's sentence when the rules changed underneath, and offers a reload", async () => {
    const user = userEvent.setup();
    vi.mocked(saveOptionExits).mockRejectedValue(new ApiClientError(409, { detail: { code: "OPTION_EXITS_STALE", message: "The exit rules changed. Reload them before saving." } }));
    open();
    const lower = await screen.findByLabelText(/Range lower/);
    await user.clear(lower);
    await user.type(lower, "25700");
    await user.click(screen.getByRole("button", { name: "Review changes" }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The exit rules changed. Reload them before saving.");
    await user.click(within(alert).getByRole("button", { name: "Reload the rules" }));
    await waitFor(() => expect(fetchOptionExits).toHaveBeenCalledTimes(2));
  });

  it("closes with Escape and with Cancel without saving", async () => {
    const user = userEvent.setup();
    const onOpenChange = open();
    await screen.findByLabelText(/Range lower/);
    await user.keyboard("{Escape}");
    expect(onOpenChange).toHaveBeenCalledWith(false);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(saveOptionExits).not.toHaveBeenCalled();
  });

  it("pauses the strategy from the sheet and says its exit rules keep running", async () => {
    const user = userEvent.setup();
    vi.mocked(setHostedScheduleEnabled).mockResolvedValue({} as never);
    open();
    await screen.findByLabelText(/Range lower/);
    expect(screen.getByText(/Exit rules keep running/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Pause" }));
    await waitFor(() => expect(setHostedScheduleEnabled).toHaveBeenCalledWith("hs_condor", false));
  });

  it("offers a retry when the rules cannot be loaded", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchOptionExits).mockRejectedValueOnce(new Error("down"));
    open();
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not load the exit rules/i);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByLabelText(/Range lower/)).toHaveValue(25733);
  });
});

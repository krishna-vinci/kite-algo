import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import * as api from "@/lib/owner/api";

import { KeepOvernight, UnknownKeeps } from "./keep-overnight";

vi.mock("@/lib/owner/api");

const wrap = (node: React.ReactNode) => render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(api.previewKeepOvernight).mockResolvedValue({ extra_cash_inr: 800, can_convert: true, refusal_code: null } as never);
});

it("shows the money needed and uses the same request again after a lost answer", async () => {
  vi.mocked(api.keepOvernight).mockRejectedValueOnce(new Error("lost")).mockResolvedValueOnce({ status: "converted", quantity: 2 } as never);
  wrap(<KeepOvernight strategyId="hs_1" exchange="NSE" symbol="ITC" held={2} />);
  fireEvent.click(screen.getByRole("button", { name: "Keep overnight" }));
  expect(await screen.findByText(/Extra money needed now: ₹800/)).toBeInTheDocument();
  const keep = () => fireEvent.click(screen.getByRole("button", { name: "Keep overnight" }));
  keep();
  expect(await screen.findByText("lost")).toBeInTheDocument();
  keep();
  await waitFor(() => expect(api.keepOvernight).toHaveBeenCalledTimes(2));
  const [first, second] = vi.mocked(api.keepOvernight).mock.calls;
  expect(first[2]).toBe(2);
  expect(second[3]).toBe(first[3]);
});

it("does not allow more shares than the strategy holds", async () => {
  wrap(<KeepOvernight strategyId="hs_1" exchange="NSE" symbol="ITC" held={2} />);
  fireEvent.click(screen.getByRole("button", { name: "Keep overnight" }));
  fireEvent.change(await screen.findByLabelText(/Shares to keep/), { target: { value: "3" } });
  expect(screen.getByText("Enter a number from 1 to 2.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Keep overnight" })).toBeDisabled();
});

it("asks the owner what Kite shows when the outcome is unknown", async () => {
  vi.mocked(api.fetchUnknownKeeps).mockResolvedValue({ conversions: [{ id: "c1", quantity: 2, tradingsymbol: "ITC" }] } as never);
  vi.mocked(api.resolveKeep).mockResolvedValue({} as never);
  wrap(<UnknownKeeps strategyId="hs_1" />);
  fireEvent.click(await screen.findByRole("button", { name: "Kite still shows MIS" }));
  await waitFor(() => expect(api.resolveKeep).toHaveBeenCalledWith("hs_1", "c1", false));
});

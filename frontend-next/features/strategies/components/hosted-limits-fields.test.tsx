import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import {
  EMPTY_LIMITS,
  LimitsFields,
  limitsDraftFromPolicy,
  limitsPayload,
  type LimitDraft,
} from "./hosted-limits-fields";

function Harness() {
  const [limits, setLimits] = useState<LimitDraft>(EMPTY_LIMITS);
  return (
    <>
      <LimitsFields limits={limits} onChange={setLimits} />
      <output data-testid="payload">{JSON.stringify(limitsPayload(limits))}</output>
    </>
  );
}

describe("the one-limit form", () => {
  it("shows one required limit and one optional limit, and says a sell is never stopped", async () => {
    render(<Harness />);
    expect(screen.getByLabelText("Money for this strategy (₹)")).toBeInTheDocument();
    expect(screen.getByLabelText("Stop buying for the day after losing (₹)")).toBeInTheDocument();
    expect(screen.getAllByRole("textbox")).toHaveLength(2);
    expect(screen.getByText(/never stop a sell/i)).toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("Money for this strategy (₹)"), "250000");
    expect(screen.getByTestId("payload")).toHaveTextContent('{"allocation_inr":250000}');
  });

  it("sends only the two fields and ignores any other limit the server still returns", () => {
    const draft = limitsDraftFromPolicy({
      allocation_inr: 100000,
      daily_loss_budget_inr: 5000,
      per_instrument_notional_inr: 20000,
      gross_notional_inr: 90000,
    });
    expect(limitsPayload(draft)).toEqual({ allocation_inr: 100000, daily_loss_budget_inr: 5000 });
  });
});

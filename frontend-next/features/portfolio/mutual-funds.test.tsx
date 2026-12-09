import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MutualFundsTab } from "./mutual-funds";

const none = { available: true, stale: false, as_of: null, holdings: [], sips: [], orders: [] };

describe("MutualFundsTab", () => {
  it("does not call unknown funds empty", () => {
    const { rerender } = render(<MutualFundsTab funds={{ ...none, available: false }} />);
    expect(screen.getByText("Mutual funds could not be loaded")).toBeInTheDocument();
    rerender(<MutualFundsTab funds={none} />);
    expect(screen.getByText("No mutual funds")).toBeInTheDocument();
  });

  it("shows a SIP with its amount and next date", () => {
    const sip = {
      sip_id: "1", tradingsymbol: "INF1", fund: "Index Fund", status: "ACTIVE",
      instalment_amount: 1000, frequency: "monthly", next_instalment: "2099-01-05",
    };
    render(<MutualFundsTab funds={{ ...none, sips: [sip] }} />);
    expect(screen.getByText("₹1,000")).toBeInTheDocument();
    expect(screen.getByText("Monthly, next on 5 Jan 2099")).toBeInTheDocument();
  });

  it("does not show an instalment date that has passed", () => {
    const sip = {
      sip_id: "2", tradingsymbol: "INF2", fund: "Old", status: "ACTIVE",
      instalment_amount: 2000, frequency: "monthly", next_instalment: "2020-02-06",
    };
    render(<MutualFundsTab funds={{ ...none, sips: [sip] }} />);
    expect(screen.getByText("Monthly")).toBeInTheDocument();
  });
});

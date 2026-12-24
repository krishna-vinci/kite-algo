import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { NetResult } from "@/features/journal/components/net-result";
import { fromTotals } from "@/features/journal/lib/net-result";

const facts = fromTotals({ environment: "paper", gross: 331.5, charges: 22, net: 309.5, trades: 1 });

describe("NetResult", () => {
  it("shows gross, estimated charges, net and the source", () => {
    render(<NetResult facts={facts} />);
    expect(screen.getByText("+₹331.50")).toBeInTheDocument();
    expect(screen.getByText("Estimated charges")).toBeInTheDocument();
    expect(screen.getByText("₹22")).toBeInTheDocument();
    expect(screen.getByText("+₹309.50")).toBeInTheDocument();
    expect(screen.getByText(/practice estimate/)).toBeInTheDocument();
    expect(screen.getByText("Fee schedule date not recorded.")).toBeInTheDocument();
  });

  it("shows a schedule date and items only when they explain the whole amount", () => {
    const view = render(<NetResult facts={{ ...facts, scheduleDate: "2026-04-01", items: [{ label: "STT", amount: 22 }] }} />);
    expect(screen.getByText("STT")).toBeInTheDocument();
    expect(screen.getByText("Fee schedule dated 2026-04-01.")).toBeInTheDocument();
    view.rerender(<NetResult facts={{ ...facts, items: [{ label: "STT", amount: 10 }] }} />);
    expect(screen.queryByText("STT")).not.toBeInTheDocument();
    expect(screen.getByText("Charges are not itemised.")).toBeInTheDocument();
  });

  it("says the net is not known without charges", () => {
    render(<NetResult facts={fromTotals({ environment: "live", gross: 50, charges: null, net: 50 })} />);
    expect(screen.getByText(/net result is not known/)).toBeInTheDocument();
    expect(screen.getAllByText("Not known")).toHaveLength(2);
  });
});

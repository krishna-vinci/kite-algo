import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AnalysisFields, type Analysis } from "./analysis-fields";

const value: Analysis = {
  kind: "analysis", analysis: "movement", sector: null, windows: [5], direction: "all", emas: [20], rsi: 14, lookback: 20,
  formulas: {}, schedule: "manual", minutes: 5, retention: 0, placement: "mine",
};

function Form({ submit }: { submit: (v: Analysis) => void }) {
  const [v, setV] = useState(value);
  return (
    <form onSubmit={e => { e.preventDefault(); submit(v); }}>
      <AnalysisFields value={v} onChange={setV} />
      <button type="submit">Preview</button>
    </form>
  );
}

afterEach(cleanup);

describe("AnalysisFields", () => {
  it("never submits an older value while the field shows invalid text", async () => {
    const submit = vi.fn();
    const user = userEvent.setup();
    render(<Form submit={submit} />);
    const field = screen.getByLabelText("Time ranges (minutes)");

    await user.clear(field);
    await user.type(field, "abc");
    await user.click(screen.getByRole("button", { name: "Preview" }));

    expect(submit).not.toHaveBeenCalled();
    expect(field).toHaveValue("abc");
    expect(field).toHaveAttribute("aria-invalid", "true");
  });

  it("applies valid typing on Enter without needing a blur", async () => {
    const submit = vi.fn();
    const user = userEvent.setup();
    render(<Form submit={submit} />);
    const field = screen.getByLabelText("Time ranges (minutes)");

    await user.clear(field);
    await user.type(field, "15, 60{Enter}");

    expect(submit).toHaveBeenCalledWith(expect.objectContaining({ windows: [15, 60] }));
    expect(field).toHaveValue("15, 60");
  });
});

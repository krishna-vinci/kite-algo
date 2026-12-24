import type { ChargesBasis, NetResultFacts } from "@/features/journal/lib/net-result";
import { gainClass, rupees, signedRupees } from "@/lib/format";
import { cn } from "@/lib/utils";

const CHARGE_LABELS: Record<ChargesBasis, string> = {
  actual: "Actual charges",
  estimated: "Estimated charges",
  mixed: "Charges, part actual and part estimated",
  recorded: "Recorded charges (estimate or actual not stated)",
  unknown: "Charges",
};

/** Read-only: how gross becomes net, and how far the charges can be trusted. */
export function NetResult({ facts, title = "How the net result is worked out" }: Readonly<{ facts: NetResultFacts; title?: string }>) {
  const { gross, charges, net, basis, incomplete, open, items = [] } = facts;
  // Never show a breakdown that does not explain the whole amount.
  const itemised = charges != null && items.length > 0 && Math.abs(items.reduce((sum, item) => sum + item.amount, 0) - charges) < 0.01;
  const chargeText = charges == null ? "Not known" : incomplete ? `At least ${rupees(charges)}` : rupees(charges);

  return (
    <section aria-label={title} className="rounded-lg border px-3 py-2.5 text-[13px]">
      <h3 className="font-medium">{title}</h3>
      <dl className="mt-1.5 grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-1 tabular-nums">
        <dt>{open ? "Gross, at the last price" : "Gross, before charges"}</dt>
        <dd className="text-right">{signedRupees(gross)}</dd>
        <dt>
          {CHARGE_LABELS[basis]}
          {open && charges != null ? " so far" : ""}
        </dt>
        <dd className="text-right">{chargeText}</dd>
        {itemised
          ? items.map((item) => (
              <div key={item.label} className="contents text-dim">
                <dt className="pl-3">{item.label}</dt>
                <dd className="text-right">{rupees(item.amount)}</dd>
              </div>
            ))
          : null}
        <dt className="border-t pt-1 font-medium">Net, after charges</dt>
        <dd className={cn("border-t pt-1 text-right font-medium", gainClass(net))}>{signedRupees(net)}</dd>
      </dl>
      <div className="mt-1.5 flex flex-col gap-0.5 text-xs text-dim">
        {charges == null || incomplete ? <p className="text-warn">Charges are missing, so the net result is not known.</p> : null}
        {incomplete && facts.netOfKnown != null ? <p>After only the known charges it would be {signedRupees(facts.netOfKnown)}. The real result is lower.</p> : null}
        {open ? <p>Still open. Charges for closing it are not included.</p> : null}
        {facts.warning ? <p className="text-warn">{facts.warning}</p> : null}
        <p>Source: {facts.source}</p>
        {facts.scheduleDate ? <p>Fee schedule dated {facts.scheduleDate}.</p> : basis === "estimated" ? <p>Fee schedule date not recorded.</p> : null}
        {charges != null && !itemised ? <p>Charges are not itemised.</p> : null}
      </div>
    </section>
  );
}

import { Empty, Surface } from "@/components/shared/page";
import { StackedRow } from "@/features/portfolio/stacked-row";
import { clockTime, gainClass, plainWord, price, rupees, signedPercent, signedRupees } from "@/lib/format";
import type { MutualFunds } from "@/lib/owner/types";

const calendarDate = (value: string) =>
  new Date(`${value.slice(0, 10)}T00:00:00+05:30`).toLocaleDateString("en-IN", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "Asia/Kolkata",
  });

/** Kite can report an instalment date that has already passed; that is not useful to show. */
const upcoming = (value: string | null) =>
  Boolean(value) && (value as string).slice(0, 10) >= new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });

export function MutualFundsTab({ funds }: Readonly<{ funds: MutualFunds }>) {
  if (!funds.available) {
    return (
      <Surface>
        <Empty title="Mutual funds could not be loaded">Kite did not answer. The app tries again in a minute.</Empty>
      </Surface>
    );
  }
  if (funds.holdings.length + funds.sips.length + funds.orders.length === 0) {
    return (
      <Surface>
        <Empty title="No mutual funds">Funds and SIPs you hold through Zerodha Coin show here.</Empty>
      </Surface>
    );
  }
  return (
    <div className="flex flex-col gap-6">
      {funds.stale ? (
        <p className="text-warn">Kite is not answering for mutual funds. This is from {clockTime(funds.as_of)}.</p>
      ) : null}
      {funds.holdings.length > 0 ? (
        <section className="flex flex-col gap-2">
          <h2 className="font-medium">Funds you hold</h2>
          <Surface>
            <ul className="divide-y">
              {funds.holdings.map((row) => {
                const cost = row.value - row.pnl;
                return (
                  <StackedRow
                    key={`${row.tradingsymbol}:${row.folio}`}
                    title={row.fund ?? row.tradingsymbol}
                    note={`${row.quantity.toLocaleString("en-IN", { maximumFractionDigits: 3 })} units at ${price(row.average_price)}, now ${price(row.last_price)}`}
                    right={rupees(row.value, 0)}
                    rightNote={
                      <span className={gainClass(row.pnl)}>
                        {signedRupees(Math.round(row.pnl))}
                        {cost > 0 ? ` (${signedPercent((row.pnl / cost) * 100)})` : ""}
                      </span>
                    }
                  />
                );
              })}
            </ul>
          </Surface>
        </section>
      ) : null}
      {funds.sips.length > 0 ? (
        <section className="flex flex-col gap-2">
          <h2 className="font-medium">SIPs</h2>
          <Surface>
            <ul className="divide-y">
              {funds.sips.map((row) => (
                <StackedRow
                  key={row.sip_id}
                  title={row.fund ?? row.tradingsymbol}
                  note={[plainWord(row.frequency), upcoming(row.next_instalment) ? `next on ${calendarDate(row.next_instalment as string)}` : ""]
                    .filter(Boolean)
                    .join(", ")}
                  right={rupees(row.instalment_amount, 0)}
                  rightNote={plainWord(row.status)}
                />
              ))}
            </ul>
          </Surface>
        </section>
      ) : null}
      {funds.orders.length > 0 ? (
        <section className="flex flex-col gap-2">
          <h2 className="font-medium">Fund orders, last 7 days</h2>
          <Surface>
            <ul className="divide-y">
              {funds.orders.map((row) => (
                <StackedRow
                  key={row.order_id}
                  title={`${row.transaction_type === "SELL" ? "Sell" : "Buy"} ${row.fund ?? row.tradingsymbol}`}
                  note={row.status_message ?? ""}
                  right={row.amount ? rupees(row.amount, 0) : `${row.quantity ?? 0} units`}
                  rightNote={plainWord(row.status)}
                />
              ))}
            </ul>
          </Surface>
        </section>
      ) : null}
    </div>
  );
}

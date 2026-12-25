# Read the market workspace

[Documentation](../README.md) / [User guides](../README.md#user-guides) / Market workspace

Open **Market** from the navigation. This page answers three questions: what is the index doing, which stocks are moving it, and what do my strategies need from me? Reading it places no orders.

## Five-minute tour

1. **Read the strategy line.** Real money and Practice results appear separately. **Review strategies** opens the full list.
2. **Choose an index.** Pick NIFTY 50, BANK NIFTY or **Both**, then choose a candle interval.
3. **Open Movers.** **Treemap** shows the shape of the move. **Leaders / Laggards** lists the stocks pulling the index up or down.
4. **Select a stock.** The chart changes to that stock. Press `Esc` to return to the index.
5. **Check the context.** Look at **Sigma**, **Options**, **Global** and **Events**. Small screens show them as tabs.

| Key | Action |
| --- | --- |
| `1`, `2`, `3` | NIFTY, BANK NIFTY, both |
| `T` | Switch the Movers view |
| `S` | Switch sigma between past moves and option IV |
| `Esc` | Clear the selected stock |

The charts can also open in a separate tab.

## What the numbers mean

| Label | Plain meaning | Common misreading |
| --- | --- | --- |
| **Points** | A stock's estimated contribution to the index move. It depends on both its price change and its index weight. | The biggest percentage gainer may contribute few points. |
| **Top 3 share** | How much of all points added, or taken away, came from three stocks. | A rising index can rest on very few names. |
| **σ levels** | A range based on past moves or option IV over the chosen horizon. | Price can move beyond 1σ or 2σ. These are estimates. |
| **PCR** | Put open interest compared with call open interest. | It cannot tell you who bought, who sold or why. |
| **Max pain** | The strike where option buyers would collectively receive the least at expiry, given current open interest. | It moves as open interest changes. It is no price target. |
| **ATM IV** | Volatility implied by options near the current price. | High IV says options are expensive relative to a calmer assumption. It gives no direction. |

### Worked example

NIFTY is up 80 points. Movers shows a large **Top 3 share** and more red stocks than green. The move is narrow. You could ask the [assistant](assistant.md) *"How many NIFTY 50 stocks gained in the last hour?"*, or create an [alert](alerts.md) at a level you care about.

## See what you own

Open **Portfolio** for a view of the connected Kite account.

| Tab | Use it to answer |
| --- | --- |
| **Holdings** | Which shares do I own, and which strategy owns them? Units no strategy claims are marked **Yours**. |
| **Mutual funds** | What funds does Kite report? |
| **Positions** | Which positions are open or were closed today? |
| **Today's orders** | What was ordered, filled, cancelled or refused, and why? |

Each eligible holding has an **Alert** link that opens the alert form with that share selected.

Portfolio reflects the Kite account. Practice positions live under **Strategies** and **Journal**.

## What can go wrong?

| You see | Do this |
| --- | --- |
| A price that does not move | Check the time beside the panel and whether the market is open. A page can load successfully with an old quote. |
| **Showing saved portfolio** | Kite could not be read. Check the timestamp, then **Settings → Login**. Avoid sizing a decision from this copy. |
| Stock points do not add up to the index move | A constituent weight or quote may be stale. Treat contributions as estimates. |
| Mutual funds show **Not known** | The value was unavailable. It does not mean zero. |
| An event is marked **Time not confirmed** | Verify the time with the original source before planning around it. |

**Next:** [Create an alert](alerts.md) · [Scan a stock list](screeners.md) · [Read an option chain](options.md)

Implementation: [Market page](../../frontend-next/features/market/components/market-page.tsx) · [Portfolio page](../../frontend-next/features/portfolio/portfolio-page.tsx)

# Explore and practise options trades

[Documentation](../README.md) / [User guides](../README.md#user-guides) / Options

The **Options** page brings an option chain, open interest, implied volatility and a payoff builder together. You can learn from all of it without submitting anything. The walkthrough below uses **Practice**.

Options can lose their whole premium quickly. Some sold positions have no fixed maximum loss. Lot sizes, expiry rules and margins change, so check the current contract.

## Read a chain in four steps

1. Choose NIFTY, BANK NIFTY, FINNIFTY or SENSEX, then an expiry.
2. Find the strike nearest the current price. This is **at the money**.
3. Start with **Basic**, then look at **Greeks** and **OI**.
4. Switch the right-hand panel to **Open interest and IV** for charts, or **Builder** for a trade.

| Term | Meaning |
| --- | --- |
| **Call / put** | A right linked to a rise / fall in the underlying |
| **Premium** | Option price per unit. Multiply by lot size for rupees. |
| **Bid and ask** | Prices buyers and sellers are quoting. A wide gap makes entry and exit expensive. |
| **OI** | Contracts still open. It cannot identify the buyer or seller who started them. |
| **IV** | Volatility implied by the premium |
| **Delta** | Approximate premium change for a one-point move in the underlying |
| **Theta** | Approximate premium change as time passes |
| **Vega** | Sensitivity to a change in IV |
| **Gamma** | How quickly delta changes |

Greeks describe the present estimate. They change as price, time and volatility change.

## Build a bull call spread in Practice

A bull call spread buys a call and sells a higher-strike call with the same expiry. Loss and profit are both limited if the spread is intact through expiry.

1. Open **Options → Builder** and choose **Bull call spread**.
2. Check both legs: one **buy**, one **sell**, equal lots, the same expiry and a higher sold strike.
3. Read the summary before changing anything: maximum loss, maximum profit, breakeven, estimated margin and chance of profit.
4. Review the suggested **Exit rules** and decide whether the time exit fits.
5. Confirm that **Practice** is selected.
6. Choose **Plan** if this follows a written plan, or **Intuition** if it does not. This tag helps later review.
7. Enter Practice money and name the strategy.
8. Read **Most you can lose**, then choose **Trade on practice**.

If the market is closed, it queues for the next open.

### Work through the payoff

These invented figures use a lot size of 50 to keep the arithmetic simple.

| Item | Calculation | Result |
| --- | --- | --- |
| Buy the 24,000 call | Pay 120 | −120 |
| Sell the 24,100 call | Receive 75 | +75 |
| Net cost | 120 − 75 = 45 per unit | ₹2,250 |
| Maximum loss at expiry | Net cost × 50 | **₹2,250** |
| Maximum profit at expiry | (100-point width − 45) × 50 | **₹2,750** |
| Breakeven at expiry | 24,000 + 45 | **24,045** |

Charges and slippage worsen these results. Before expiry, the spread can show a loss even when the index is above 24,045.

On the chart, the solid line is the expiry result and the dashed line is an estimate for today. Shading shows modelled 1σ and 2σ ranges. Neither range is a guarantee.

## Compare ready-made structures

| Structure | View it expresses | Loss shape |
| --- | --- | --- |
| Buy a call or put | A large move up or down | Premium paid |
| Bull call or bear put spread | A moderate directional move | Limited |
| Long straddle or strangle | A large move either way | Premium paid |
| Iron condor | Price remains in a range | Limited while all legs are intact |
| Short straddle or strangle | Price remains in a range | **Not limited** |

"Limited" assumes every leg fills and remains in place. A missing hedge can leave a different and much larger risk. You can edit legs from the chain to study a payoff. A custom shape the builder does not recognise cannot be launched.

## Set exits you can explain

All percentages use the **entry net premium** unless the field says otherwise.

| Rule | Plain meaning |
| --- | --- |
| Index lower or upper | Exit when the index reaches this level |
| Premium stop | Exit after the premium moves against you by this percentage |
| Premium target | Exit after reaching this gain |
| Max loss | Exit after this rupee loss. Empty means no cap. |
| Trail the profit | Starts after a chosen gain, then exits if you give back too much |
| Time exit | Close at a chosen time |

With time exit off, a trade can stay open overnight until another rule or expiry.

An exit rule is a trigger. In a fast or thin market, the final loss can exceed the trigger amount. The app exits the strategy as a group and, for hedged short options, buys back the short leg before selling its hedge.

**Example:** a short-premium trade receives ₹4,000. A 50% premium stop triggers near a ₹2,000 loss before execution costs. A gap could produce a larger loss.

## Monitor and review

Open the setup under **Strategies**. Check the linked option run, every leg, active exit rules and recent update time. A finished job does not mean the trade is closed.

After the exit, ask:

- Did both legs fill at sensible prices?
- Which rule closed it?
- What was the result after charges?
- Was it tagged Plan, and did it follow the plan?
- Would the position have survived a gap?

You can create a [position alert](alerts.md#watch-options-and-positions) for profit given back or distance to an exit. The alert is an extra pair of eyes and does not replace the exit.

## About real money

The builder has a **Real money** choice, subject to server and account controls. The current page restricts it to **one lot** of an iron condor, bull call spread or bear put spread and sends a request to **Approvals**. These restrictions reduce the possible shapes. They do not make a trade suitable or establish live readiness.

This guide stops at Practice. Read [monitoring and limits](monitoring-and-limits.md) and the [qualification criteria](../operations/autonomy-qualification.md) first.

## What can go wrong?

| Symptom | Check |
| --- | --- |
| No expiries or strikes | Wait for option prices to load, then retry. Check the broker session and market hours. |
| **Waiting for the preview** | The server has not confirmed the current legs. Old figures should not be used. |
| Margin unavailable | Treat the requirement as unknown. |
| IV or Greeks missing | The quote may be absent, old or unsuitable for calculation. |
| Payoff differs from current P&L | Check whether you are comparing expiry with today, and include charges. |
| One leg appears missing | Treat this as urgent. Inspect recorded fills before starting anything else. |
| Expiry is near | Prices and Greeks can change quickly. Check settlement rules for the exact contract. |

To study the strategy code, follow the [two-leg Practice spread](../../examples/hosted_platform/autonomy/h1_paper_spread.py).

Implementation: [options page](../../frontend-next/features/options/components/options-chain-page.tsx) · [exit fields](../../frontend-next/features/options/components/exits-panel.tsx) · [server protection](../../backend/options/protection/)

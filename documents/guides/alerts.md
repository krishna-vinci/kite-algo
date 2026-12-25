# Create useful alerts

[Documentation](../README.md) / [User guides](../README.md#user-guides) / Alerts

An alert watches a condition and tells you when it happens. **Alerts never place orders.** Open **Alerts → New alert** to begin.

## Create your first alert

This example watches NIFTYBEES and shows the result in the app only.

1. Under **What to watch**, choose **Stock or contract** and search for `NIFTYBEES`.
2. Check the price and its label. If no price appears, fix that before relying on the alert.
3. Under **Tell me when**, choose **Price**, then **Crosses above**. Enter a level above the displayed price.
4. Under **How often**, choose **Once**.
5. Under **Send to**, leave outside destinations clear. In-app delivery is always included.
6. Read the sentence at the bottom. It says exactly what will be saved.
7. Choose **Create alert**. Use **Save as draft** if you want to keep it switched off.

The alert appears under **Watching**. After it fires, look under **Triggered**. Open it to see **When it fired**, or change **How often**.

## Choose the right rule

| I want to know… | Choose | Example |
| --- | --- | --- |
| When a price passes a level | **Price** | Crosses above ₹250 |
| When the day's move is large | **% today** | Down by 2% |
| When one candle moves sharply | **% in one candle** | Falls by 1% in a 15-minute candle |
| When an indicator reaches a level | **Indicator** | RSI 14 crosses above 60 |
| When any stock in a list qualifies | **Watch a stock list instead** | A price rule across a saved list |
| When an options premium changes | **Options** | A straddle falls 20% from its high |
| When my position needs attention | **My position** | Within 10 points of the stop |

**A crossing needs movement.** If the price is already above ₹250, *crosses above ₹250* waits for it to go below and return. Under **Advanced**, tick **Tell me straight away if it is already true** if you want an immediate message.

### Live price or completed candle?

- **Live price** checks price updates. It reacts quickly and can fire on a brief spike.
- **Completed candle** waits for the candle to close. It arrives later and filters moves that reverse within the candle.

## Decide how often to hear about it

| Choice | Behaviour | Good fit |
| --- | --- | --- |
| **Once** | Tells you the first time, then finishes | A level that prompts a review |
| **Once a day** | At most once per trading day | A daily condition |
| **Every time** | Each time it happens again | Repeated crossings |
| **Keep reminding** | Repeats at your interval while true | Something you must not miss |

For a noisy level, open **Advanced** and set a wait between messages, a daily maximum, or **Fire again only after the price returns to**. For example, an alert above ₹250 that becomes ready again below ₹248 will ignore small moves around ₹250.

## Combine conditions

Open **Advanced** to add three kinds of condition:

- **Only when all of these are true too**
- **At least one of these is true**
- **None of these is true**

Example: price crosses above the 50-period average, RSI is above 55, and the rule holds for two completed candles. Start with one condition, confirm that it behaves as expected, then add another.

**Edit as text** exposes the stored definition for rules the form cannot show. The [workflow format](../workflow-format.md) describes it.

## Watch options and positions

**Options** can combine contracts into one number.

| Choice | What it follows |
| --- | --- |
| **Straddle** or **Strangle**, **Fixed strike** | The same contracts until expiry |
| **Straddle** or **Strangle**, **Follow the money** | Contracts near the current price. A strike change restarts the comparison and does not fire by itself. |
| **Choose contracts** | Two to eight contracts, each added or subtracted |
| **IV and open interest** | Recorded NIFTY measures for the nearest expiry |

Premium is **per share**. A ₹180 straddle with an illustrative lot size of 50 represents ₹9,000 of premium.

NIFTY IV and open-interest measures are recorded every five minutes across five strikes on each side of the price. These alerts can arrive about five minutes late. IV rank needs 60 recorded trading days.

**My position** follows an open Practice or live position. You can watch profit or loss, profit given back, or the distance to an exit. For a loss, use a minus sign such as `-1500`. The alert follows changes in quantity and ends when the position closes. A stop price typed here creates a message only. It does not protect the position.

## Questions you can turn into alerts

- "Tell me if my Practice spread gives back ₹1,000 of profit."
- "Tell me when this share is down 3% today."
- "Tell me when the 20-period average crosses the 50-period average on a completed candle."
- "Remind me every 15 minutes while this condition stays true."

Create these through the form. For the NIFTY breadth rules the assistant can prepare, see [scheduled reports and rules](assistant.md#schedule-a-report-or-rule).

## What can go wrong?

| Symptom | Check |
| --- | --- |
| Nothing fired | Is it a draft or paused? Did the condition cross, or was it already true? Is the candle complete? |
| It fired once and stopped | That is **Once**. Change **How often**, or choose to watch again. |
| Status is unknown | Missing or stale input is treated as unknown. Read the reason on the alert page. |
| It shows in the app but not on your phone | The rule worked. Check the alert's **Deliveries** and follow [delivery troubleshooting](delivery.md#troubleshoot-a-missing-message). |
| A contract alert ended | The contract expired. Alerts on a fixed contract do not roll to the next one. |
| A list is refused | The list may contain several exchanges. Use one exchange per list. |
| Every alert is quiet | Open **Alerts → Delivery and health → Health**. The checker may not be running or may have no fresh prices. |

**Pause** keeps an alert for later. **Archive** removes it from normal view. **Delete** permanently removes the definition while keeping the record of messages already sent.

**Next:** [Set up phone delivery](delivery.md) · [Find stocks with a scan](screeners.md)

Implementation: [alert editor](../../frontend-next/features/alerts/components/unified-alert-editor.tsx) · [alert engine](../../backend/alerts/engine.py)

# Monitor strategies and understand limits

[Documentation](../README.md) / [User guides](../README.md#user-guides) / Monitoring and limits

Use this guide to answer: is the system healthy, what is at risk, and what will a control actually do? Learn it in Practice before you need it.

## A daily check

### Before the session

1. Open **Safety → Current state**. Read every failed check.
2. Check **Settings → Login** if the broker session has expired.
3. Open **Strategies**. Look at **Approvals waiting** and **Needs action**.
4. Confirm the schedule and money for anything due today.
5. Check one market price and its timestamp.

### During the session

- Review holdings and the nearest exit for each open setup.
- Read refused or uncertain requests before running anything again.
- Treat a missing price as unknown.

### After the session

- Compare requested and filled quantities.
- Look for open positions you expected to be closed.
- Read the result after charges in **Journal**.
- Pause schedules you no longer want.

## Know which limit does what

| Control | Where | Effect | What it leaves alone |
| --- | --- | --- | --- |
| **Money for this strategy** | Strategy → Manage → Money | Caps how much it can have invested | Price losses on existing holdings |
| **Stop buying for the day after losing** | Strategy → Manage → Money | Blocks more buying once the strategy's **realized** loss for the day reaches the limit | Open losses are not counted, and existing positions stay open |
| **Exit rules** | Strategy overview | Tries to close when a rule triggers | Cannot guarantee a price |
| **Real-money lanes** | Settings → Real money | Allows or blocks new delivery, intraday, futures or options exposure | Existing exit controls stay active |
| **Account loss response** | Settings → Real money | Disabled, alert only, or automatic blocking of new exposure | Does not promise to close positions |

**Example:** a strategy has ₹50,000 allocated and a ₹1,000 daily loss limit. It holds ₹40,000 of shares that open 8% lower. The open loss is about ₹3,200. The strategy's daily limit has not been reached, because nothing has been sold and its realized loss is still zero. Selling the shares realizes the loss and the limit then blocks more buying. It could not prevent the gap.

The account loss response uses a different number: the day's profit or loss reported for the whole Kite account, including open positions.

## Pause, stop, exit and kill switch

These controls solve different problems.

| Action | Future runs | Current code | Open position |
| --- | --- | --- | --- |
| **Pause** | Prevented | Check its status separately | Remains. Exit rules keep running. |
| **Stop a run** | Schedule may still start another | Stops | Remains. Orders already at Kite are not cancelled. |
| **Exit now** | Check the schedule separately | Requests an exit | Tries to close positions held by that strategy |
| **Close account** | Read the review screen | Account-wide action | Reviews eligible positions and orders before confirmation |
| **Kill switch** | New real-money trades are turned off | Stops all strategies | Tries to close eligible Kite and Practice positions |

**Kill switch has a wide effect.** It includes supported positions you opened yourself in Kite. Holdings, commodities and currency remain. It requires a typed confirmation and a reason. Real-money trading then stays off until it is deliberately enabled again. Do not press it to see what happens.

An accepted request means work has started. Follow progress until each position has a confirmed result.

## Read health correctly

| Signal | What it tells you | What it cannot tell you |
| --- | --- | --- |
| API is ready | The API can answer | Quotes are recent |
| Runner is connected | Hosted code can launch | A strategy decision is sensible |
| Alert checker is alive | Rules can be evaluated | A phone message arrived |
| Entry checks passed | The listed gates were open at that moment | A particular order will be accepted or filled |
| Job completed | Python finished | Its position is closed |
| Protection is active | A server process is evaluating exits | The exit will fill at the trigger price |

For alerts, open **Alerts → Delivery and health → Health**. "Unknown" means the checker did not provide enough evidence. Treat it as a problem to investigate.

## Who watches after the code stops?

A strategy process can finish while its position stays open. For options, look for a server protection owner, a recent heartbeat, the active rules and any unresolved exit stage.

Server-managed exits still depend on the application, database, market feed, broker login and network. If the server is down, it cannot evaluate those exits. Keep independent access to Kite and an operator who knows the relevant [runbook](../runbooks/README.md).

## Respond to an uncertain order

Suppose a request timed out. The broker may have received it.

1. **Do not retry immediately.** Pause new work if needed.
2. Check the strategy **Timeline** for the request and any fill.
3. For a live account, compare it with Kite's order and position records.
4. Wait for the app to reconcile, or follow the operator runbook.
5. Act again only after you know the filled and outstanding quantities.

A retry without this check can double a position.

## Useful monitoring questions

Use strategy chat for:

- "Why was there no trade?"
- "Notify me if a run fails"
- "Is anything missing or unusual?"

Use alerts for profit given back, distance to an exit or a price level. Send [strategy failures](delivery.md#control-interruptions) to a tested destination.

## Troubleshooting

| Symptom | First response |
| --- | --- |
| Exit is crossed but the position is open | Treat as urgent. Read the exit stage and compare actual fills. |
| Real-money entries are blocked | Read the exact check in **Safety**. Leave the control in place while investigating. |
| P&L is unavailable | Do not assume zero. Automatic account-loss response can block entries when it cannot read P&L. |
| A strategy is paused but shows live updates | Its position and exit rules can remain active. |
| Several approvals look alike | Match the reference, setup, environment, quantity and expiry. |
| Status cannot be loaded | Avoid repeating a control blindly. Refresh, then verify through another source. |

Kite Algo provides controls and records. The operator remains responsible for the account, configuration, server and every live decision. Review the [qualification criteria](../operations/autonomy-qualification.md) before live use.

Implementation: [Safety page](../../frontend-next/features/platform/components/safety-page.tsx) · [daily loss calculation](../../backend/strategies/daily_loss.py) · [real-money settings](../../frontend-next/components/settings/live-trading-panel.tsx)

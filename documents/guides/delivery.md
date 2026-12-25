# Choose where messages arrive

[Documentation](../README.md) / [User guides](../README.md#user-guides) / Delivery

Alert results always appear in the app. You can also send them to **Telegram** or **ntfy**. A destination only carries messages. It has no control over orders.

## Add a destination

Someone with server access must first store the secret as a server setting.

| Service | Server setting | You enter in the app |
| --- | --- | --- |
| Telegram | Bot token, for example in `TELEGRAM_BOT_TOKEN` | Setting name and chat number |
| ntfy | Topic address, for example in `NTFY_URL` | Setting name |

1. Open **Alerts → Delivery and health → Destinations**.
2. Enter a recognisable name and choose the provider.
3. Enter the **name** of the server setting. Never paste the token or private topic address into this form.
4. For Telegram, enter the chat number. Choose **Save**.
5. Choose **Send test**, then **Confirm send**. This sends one real message to that destination.
6. Open an alert and tick the destination under **Send to**.

Saving a destination does not attach it to existing alerts. You choose it for each one.

Treat an ntfy topic address as private. Depending on the server's access rules, anyone who knows it may be able to read the messages.

## Control interruptions

Choose **When to send** beside a destination.

| Setting | What it does |
| --- | --- |
| **Quiet hours** | Holds normal messages and delivers them together afterwards |
| **One message a day for normal alerts** | Collects normal messages for one chosen time |
| **News about strategies** | None, only failed runs, or every start, stop and failure |
| **Urgent** on an alert or scan | Sends immediately, including in quiet hours |

Times are in India. Messages already waiting keep the time they were given.

**A calm setup:** quiet from 22:00 to 07:00, one normal message at 18:00, and strategy news only when a run fails. Mark an alert urgent only when a late message would be useless.

## Assistant updates and digests

If your server enables assistant delivery, the updates section under **Alerts** can collect workflow and alert changes.

1. Choose **Set up**.
2. Keep **In app only**, or choose an available ntfy destination.
3. Choose digests only, your triggers as they happen, or every new update.
4. Optionally select morning, intraday and evening digests, quiet hours and an end date.
5. Choose **Preview**. Read the schedule and the sample, which has not been sent.
6. Choose **Confirm**.

Assistant updates follow their own confirmed schedule. Both sets of quiet hours apply. A digest during quiet hours stays in the app. Eligible triggers can be grouped once both quiet periods end. Changing strategy news alone preserves the assistant confirmation.

These settings expire on the end date. **Turn off** also deletes the collected updates and digests. Safety and order alerts use separate settings.

## Troubleshoot a missing message

Work through these in order:

1. **Did the rule fire?** Look in **Alerts → Triggered**. If nothing is there, use [alert troubleshooting](alerts.md#what-can-go-wrong).
2. **Was the destination selected?** Read the alert's final sentence. "Shown in the app only" means no phone message was requested.
3. **Is it waiting?** Check quiet hours and the daily message time.
4. **Did delivery fail?** Open the alert, then **Technical details → Deliveries**.
5. **Does the destination work?** Send a test.
6. **Is the checker running?** Look at **Delivery and health → Health**.

| Delivery state | Meaning |
| --- | --- |
| Pending or held | Waiting for its turn, quiet hours or a daily send time |
| Retrying | A temporary or uncertain failure. The worker waits longer between attempts. |
| Delivered | The provider accepted it. Your phone may still suppress the notification. |
| Failed | A permanent error or the retry limit was reached |
| Expired | It was no longer useful by the time it could be sent |

An uncertain network failure can be retried, so a rare duplicate message is possible. Do not count messages to work out what traded.

A phone message is a prompt to look. Phones lose signal, providers fail and servers stop. Exit protection must have its own confirmed owner. See [monitoring and limits](monitoring-and-limits.md).

## Connect outside programs

**Delivery and health** also contains two kinds of key:

- **Access tokens** let a program manage or read alerts within the actions you select.
- **Data sources** let a program send values for its own source. A missing or expired value makes the rule unknown.

Neither can place orders. Each secret is shown once. Store it privately and turn it off if it leaks.

Implementation: [destination controls](../../frontend-next/features/alerts/components/channel-timing.tsx) · [delivery worker](../../backend/notifications/worker.py)

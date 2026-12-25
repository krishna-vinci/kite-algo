# Use the assistant, notes and agents

[Documentation](../README.md) / [User guides](../README.md#user-guides) / Assistant

Open **AI** in the navigation. The assistant can check market data, explain saved strategy records and help you keep research notes. **It cannot place, change or cancel an order.**

It is optional. If you see that it is disabled, the server owner has not enabled it for this account. Charts, alerts, market scans and trading controls continue to work without it.

## Ask a first question

1. Choose **Chat** and start with **New chat**.
2. Ask: *"How many NIFTY 50 stocks gained in the last hour?"*
3. Read the time and source shown with the result.
4. Open **Explore this result** and choose a follow-up. Suggestions fill the box, and nothing is sent until you press **Send**.

Use **+** beside the message box for scope, quick checks, example questions and history.

### Questions that work well

| Goal | Try asking |
| --- | --- |
| Market breadth | "Investigate NIFTY 50 breadth and what drove the last hour" |
| Movement | "NIFTY 50 price velocity over 15 minutes, 1 hour, 2 hours, 5 hours" |
| Technicals | "NIFTY 50 IT stocks EMA 8, 16, 50 and RSI 14" |
| Follow up | "Which of those are still down today?" |
| Calendar | "When is the next NSE session?" |
| News | "Show Zerodha bulletins" |

Name the **universe**, **period** and **measure**. "Is the market good?" leaves all three open. "How many NIFTY 50 stocks rose over the last 30 minutes?" can be checked.

When you change scope, earlier filters are cleared. Choose **Start fresh** when you begin an unrelated question.

## What are the agents?

An agent is a specialist with a fixed set of read-only checks. The answer names the ones that helped.

| Agent | What it checks |
| --- | --- |
| Market | Breadth, recent index movement and events |
| News | Headlines and events |
| Options | An archived NIFTY same-strike straddle |
| Screener | NIFTY 50 movement and daily technicals |
| Research | A company report or the NIFTY close |
| Strategy, Portfolio, Journal | Opens a private panel that reads records on your server |
| Automation | Helps draft a scheduled check for you to review |

Agents have boundaries. For example, chat cannot calculate a full-chain PCR, max pain, IV rank or a strangle from its archived option window. It should say what is missing. If a reply answers a different period or index from the one you asked for, discard it and ask again.

## Decide whether to trust an answer

Check five things:

1. **Time:** Is the data from now, the last close or an earlier session?
2. **Coverage:** Does it cover all 50 stocks, or were some unknown?
3. **Source:** Is there a table, report or trade list you can open?
4. **Calculation or interpretation:** A breadth count is calculated. The reason the market moved is an interpretation.
5. **Sample size:** Three trades describe three outcomes. They do not establish a pattern.

"Local summary" and "Local, no AI" mean the answer was made without a chat model. A model name means that model helped select or explain facts.

## Privacy

The AI model may receive your typed question, scope, recent public conversation and selected public market figures. Leave out account numbers, holdings, credentials and private trade details.

| Place | Where private records go |
| --- | --- |
| **Chat** | Assume your typed text may reach the model |
| **Tools → Ask Journal** | Reads trade records on your server and does not use the chat model |
| **Strategy chat** | Records stay local. The model sees a masked question. |
| **Templates → Suggest format** | Sends only the instruction you typed |

Choose the chat model beside **Send**, or under **Settings → AI models**.

## Ask about your own trades

Open **More → Tools → Ask Journal**.

1. Choose Practice or real money. The two are never mixed.
2. Choose a day, week or range.
3. Ask *"Compare straddle and strangle this month"* or *"How did this setup do in the last 30 days?"*
4. Read **What this rests on** and the trades behind the answer.
5. Use **Compare with previous period** only after checking that both periods have enough settled trades.

**Known as of** limits the evidence to a time you choose. This helps you avoid judging a 10:15 decision with information from 14:00.

For one strategy, open its page and ask:

- "What happened in this run?"
- "Why was there no trade?"
- "Is anything missing or unusual?"

Strategy chat can offer to monitor failed runs, refused or skipped decisions, daily exceptions, and runs that are unusually slow or often refused. It shows a preview and changes nothing until you choose **Confirm**. These notices appear in the app and do not monitor profit, price or fills. Use [alerts](alerts.md#watch-options-and-positions) for those.

## Keep a research notebook

Open **More → Research**.

### Write a note

Choose **New note**, add a title, tags and your reasoning, then save. You can also save a supported chat result as a note, which keeps the answer and its data time together.

A useful note can be short:

> **Observation:** 34 of 50 stocks advanced while IT lagged.
> **Idea:** Breadth may stay broad into the close.
> **Would change my mind:** Fewer than 25 advancing after 14:30.
> **Review:** Compare with the closing report.

For today's note, **Check a NIFTY 50 closing range** records a prediction such as "within 0.75% of the previous close". It must be added before the close and cannot be edited later.

Use **Link outcome** to connect a trade and score a measurable rule. You supply the score. The app does not verify it.

### Create a review

**New review** builds a day, week, month or year review from your notes. If source notes change, use **Update review**. Export a note when you want a separate copy.

### Use a template

**Templates** can collect breadth, leaders, India events and stocks near a 40-session low. Preview the sample, save it as manual, run it once, then add a schedule if useful. Template runs go to the notebook and send no messages.

**Changes only** compares the last two verified closes. Missing data is listed as a gap.

## Save an analysis

When chat returns a movement or technical table, choose **Save to Screeners**. Review the fields and preview, then confirm. You can refresh it, compare two compatible results or save a copy. These analyses cover NIFTY 50. Use [market scans](screeners.md) for other stock lists and custom rules.

## Schedule a report or rule

In **Alerts**, find **Scheduled reports and rules**, then choose **New report or rule**. Examples:

- *NIFTY 50 report every morning*
- *Tell me if NIFTY stays green while fewer than 15 stocks advance for two consecutive five-minute checks.*

**Rankings** live in **Screeners**. Example: *Every Friday after close rank profitable NIFTY bank members with rising EMA20 by distance from 60-session low.*

Choose **Preview** and read the interpretation, sample and next run. Nothing is active until **Confirm and save**. You can run, edit, clone, pause or archive it later. Phone delivery follows your [update settings](delivery.md#assistant-updates-and-digests).

The accepted wording is deliberately limited. If a condition is unsupported, use the alert or scan form.

## Save principles and lessons

If **Memory** is enabled, you can save a principle such as "I review results dates before entering". Suggested lessons wait for approval. You can edit, withdraw or forget them. A saved principle gives context to reviews and has no power to enforce a trading limit.

## What can go wrong?

| Symptom | What to do |
| --- | --- |
| Assistant unavailable | Use the market page, alerts and **Tools**. Ask the server owner to check the assistant configuration. |
| Model unavailable | Choose another configured model or use the quick checks. |
| "Unknown" values | Keep them unknown. Check the data time and coverage. |
| A schedule preview expired | Preview again. Nothing was saved. |
| A note changed elsewhere | Compare the newer version before choosing **Keep my edits** or **Use newer version**. |
| A confident but unsupported claim | Ask which source supports it, then verify outside the chat. |

Implementation: [specialist checks](../../backend/assistant/agents.py) · [scheduled wording](../../backend/assistant/recipes.py) · [chat](../../frontend-next/features/assistant/components/chat.tsx)

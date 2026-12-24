# Why the assistant sounded scripted

24 December 2026 · Opus 5.6 High review, two rounds · Sonnet 5.6 High implementation and local verification

**The app was already using DeepSeek 4.1 Flash through Pi. Most of its work stopped at understanding the question.** For example, the app could retrieve rows for a strategy or count advancing stocks. It had no general way to look back at that answer and decide which facts mattered. “Summarise properly” could get the same refusal as a completely unrelated question.

The review covered selected source and tests. The line numbers in the first table refer to the code before this change. Provider experiments used synthetic data. This report makes no claim about the version currently serving users.

## What was connected

| Path | How the app answered | Evidence in the original checkout |
|---|---|---|
| Market chat | Local parsers handled common checks. DeepSeek translated remaining questions to a limited JSON request. Python computed the numbers and composed the reply. | `backend/assistant/service.py` lines 154–257, `backend/assistant/pi.py` lines 229–253 |
| Conversation history | Python loaded owner and thread history. The bridge sent one message with at most a previous topic and symbol. A Pi session ID alone did not supply previous answers. | `backend/assistant/store.py` lines 17–25, `frontend-next/lib/server/assistant/pi.ts` lines 37–52 |
| Strategy chat | DeepSeek received masked wording, selected up to three topics and could give a short general explanation. The app read private records locally. Its rules answer exposed long lists of redacted conditions. | `backend/assistant/strategy_chat.py` lines 178–258, `backend/assistant/strategy_answers.py` from line 380 |
| News | Jev 1.14 classified public headlines. Source availability, dates and ordering came from the app. | `frontend-next/lib/server/assistant/pi.ts` lines 104–118, `backend/assistant/service.py` lines 38–63 |
| Saved work | Classic account screeners and assistant analyses had separate data models. Scheduled reports and rankings shared workflow storage. Assistant and Alerts both presented management controls. | `alerts-list-page.tsx`, `analysis-library.tsx`, `assistant-watches.tsx`, `assistant-home.tsx`, `workflows.tsx` |

## What changed after challenging the design

The first proposal was to reformat the last answer locally. We rejected that as the only solution because it would give the same emphasis to “What drove that?” and “How broad was it?” We kept local summaries for private strategy records. For public results the model can now choose evidence in response to the question.

1. **Ask once.** A new “What changed in the last hour?” can start a broad NIFTY query after a sector screen. An explicit edit such as “Change that to 30 minutes” keeps the earlier screen. A bare “What changed?” asks for a time period.
2. **Ask about the same result.** “What offset that?” uses the preceding eligible result in the same conversation and scope. A paraphrase can go through the existing DeepSeek interpreter. A request for a new period cannot be satisfied by a model-selected explanation of the old period.
3. **Make the answer checkable.** Python constructs candidate facts from standard public fields on breadth, NIFTY intraday and daily technical cards. Examples include stocks up over the hour but down on the day, stocks above all selected EMAs, RSI ranges and estimated point contributions. Selection sends 3–12 generated facts with IDs and a bounded question. The model chooses a lead and up to two supporting IDs. The app validates them and pairs opposing movers where available. The source card retains its timestamp, coverage and warnings. Movement alone does not establish a cause.
4. **Keep private context local.** “Summarise properly” inside a strategy uses the preceding scoped answer, excludes saved notes and preserves its evidence time. Recognised code checks are restated in plain language. Exact redacted lines can be expanded. Reading a condition does not prove that it fired during a particular run.
5. **Make management predictable.** A chat request to manage a saved item opens the appropriate controls. No model response can pause, delete, approve or trade. Existing preview and confirmation steps still govern saving.

## Where to find things

| Goal | Destination |
|---|---|
| Ask a question or follow up | Assistant → Chat |
| Save a reusable screen or adjust its schedule and history | Screeners → Drafts or My screeners |
| Manage ranked lists | Screeners → Rankings |
| Manage an existing account-specific scan | Screeners → Classic, including when Assistant is off |
| Manage price alerts | Alerts |
| Manage follows, scheduled reports, rules and delivery | Alerts → Updates at `/alerts#updates`, subject to enabled features |
| Explain one run | Strategies → select the setup and mode → Ask about this strategy |

The old `/assistant?tab=workflows` address now links to these destinations. No records moved. An existing scheduled draft can run before promotion. Draft status describes placement in the library.

## Pi SDK diagnosis

The app uses `@earendil-works/pi-ai` 1.10.0 with the OpenCode Go provider and `deepseek-v4.1-flash`. In an isolated SDK test one response spent all 768 output tokens on reasoning and stopped at the length limit with no answer. This reproduces one fallback mechanism. It cannot establish why a particular production turn failed.

With low reasoning and a 1,536-token ceiling, the two synthetic selection questions returned different valid IDs in 3.124 and 9.605 seconds. A breadth intent passed. After adding support for paraphrases the real model classified “Which names were pulling in the other direction in that result?” as an explanation about offsets. These samples establish functionality only. A 10-second selection timeout is still possible. The app keeps the verified local result on invalid, late or absent selection. Results marked stale or stored skip selection. Quick checks skip the additional inference.

The [bridge](../../frontend-next/app/internal/assistant/infer/route.ts) keeps the two-inference limit. A status request no longer competes for those slots. Status indicates configuration, so a provider outage may still produce a fallback. The [SDK adapter](../../frontend-next/lib/server/assistant/pi.ts) uses fresh session IDs and reports the stop reason for incomplete responses. It supplies no trading tools. Normal public interpretation can send the question and topic. The separate [fact selector](../../backend/assistant/explanation.py) sends a fixed question and generated public facts. Saved names, private records, formulas and the full transcript stay out of that selection call.

## Remaining limits

- The app still writes the sentences. DeepSeek chooses emphasis on supported public cards. It cannot freely reason across arbitrary saved screens, private holdings and news.
- Strategy summaries can simplify only recognised conditions and long lists. Complex code may still require opening the lines. General strategy questions can use masked intent selection.
- Management links take you to the correct list. You choose the item and confirm the change there.
- Tests covered synthetic data, a local browser and direct SDK calls. No production deployment, real account validation or provider reliability benchmark was performed.

See the [implementation plan](../plans/2026-12-24-assistant-unification.md) and [user guide](../operations/2026-12-22-ai-workspace.md).

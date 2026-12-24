# One place for each saved analysis · 24 December 2026

**Status.** The five steps below and the subsequent NIFTY investigation and Make note changes are implemented. The 25 December release adds persistent notes, reusable templates, changes between closes, automatic NIFTY closing range checks, reviews and Journal links. See §5.102 for checks and limits. See the [master plan §4.20](2026-12-17-autonomous-master-plan.md#420-assistant-screeners-alerts-and-the-research-notebook--24-december-2026) for the release checklist, multi-note storage, templates, period reviews and Journal links.

## Findings from the Opus 5.6 review

The application already uses Pi AI SDK 1.10 through OpenCode Go. In `frontend-next/lib/server/assistant/pi.ts`, DeepSeek v4.1 Flash interprets market questions and masked strategy questions. Jev classifies headlines. `backend/assistant/service.py` and `strategy_chat.py` usually compose the actual answers locally. A session ID provides routing, while the backend selects the history. The model sees only a small subset of it. The first review identified the missing follow-up for “Summarise properly”, the duplicated workflow lists, two different New screener actions and the classic screeners link failing when Assistant is unavailable.

In a second review we challenged a purely local summary. A useful model should choose which facts explain the user's question. It should never supply a quote, decide which records the owner can see, or mutate an alert. A private strategy question is a different contract from a public market question. Retain the masked-intent contract and keep private evidence local.

## Implementation and acceptance

1. **Market answers.** In the Pi bridge and `backend/assistant`, add a validated evidence selection for public breadth and NIFTY analysis. Validate the returned IDs against the same snapshot. Show evidence time, coverage and limitations regardless of the model selection. Preserve quick checks and offline use. Reject stale, missing and cross-scope evidence. Verify IDs, unavailable model, invalid response and a same-thread follow-up.
2. **Strategy chat.** In `strategy_chat.py`, `strategy_answers.py` and the strategy chat component, explain supported code conditions in plain language with expandable source evidence. Summarise the previous scoped answer locally without repeating an action. Test scope, unavailable evidence and redaction.
3. **Screeners.** Put research, drafts, rankings and classic account-scoped scans in `/alerts/screeners`. Use the existing scope, version, history and edit controls. Keep classic usable if Assistant is off. Test both states and legacy links.
4. **Alerts and Assistant.** Put alerts, follows, delivery and scheduled reports in Alerts. Preserve old Assistant links as shortcuts. Show explicit local management links in chat. All writes stay in the existing authenticated controls. Test flags and ensure following a link changes nothing.
5. **Integration.** Review the isolated Sonnet 5.6 High changes together. Run scoped pytest, Vitest, ESLint, TypeScript and synthetic browser checks. Confirm missing data stays missing and private evidence never reaches Pi. Keep the same market feeds, broker paths, schedules and storage. No production rollout in this task.

## Local result

All five steps implemented. The integration pass added interpretation of unfamiliar follow-up wording, explicit time-window checks, anonymous per-call session IDs and a larger output allowance after reproducing an empty model response. The optional public evidence selector has a ten-second ceiling. A normal status check can run while the inference slots are occupied.

The [review and results](../research/2026-12-24-assistant-integration.md) describe the limits. Focused checks passed with 643 Python tests, 206 frontend tests, lint, type checks and a local Next build. Synthetic Chrome checks covered six destinations at each of two widths. The isolated build omitted downloading the web font. Keep the existing data, permissions and schedules. Release and verification against the running app remain separate.

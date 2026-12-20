# Teach the assistant one recurring job

Krishna’s direction supersedes the chart pattern exercise in master §5.22. Start with factual market breadth, stock-specific news and scheduled events. Users describe a job once, inspect the result, then refine it by talking to the same assistant. The first design below is a proposal.

## GitHub projects worth borrowing from

| Project and evidence inspected | Useful idea | Adaptation for kite-algo |
|---|---|---|
| [LLMQuant Hermes earnings watch](https://github.com/LLMQuant/llmquant-hermes/blob/master/skills/earnings-watch/SKILL.md) and [workspace template](https://github.com/LLMQuant/llmquant-hermes/blob/master/templates/AGENTS.md) | The reusable skill describes the work. The workspace holds the watchlist and delivery preferences. The skill checks more frequently during reporting windows and can stay silent. | Closest example. Keep the user's instructions separate from the shared procedure. Replace US filing assumptions with verified Indian sources. |
| [MarkAnn-Bot poller](https://github.com/vsaravind01/MarkAnn-Bot/blob/master/engine/pollers/corp_ann.py) and [processor](https://github.com/vsaravind01/MarkAnn-Bot/blob/master/engine/processors/corp_ann.py#L121) | Identifies NSE announcements by sequence ID, checks attachments and filters repeat IDs. | Use the concept of a source-specific identity before asking Jev to group coverage across publishers. A correction can have its own ID. Its same-day query alone would miss earlier days after an outage. Source permissions, availability and permissible polling frequency remain unverified. |
| [OpenAlice](https://github.com/TraderAlice/OpenAlice#keep-following-the-ideas-that-matter) | The README describes a recurring research assignment with instructions, a schedule and a result that links to its conversation. | Make the last result, pause, edit and feedback accessible from the same thread. Skip a workspace manager and trading tools. |
| [LaTour thesis evidence monitor](https://github.com/latour-ai/skills/blob/main/thesis-evidence-monitor/SKILL.md) | A skill specifies what the owner cares about, prior reports and how to handle missing inputs. | Compare with the last delivered information. Only follow questions the owner actually set. |
| [Hermes skills](https://github.com/NousResearch/hermes-agent/blob/main/apps/docs/content/en/user-guide/features/skills.md#L614), [skill manager](https://github.com/NousResearch/hermes-agent/blob/main/tools/skill_manager_tool.py#L131) and [scheduler](https://github.com/NousResearch/hermes-agent/blob/main/cron/scheduler.py#L546) | Separate reusable procedure files from memory, stage edits after corrections, allow quiet runs. [Hindsight is also a Hermes provider](https://github.com/NousResearch/hermes-agent/blob/main/plugin-catalog/hindsight.yaml). | Reuse the design with Pi and Hindsight. A narrowly scoped, versioned Markdown skill is enough to begin. The application owns capabilities, timing and delivery. |

These are source and documentation reviews. No third-party agent was installed, executed or given account access.

## One proposed job, from instruction to correction

> Every trading day at 09:30 IST, tell me NIFTY 50 breadth, new announcements about my watchlist and today’s RBI events. During the day interrupt me only if an event time changes or a company publishes results. Ignore commentary.

**Preview before saving.** Show the actual companies included, breadth baseline, sources, timing, notification destination and one example. A missing source appears as unavailable. A user can run it once, correct it, then follow it. No schedule is created from a casual question.

**Illustrative 09:30 delivery**

> - NIFTY 50 vs previous close · 18 up, 30 down, 2 unchanged. All 50 covered.
> - Company A · Board meeting moved from Tuesday to Thursday. Source linked.
> - RBI · One event listed today. Exact time unconfirmed.
> - Newsy Finance · Coverage incomplete.

**Later in the same thread**

- 10:20 — Three articles discuss the meeting. No new notification.
- 11:05 — The issuer publishes results. One notification links to the source. A board meeting notice by itself would not qualify.
- 11:12 — The owner says “Put board meetings in the morning brief only if the date changes.” Preview the changed instruction against an original notice, a reschedule and a results release. Only the affected job changes. Retain the reason and previous version.
- 12:10 — First exact time appears for a previously untimed event. Distinguish newly supplied time from a reschedule. If the job only specifies reschedules, show this in history and offer to include first confirmations. Do not silently broaden the trigger.

## How the job evolves

| Where | Responsibility |
|---|---|
| User-owned job | Exact approved instruction, scope, schedule, timezone, permitted tools and delivery. List the active version, last successful check and any data gap. |
| Skill files | A readable `SKILL.md` describes source checks, comparison steps and message format. Add examples for accepted and rejected cases as corrections arrive. Reuse a shared skill where only the watchlist differs. No arbitrary generated scripts. |
| Hindsight | Retain explicit feedback, recall prior corrections, consolidate observations, use [Reflect](https://hindsight.ai/oss/developer/api/reflect) to investigate mismatches and refresh a [mental model](https://hindsight.ai/oss/developer/api/mental-models) of what belongs in this user's briefing. Keep application memory separate from the engineering bank. |
| Kite-algo | Compute facts, track source IDs and revisions, persist the last delivered state and enforce scheduling, notification and permission rules. An old memory cannot override an edited job. |

**Recommended autonomy.** Apply a direct correction to the current job with a visible change and undo. Automatically improve wording, examples and repeated research steps within its existing scope. Test inferred changes against previous examples. Ask before inferred changes affect who gets notified, what gets suppressed, timing, data sharing or spending. A mute, dismissal or ignored alert alone gives no reliable preference. Never alter protection or order authority.

## What is actually available

- [Market movers](../../backend/market/movers.py#L74) computes advances, declines and unchanged counts using available prices, with fallback values possible. Verify coverage and freshness before a timed briefing. [Workflow breadth](../../backend/workflows/breadth.py#L1) counts distinct instruments that triggered within a window. Those numbers answer different questions.
- [Calendar](../../backend/market/calendar.py#L17) carries event time precision, country and source URL. Confirm RBI coverage and track revisions before promising reschedule alerts. Corporate results coverage needs its own verification.
- [Alert semantics](../../backend/alerts/engine.py#L1) include transitions and cooldowns. Scheduled agent skills and their feedback history remain proposed. The earlier [Newsy check](2026-12-20-ai-decision-support.md) found an empty Finance category, so reliable news coverage remains an open dependency.

**First acceptance exercise.** Repeat the same inputs twice, add reprints, then one correction, then restart. Expect one scheduled brief and one notification per qualifying new development. Repeat with an unavailable source and verify that the affected line shows the gap. With Hindsight or Pi unavailable, keep the approved rules and factual outputs intact. Never infer a clean bill of health from an empty feed.

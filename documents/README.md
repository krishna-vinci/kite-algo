# Kite Algo documentation

[Project home](../README.md) · [First steps](getting-started.md) · [Python SDK](../sdk/python/README.md) · [Contributing](../CONTRIBUTING.md) · [Runbooks](runbooks/README.md)

Kite Algo runs Python trading strategies against simulated or live accounts. Start in **Practice**. For the fastest introduction, [try a decision with three lines of sample data](../sdk/python/README.md#try-a-decision) after generating the ETF example. You can do this on a laptop without a server or broker login.

## User guides

These guides follow the screens in the app. Each one covers what to click, what you can ask, what the result means and what can go wrong.

| Guide | Use it to |
| --- | --- |
| [Market workspace](guides/market-workspace.md) | Read charts, movers, events and your portfolio |
| [Alerts](guides/alerts.md) | Watch prices, indicators, option premiums and positions |
| [Screeners](guides/screeners.md) | Build daily, live and options scans, then test rules on past data |
| [Delivery](guides/delivery.md) | Send messages to Telegram or ntfy, set quiet hours and trace a missing message |
| [Assistant, notes and agents](guides/assistant.md) | Ask checkable questions, keep research notes and schedule reports |
| [Practice and investing](guides/practice-and-investing.md) | Run a portfolio strategy, review requests and read results |
| [Options](guides/options.md) | Read a chain, understand a payoff and practise a spread |
| [Monitoring and limits](guides/monitoring-and-limits.md) | Check health, set limits and know what each stop control does |

**New here?** Read [Market workspace](guides/market-workspace.md), create one in-app [alert](guides/alerts.md#create-your-first-alert), then [run a strategy in Practice](guides/practice-and-investing.md). Optional features appear only when the server enables them.

## Pick your first task

| I want to… | Start here | What I should see |
| --- | --- | --- |
| Understand the app | [Platform overview](platform-overview.md) | How a signal becomes a proposal, a fill and a journal entry |
| Install on my own server | [Getting started](getting-started.md#self-host-the-app) | The sign-in page and healthy API and market services |
| Run my first script | [Price check](code-strategies.md#get-your-first-result) | A price in the log without requesting an order |
| Write a portfolio or options strategy | [Choose a starter](algo-worker-sdk-guide.md#choose-a-starter) | A review file and a plan for testing it in Practice |
| Build a custom dashboard | [Explain a decision](code-strategies.md#explain-a-decision-on-the-overview-tab) | The strategy's reasoning beside the platform's account records |
| Investigate a result | [Practice and investing analytics](operations/2026-12-19-practice-investing-analytics.md) | Decisions, holdings, costs and comparison limits |
| Review the assistant's design and limits | [Assistant pilot](operations/2026-12-22-assistant-pilot.md) | Read-only workflows, evidence and operating limits |
| Make my first contribution | [Local development](development.md) | A focused test that runs without touching a live account |

## Develop and integrate

- **Find code** with the [repository map](codebase-map.md). Trace a request in the [implementation reference](kite-algo-platform-reference.md). For UI changes read the [frontend guide](../frontend-next/README.md).
- **Choose where Python runs** with the [worker guide](algo-worker-sdk-guide.md). Look up [SDK methods](../sdk/python/README.md#quick-reference), [session decisions](../sdk/python/README.md#durable-session-decisions) and [local research](../sdk/python/README.md#optional-daily-research-on-a-separate-machine).
- **Follow a subsystem** through [alerts](alerts-operations.md), [instrument data](instrument-catalog-operations.md), [accounting](live-paper-accounting-and-worker-live-execution.md) or [worker access](operations/autonomy-access.md).
- **Submit changes** with the [contributor checklist](../CONTRIBUTING.md). Use the [security policy](../SECURITY.md) for sensitive reports.

## Operate and verify

| Question | Reference |
| --- | --- |
| How do I prepare for an upgrade or restore? | [Backup and restore](runbooks/backup-restore.md) |
| What do I check for this type of position? | [Operator runbooks by product](runbooks/README.md) |
| What evidence is required before live use? | [Autonomy qualification](operations/autonomy-qualification.md) |
| What has actually been verified? | [Release checks](operations/2026-12-22-release-checks.md) · [Follow-up checks](operations/2026-12-22-qualification-followup.md) |
| How does this compare with OpenAlgo? | [Source comparison and priorities](research/2026-12-22-openalgo-parity.md) |

## Plans and history

The [autonomous master plan](plans/2026-12-17-autonomous-master-plan.md) records agreed scope, rollout conditions and dated progress. The [historical index](archive/README.md) groups earlier design and delivery records by subject. They preserve the rationale for past decisions. For a current procedure, use the guides and runbooks above.

When adding documentation, update the guide for the affected reader and link to implementation details once. Put time-specific evidence under `operations/`, comparisons under `research/` and proposals under `plans/`. Keep private account details, credentials and raw broker responses out of public docs.

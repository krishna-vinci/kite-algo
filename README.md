# Kite Algo

**A self-hosted workspace for watching Indian markets, practising strategies and reviewing every decision, built around Zerodha Kite.**

[Get started](documents/getting-started.md) · [User guides](documents/README.md#user-guides) · [Write a strategy](documents/code-strategies.md) · [Python SDK](sdk/python/README.md) · [Contribute](CONTRIBUTING.md)

Zerodha is a stockbroker in India. Kite is its trading platform. Kite Algo runs on a server you control and connects market data, alerts, scans, Python strategies, simulated trading and a journal.

You can try the Python workflow on a laptop with no broker account.

## See how it fits together

Suppose you want to follow stocks breaking out on strong volume.

1. **Find them.** Open **Screeners → New scan** and choose *20-day breakout with volume*. **See today's matches** saves and sends nothing.
2. **Question the idea.** Use **Test on the past**, then read the [limits of that test](documents/guides/screeners.md#test-on-the-past).
3. **Watch one.** Create an [alert](documents/guides/alerts.md) at a price you care about. Alerts never place orders.
4. **Practise a rule.** Write a small Python strategy, give it simulated money and approve its requests yourself.
5. **Review what happened.** Compare the target, request, fills and result after charges in the journal.

Each step works by itself. Many people will only need the first three.

## What you can do

| Goal | Start here |
| --- | --- |
| Read the market and your portfolio | [Market workspace](documents/guides/market-workspace.md) |
| Get told when something happens | [Alerts](documents/guides/alerts.md) and [Telegram or ntfy delivery](documents/guides/delivery.md) |
| Find stocks or option contracts | [Daily, live and options scans](documents/guides/screeners.md) |
| Ask questions and keep research notes | [Assistant, notes and agents](documents/guides/assistant.md) |
| Practise a portfolio strategy | [Practice and investing](documents/guides/practice-and-investing.md) |
| Learn an options payoff | [Options walkthrough](documents/guides/options.md) |
| Understand exits, limits and stop controls | [Monitoring and limits](documents/guides/monitoring-and-limits.md) |

Some features need a broker session, a strategy runner or an optional assistant configuration.

## Quick start

### Try a strategy on your laptop

You need Python 3.9 or newer. On macOS or Linux, start in a fresh directory.

```sh
mkdir my-first-strategy
cd my-first-strategy
python3 -m venv .venv
. .venv/bin/activate
python -m pip install kite-algo-worker==0.15.1
kite-algo init etf --skills
kite-algo validate strategy.py --target hosted
kite-algo upload strategy.py --schema schema.json --trade
```

Look for **Static checks passed** and **Draft written: strategy.kite.json**. The ETF starter needs market data, permission to propose trades and a session clock. The validator explains these requirements. It grants no permissions.

**`upload` writes a local review file.** Open it, inspect the source and permissions, then import it manually through **Strategies → New strategy → Import from your computer**. Importing leaves the Practice version idle. [Choose the correct schedule and inputs](documents/getting-started.md#try-the-etf-starter).

### Run the full app

Follow [self-hosting and health checks](documents/getting-started.md#self-host-the-app). You need Docker Compose, access to the server and a Kite Connect application. Use a private host and restrict access before starting.

Already have the app? [Run a read-only price check in Practice](documents/code-strategies.md#get-your-first-result).

## Architecture at a glance

```mermaid
flowchart LR
    K[Zerodha Kite] -->|Prices| M[Go market runtime]
    M -->|Live prices| UI[Next.js app]
    M -->|Ticks via Redis| API[FastAPI]
    UI <--> API
    API --> W[Alerts and scans]
    W -->|Messages| N[App, Telegram, ntfy]
    S[Python strategy] -->|Proposes a target| API
    API -->|Checks and authorization| P{Execution mode}
    P -->|Practice| SIM[Simulator]
    P -->|Live| K
    SIM -->|Fills| J[Positions and journal]
    K -->|Order updates| J
    J --> DB[(PostgreSQL)]
```

| Part | Job | Code |
| --- | --- | --- |
| Web app | Shows state and collects explicit actions | [`frontend-next/`](frontend-next/) |
| API | Owns identity, permissions, checks and order state | [`backend/`](backend/) |
| Market runtime | Maintains live price subscriptions | [`market-runtime/`](market-runtime/) |
| Python SDK | Helps you write, validate and test strategies | [`sdk/python/`](sdk/python/) |

A **target** describes what a strategy wants to hold. If it owns three shares and asks for a total of five, the difference is two shares. The backend checks ownership, risk and authorization before sending anything. A **fill** records the quantity that actually traded. [Follow a complete example](documents/platform-overview.md#follow-one-decision).

## Practice and live

Practice uses simulated orders. It can still depend on current market data and a valid broker session. Live execution can move real money. A working server, a passing test or a profitable simulation does not establish live readiness. Review the [qualification criteria](documents/operations/autonomy-qualification.md) before enabling any live workflow.

This project provides software and documentation. It does not provide investment advice.

## Documentation

- **Use the app:** [User guides](documents/README.md#user-guides)
- **Build:** [Code strategies](documents/code-strategies.md) · [SDK on PyPI](https://pypi.org/project/kite-algo-worker/) · [Hosted and external workers](documents/algo-worker-sdk-guide.md)
- **Operate:** [Getting started](documents/getting-started.md) · [Runbooks](documents/runbooks/README.md)
- **Understand:** [Platform overview](documents/platform-overview.md) · [All documentation](documents/README.md)

Licensed under [Apache 2.0](LICENSE).

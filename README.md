# Kite Algo

**A self-hosted platform for real-time algorithmic trading and investing on Zerodha Kite.**

Run Python strategies on incoming ticks or rebalance a portfolio monthly. Ask AI what moved the NIFTY 50, turn a finding into a recurring watch, and manage multi-leg options with server-side exits.

[Quick start](#quick-start) · [Self-host](documents/getting-started.md#self-host-the-app) · [User guides](documents/README.md#user-guides) · [Python SDK](sdk/python/README.md) · [Architecture](#architecture-at-a-glance) · [Contribute](CONTRIBUTING.md)

![Illustrative session showing 34 NIFTY 50 advances over one hour and an INFY price alert crossing ₹1,600](documents/assets/kite-algo.png)

## Trading and investing

| What you want to do | How Kite Algo handles it |
| --- | --- |
| [Run a Python strategy](documents/code-strategies.md) | React to ticks and events or run on a schedule from seconds to months. Approve requests individually or authorize a specific version to trade autonomously within your limits. |
| [Build multi-leg trades](documents/guides/options.md) | Explore option chains, Greeks, open interest and implied volatility. Model a spread or iron condor, inspect the payoff and estimate margin before entry. |
| [Invest by rule](documents/guides/practice-and-investing.md) | Try a NIFTYBEES trend filter or a [NIFTY 500 portfolio](examples/hosted_platform/nifty500_dual_engine.py) that combines monthly momentum with daily pullbacks. Track what each strategy owns. |
| [See what moved the index](documents/guides/market-workspace.md) | Compare NIFTY 50 and BANK NIFTY, rank stocks by estimated index points and see how much of the move came from the top three contributors. |
| [Review a decision](documents/guides/assistant.md#ask-about-your-own-trades) | Compare setups in the journal. Set **Known as of** to 10:15 to review a morning decision without using evidence that arrived at 14:00. Keep Practice and real-money results separate. |

## AI research you can repeat

> How many NIFTY 50 stocks gained in the last hour? Which of those are still down today?

In the sample session above, **34 of 50** advanced between 14:30 and 15:30 IST. The [AI assistant](documents/guides/assistant.md) can check the requested window, carry the stock list into a follow-up and look up related news.

- **Compare 50 charts in one table.** Ask for NIFTY 50 stocks with their 8, 16 and 50-day EMAs, RSI 14 and 30-session returns. Choose **Save to Screeners** to refresh the analysis or compare two runs.
- **Keep watch.** Preview and confirm a recurring check such as *“Tell me if NIFTY stays green while fewer than 15 stocks advance for two consecutive five-minute checks.”*
- **Review your own reasoning.** Save a thesis, the evidence and what would change your mind in the research notebook. Build daily, weekly, monthly and yearly reviews. On a strategy page, ask *“Why was there no trade?”*

The optional assistant uses [specialist tools](backend/assistant/agents.py) for market data, news, options and research. Private strategy, portfolio and journal records stay on your server. **AI cannot submit, modify or cancel orders.** Strategies, alerts and market scans run independently of the model.

## Screeners and real-time alerts

1. **Find candidates.** Run [20-day breakout with volume](documents/guides/screeners.md) across the NIFTY 500. Rank matches, inspect each rule and see which stocks entered or dropped out. Check past outcomes after 1, 5 and 20 sessions against NIFTY. Historical comparisons use today's stock list.
2. **Choose what matters.** [Watch](documents/guides/alerts.md) a price crossing, a completed candle, a moving-average crossover, a straddle's combined premium or a position giving back ₹1,000 of profit. Live price alerts use ticks. NIFTY option IV and open-interest alerts use five-minute samples.
3. **See why it fired.** Open **Triggered** for the values on both sides of a crossing. Choose [in-app, Telegram or ntfy delivery](documents/guides/delivery.md), set quiet hours or snooze a rule.

An alert sends a message. A strategy's exit rule can close a position. Configure them separately.

## Architecture at a glance

![Architecture showing market data, research, strategy authorization, execution, server protection and the journal](documents/assets/architecture.png)

**One market feed.** The [Go runtime](market-runtime/) shares Kite subscriptions across the [Next.js workspace](frontend-next/) and backend consumers. Charts receive WebSocket prices. Redis distributes ticks to the server. [Requested scans](backend/screeners/scan_lane.py) have their own queue so a long scan does not occupy the order worker.

**One path for strategy orders.** A strategy holding three shares can request a target of five. The server calculates the difference of two. [FastAPI](backend/) checks ownership, outstanding work, margin and authorization before dispatching to the simulator or Kite. Fills update the strategy's book. [Follow one decision through the system](documents/platform-overview.md#follow-one-decision).

**Exits outlive the Python process.** The [protection scheduler](backend/api/services/protection_scheduler.py) reacts to ticks and order updates, with a periodic watchdog. For supported hedged options, the server waits for hedge fills before opening shorts. On exit, it confirms the shorts are closed before selling the hedges. Protection depends on a running server, fresh data and a valid broker session.

## Quick start

### Try a strategy on your laptop

You need Python 3.9 or newer. The ETF starter runs locally without a broker account. On macOS or Linux, start in a fresh directory.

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

Look for **Static checks passed** and **Draft written: strategy.kite.json**. The `upload` command writes a local review file and sends nothing. Import it through **Strategies → New strategy → Import from your computer**. It stays idle until you [choose its inputs and schedule](documents/getting-started.md#try-the-etf-starter).

The starter compares NIFTYBEES with its 50-session average. [Try the decision on sample prices](sdk/python/README.md#try-a-decision) or [backtest daily strategies on your own data](sdk/python/README.md#optional-daily-research-on-a-separate-machine) with the optional research package.

### Run the full app

Follow the [self-hosting guide](documents/getting-started.md#self-host-the-app). You need Docker Compose, a private host and a Kite Connect application.

## Before using real money

Start in **Practice** with simulated orders. Live access varies by instrument, strategy and deployment. The live options builder currently accepts one-lot iron condors, bull call spreads and bear put spreads for approval. Read the [qualification criteria](documents/operations/autonomy-qualification.md), [limits](documents/guides/monitoring-and-limits.md) and [runbooks](documents/runbooks/README.md) first. You are responsible for every live decision. This project does not provide investment advice.

Explore [all documentation](documents/README.md). Licensed under [Apache 2.0](LICENSE).

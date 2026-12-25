# Run a strategy in Practice

[Documentation](../README.md) / [User guides](../README.md#user-guides) / Practice and investing

Practice runs a strategy with simulated orders and money. It can use real market data. This guide takes a portfolio strategy from saved code to a reviewed Practice result, then explains what differs for a live account.

## Know the words

| Word | Meaning |
| --- | --- |
| **Strategy or setup** | Your saved code, inputs, money, schedule and permissions |
| **Target** | What the strategy wants to hold in total |
| **Request** | The proposed change needed to reach the target |
| **Fill** | Quantity that actually traded, simulated or real |
| **Job** | One launch of the code |
| **Holding** | What remains after fills. It can outlive the job. |

**Example:** you hold 3 ETF units and the target is 5. The request is to buy 2. If 1 fills, you hold 4 and 1 is outstanding. Running the code again before checking the outstanding unit can create confusion.

## Start with no trading permission

1. Open **Strategies** and choose **New strategy**.
2. Name it `Nifty price check` and choose **Insert starter**.
3. Wait for the code check. It inspects the file without running it.
4. Under **Money**, keep **Trades with** on Practice.
5. Choose **Save without running**.
6. Open the setup and choose **Run now** in Practice.
7. Look for the last price in the run log.

This starter reads one price with trading turned off. A successful run proves that the runner and price path worked.

## Move to a portfolio example

Use the [ETF starter](../getting-started.md#try-the-etf-starter) or the [monthly ETF example](../../examples/hosted_platform/autonomy/monthly_etf.py). Before saving, answer these questions.

### How much can it use?

**Money for this strategy** is the most it can have invested at once. **Stop buying for the day after losing** is optional and counts losses from trades closed that day. These limits stop new buying. They do not cap the loss on something already held.

Example: with ₹50,000 allocated and ₹45,000 invested, a ₹10,000 buy exceeds the remaining allocation.

### When does it run?

| Choice | Meaning |
| --- | --- |
| **Run now** | One launch when you press Start |
| **On a schedule** | Daily, weekly, monthly, chosen dates or every few minutes |
| **All day** | From the market open until shortly before the close |

Check the timezone and next run. A schedule remains active for later sessions until you pause it. A monthly schedule still depends on the market calendar and the strategy's own rules.

### Who approves trades?

- **Ask me each time:** every request waits in **Approvals**.
- **Allow it to trade by itself:** it can act within the money you set. Changing the code or money requires permission again.

Begin Practice with approval for each request so you can inspect the first few decisions.

## Review a Practice request

Open **Strategies → Approvals**. Before choosing **Approve practice**, check:

1. The badge says Practice.
2. The instrument, side and quantity match the target.
3. The request time is recent and it has not expired.
4. The setup has no earlier work still outstanding.
5. The remaining allocation is enough.

Reject it if you cannot explain it. Then open the strategy page:

| Tab | Question it answers |
| --- | --- |
| **Overview** | What does it hold and why? |
| **Timeline** | What was decided, requested, filled or refused? |
| **Performance** | What were the closed results? |
| **Manage** | Which schedule, money, permissions and code are active? |

"No trade" can be correct. The target may already be met, the rule may say hold, or the server may have refused old data.

## Review the result

Open **Journal** and select Practice. Read results in this order:

1. **Open or closed?** An open trade has no final result. Closing charges are still unknown.
2. **Before or after charges?** If charges are incomplete, the net result is unknown.
3. **How many trades?** A high win rate over four trades says little.
4. **Average win and average loss?** Winning often can still lose money.
5. **Biggest fall?** Decide whether you could tolerate that decline.
6. **Slippage against plan?** Look for a gap between the intended and simulated price.

**Example:** nine wins of ₹100 and one loss of ₹1,200 give a 90% win rate and a ₹300 loss before charges.

Use [Ask Journal](assistant.md#ask-about-your-own-trades) for a bounded question across these records.

## What Practice cannot prove

| Real-world effect | Practice limitation |
| --- | --- |
| Queue position and thin markets | A simulated fill may be easier than a real one. By default, a simulated fill completes the whole quantity at once. |
| Broker rules | A real broker can reject for margin, product, price or account reasons. |
| Partial fills and gaps | Real prices can jump while part of an order remains. |
| Taxes and charges | Recorded charges can be estimates or incomplete. |
| Behaviour | Losing simulated money feels different. |

A profitable Practice period does not establish live readiness or future returns.

## Investing with a live account

**Portfolio** shows real holdings, funds, positions and orders reported by Kite. It also separates units owned by strategies from units marked **Yours**.

Live strategy execution is controlled separately from Practice. The server must allow it, the relevant lane must be enabled, and the setup needs an approval for each request or standing permission. Delivery, intraday, futures and options are separate lanes in **Settings → Real money**.

This guide does not walk through enabling live orders. Before considering it, complete the [qualification criteria](../operations/autonomy-qualification.md) and relevant [operator runbook](../runbooks/README.md) for your exact version and product. You should be able to answer:

- Which component owns the exit if the strategy process stops?
- What happens after a partial fill?
- How will you reconcile the app with Kite after an uncertain response?
- Who will notice an expired broker login?
- What is the largest loss, including gaps and charges?

If any answer is unknown, remain in Practice.

## What can go wrong?

| Symptom | Check before retrying |
| --- | --- |
| Queued for a long time | The strategy runner may be absent. Avoid launching a duplicate. |
| Refused | Read the reason in **Timeline**. The usual causes are limits, stale data, changed holdings or an expired request. |
| Partly filled | Compare filled and outstanding quantities. Wait for reconciliation. |
| Paused, but still holding | Pausing prevents later runs. It does not sell. |
| Stopped, but orders remain | Stopping code does not cancel orders already at Kite. |
| Changed code asks for permission again | This is expected. Review the new version from the beginning. |

**Next:** [Practice an options trade](options.md) · [Understand limits and exits](monitoring-and-limits.md) · [Write your own strategy](../code-strategies.md)

Implementation: [strategy composer](../../frontend-next/features/strategies/components/hosted-strategy-composer.tsx) · [simulator](../../backend/paper_runtime/service.py)

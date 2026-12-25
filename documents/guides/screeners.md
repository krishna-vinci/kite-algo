# Scan stocks and options

[Documentation](../README.md) / [User guides](../README.md#user-guides) / Screeners

A scan checks a list against your rules and ranks what matches. An alert answers "tell me when this happens". A scan answers "which of these qualify?". Scans never place orders.

Open **Screeners**. If the page has several tabs, choose **Market scans**. Then choose **New scan**.

## Run your first scan

1. Under **Stocks to check**, keep the suggested NIFTY 500 list or pick a smaller one.
2. Under **Rules**, choose the ready-made scan **20-day breakout with volume**.
3. Read each rule. Volume must be at least twice its average, and the close must cross above the highest price of the earlier 20 days.
4. Under **Order**, choose what to rank by and how many results to keep.
5. Choose **See today's matches**. Nothing is saved or sent.
6. Read the number checked and the number **not checked** before you read the matches.
7. Name it and set **Run it** to **only when I ask**. Choose **Save and run**.

Zero matches is a valid result. "Nothing could be checked" is a data problem.

## Which prices does it use?

| Scan type | Data | Choose it when | Keep in mind |
| --- | --- | --- | --- |
| **Daily** | Completed daily candles | You review after the close | Results change once a day |
| **Live** | Daily candles plus today's price so far | You want to see what is moving now | Volume is partial, and a match can disappear before the close |
| **Within the day** | Finished 5, 15 or 60-minute candles, after the daily rules | You want an opening-range or VWAP check | Checks up to 60 top-ranked daily matches with a 90-second time budget |
| **Options** | NIFTY option samples recorded every five minutes | You want changes in premium, OI or IV | Uses the nearest expiry and strikes near the money |

For a live scan, tick **Use today's price so far**. If you repeat a scan during market hours without this setting or a rule within the day, it rereads the same completed candles.

## Build a rule

A rule has a value, a comparison and a time. Read it as a sentence:

> **RSI 14** *is above* **60** *on every one of the last* **3 days**.

| Group | Examples |
| --- | --- |
| Price and breakout | Gap, period return, distance from the 52-week high, earlier-day high |
| Trend and momentum | SMA, EMA, ADX, MACD, Supertrend, RSI, stochastic |
| Volatility and candles | ATR, Bollinger bands, squeeze, NR7, inside bar, engulfing |
| Volume and strength | Volume against average, VWAP, delivery, strength against NIFTY or sector |
| Company results | Sales and profit growth, ROCE, ROE, PE, debt, shareholding |
| Company dates | Results, dividend, split or bonus coming up |

The server offers only the values it can calculate, so your list can differ.

Combine rules in three ways:

- **All of these must be true** for required rules.
- **Score by several rules** for "at least 4 of these 6".
- **Rule stocks out** for conditions that disqualify a stock.

### Example: a trend shortlist

| Part | Setting |
| --- | --- |
| Must be true | Price above its 200-day average |
| Must be true | Average money traded is at least ₹10 crore |
| Rule out | Results due within 5 days |
| Rank by | Strength against NIFTY, highest first |
| Keep | 20 stocks |

This produces names to research. It does not decide size, timing or suitability.

## Scan options

Choose the ready list **NIFTY options near the money**. Stock rules are replaced by contract and whole-chain values.

Ready-made examples include **Fresh option selling**, **Fresh option buying** and **Sellers closing**. These names describe a common interpretation of premium and open-interest changes. Open interest cannot prove who started a trade.

Use a scan of its own for options. Stock rules and option rules cannot be mixed.

## Test on the past

Choose **Test on the past** and a period of 3 months, 6 months or 1 year. The table shows what followed after a stock joined the list and compares it with NIFTY 50.

Suppose it reports 40 matches, an average of +1.2% after 5 days, NIFTY at +0.9% and a middle result of +0.1%. A few large winners lifted the average. The typical match barely moved.

Remember these limits:

- Results use close-to-close moves **before costs**.
- Today's stock list is used for past dates. Companies that left the list are missing, which can make history look better.
- A stock counts when it joins, so this is no portfolio simulation.
- Trying many rules on the same period will find something that worked by chance.
- Option scans, rules within the day, company results and company dates cannot be tested this way because the required history is unavailable.

For a strategy with sizing, costs and dated decisions, use the [research tools in the Python SDK](../../sdk/python/README.md#optional-daily-research-on-a-separate-machine).

## Schedule it and keep history

**Run it** offers a manual run, every trading day after the close, or every 5 minutes, 15 minutes or hour during market hours.

You can request a message when a stock **joins** or **leaves**. The first full run sends nothing. It records what already matches so later runs have something to compare. Changing the rules starts a new comparison.

Open a saved scan to see its latest matches, names that left and earlier runs. Check the banner before acting on a list. It warns you when you are viewing an earlier run.

Manage reusable lists under **Stock lists**. You can combine lists and exclude others.

## Questions to ask

- Which holdings are below their 50-day average or behind NIFTY?
- Which liquid stocks broke a 20-day high on twice their usual volume?
- Which names meet at least four trend checks?
- Which holdings have results or a dividend date within five days?
- Which NIFTY contracts gained open interest while premium fell?

The assistant also has a separate [NIFTY 50 screener library](assistant.md#save-an-analysis) for movement and technical tables.

## What can go wrong?

| Symptom | Check |
| --- | --- |
| Many stocks were not checked | Read the reason. Missing candles, a recent listing or unavailable company data are common causes. |
| A live match vanished | The price or rule changed before the close. Use completed candles if you need a settled result. |
| Today's result differs from yesterday's test | Membership, corporate actions or stored candles may have changed. Compare the dates. |
| The page is slow or busy | Reduce the list or add a selective daily rule before rules within the day. |
| No joining message arrived | Was this the first full run? Did coverage fail? Then check [delivery](delivery.md#troubleshoot-a-missing-message). |
| **The scan has changed since this result** | Try it again. The result on screen belongs to the earlier rules. |

Implementation: [scan form](../../frontend-next/features/alerts/components/scan-form.tsx) · [rule vocabulary](../../frontend-next/features/alerts/lib/scan.ts) · [scan runner](../../backend/screeners/runner.py)

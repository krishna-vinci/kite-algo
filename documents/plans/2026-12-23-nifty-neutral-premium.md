# NIFTY neutral premium · paper research plan

23 December 2026 · Proposed experiment only. No strategy, recording job, schedule, alert, grant or live amount has been configured. The [master plan](2026-12-17-autonomous-master-plan.md) governs protection and qualification. The first supervised execution proof remains the simpler H1 spread.

## One question at 10:20 IST

**Is NIFTY genuinely quiet, or did a lot of movement cancel out?** A flat index can hide a sharp round trip or a few heavy stocks offsetting the rest. Test whether identifying those days improves outcomes after costs. The default result is **Skip**.

Show one card with the decision, time, coverage and strongest reason. Example with invented values:

> **Skip · 10:20 IST · 50/50 stocks**
>
> NIFTY finished 3 points higher after travelling 124 points in an hour. The last 15 minutes were unusually fast.
>
> **Inspect** → contributors, path, event window, both quotes, exit rules and stress.

Allow expanding the evidence and asking why yesterday differed. Keep the answer reproducible from a saved snapshot. AI explains the numbers and missing data. Strategy code alone applies frozen rules. No autonomous changes based on a chat, news summary or memory.

## Compare two protected structures

| Proposal | Short legs | Protective long legs |
| --- | --- | --- |
| [Iron fly](https://www.optionseducation.org/strategies/all-strategies/short-iron-butterfly) · hedged straddle | ATM put and call at one strike | Lower put and higher call |
| [Iron condor](https://www.optionseducation.org/strategies/all-strategies/short-condor) · hedged strangle | OTM put and call nearest absolute delta 0.20 on each side | Put below and call above their respective shorts |

Use one simultaneous, immutable chain snapshot and independent **shadow** books. Never submit both as competing setups. Use one simulated lot, NRML, the same nearest eligible listed expiry, symmetric wings initially six listed intervals away, and identical actual point widths across both arms. Verify the exchange lot, expiry and strike grid from current instruments against [NSE specifications](https://www.nseindia.com/static/products-services/equity-derivatives-contract-specifications). Freeze the parameter set before sampling. Skip both if the comparison would require moving a missing wing, crossing a short, using an expiry-wide IV fallback, or changing expiry. Record days to expiry separately. No expiry day, shortened session, overnight holding or re-entry in the first study.

1. **Validate the snapshot.** Use completed minutes and point-in-time NIFTY membership, prior-close weights, spot, forward, leg-specific IV, Greeks, executable bid/ask depth and calendar. Skip stale, future, crossed, missing or mismatched quotes and unresolved ownership. Check the event calendar explicitly. Skip major scheduled events during the holding window and unknown calendar coverage.
2. **Price both ways.** Sell at bid and buy at ask. Mark exits using the opposite sides. Include applicable charges, taxes and additional slippage for every fill. Skip when the opening credit cannot cover estimated costs, exceeds or equals wing width in points, or either arm lacks depth for the lot. Freeze spread and slippage assumptions on a separate calibration sample. Report uncertain costs as estimates.
3. **Compare risk.** For intact equal-width positions, gross expiry loss in rupees is (width in points − credit in points) × filled units. Check against the builder using its price basis and show the executable estimate separately. Reject unexplained discrepancies. Show net rupees and net return per rupee of initial risk. Expiry payoff excludes fees, slippage and partial-leg risk. It cannot guarantee the realised exit price. See the payoff references above.

## Test signal value separately from structure

- **First collect the control.** Simulate both arms on every valid sample, including days the proposed filter would skip. Preserve the reason whenever no valid comparison exists. Do not substitute daily changes for a missing hour.
- **Measure motion.** For 15 and 60 completed minutes, calculate signed endpoint change, sum of absolute one-minute moves, high–low range and realised volatility from minute returns. Divide absolute net change by travel to distinguish persistent movement from churn. Handle zero travel explicitly. Compare the latest 15 minutes with the preceding 15 and the same clock window on prior sessions.
- **Look underneath.** For each stock estimate index points as starting index × starting weight fraction × same-window return. If only prior-close weights exist, label that approximation. Show weighted and unweighted advancing breadth, top three absolute contributors, sector offsets and the unexplained difference from the index. Require full coverage for the comparison. An unconfirmed rebalance makes the attribution unavailable.
- **Freeze a first filter.** Use at least 20 earlier complete sessions for same-time reference values. Skip if 15-minute travel, 60-minute absolute displacement or 15-minute realised volatility is above its historical 75th percentile. Track whether breadth and concentration improve this simple rule on unseen days before using them as gates. Compare the ATM implied move for the holding horizon with historical remaining-session movement using matched units and time conventions. Treat that difference as a hypothesis. Positive daily theta alone cannot establish a profit.
- **Stress the book.** Show position delta, gamma, theta and vega. Test moves in either direction through each short and wing, an IV jump, wider spreads, a round trip and delayed fills. Use full repricing for large moves. The SDK sensitivity estimate omits time decay and trading costs. No model output can lift a failed safety check.

## A decision rule to try after the paired study

These are preregistered hypotheses for a later **simulation**, with no claim that the cutoffs work. Leave the first study unchanged so it can measure how each structure behaves on the same days. Use a fresh holdout if the thresholds change.

1. At 10:20, apply the coverage, cost, event and motion checks above. If a full hour of common minute data is unavailable, skip the day. Never chase an entry later.
2. Define the expected range boundary B as the 75th percentile absolute excursion described below. Estimate each arm’s breakeven cushion from executable credit less estimated round-trip costs per unit. For the fly, subtract and add this credit at the body strike. For the condor, subtract at the short put and add at the short call. Compare the nearer boundary with spot. These are expiry boundaries. For the actual 15:10 horizon separately reprice the remaining life and stress IV. Reject an arm whose cushion is below B or whose cost-adjusted simulated results fail the holdout checks.
3. If all three motion measures are at or below their same-time medians, test the fly. Otherwise test the condor only when every measure is below its rejection threshold. Skip if the chosen structure fails. Evaluate against simply using one structure every eligible day. Drop the selector if that simpler control performs as well after costs.
4. Compute the decision from information available at 10:20 only. Fill at the next executable snapshot and reject if the quote checks or risk limit fail. Preserve reasons for both skips and failed entries. Never count missed fills as profitable trades.

## Make exits comparable

Preview twice. The [builder](../../backend/options/strategy/ready_made.py) supplies family defaults tied to the short strikes. Those put the two structures on different exit distances. Read the first positive top-level `max_loss_inr` as a payoff estimate. Supply the following **experimental paper rules** on the second preview and inspect the compiled rules and protection payload.

| Setting | First trial |
| --- | --- |
| `exits.max_loss_inr` | Rupee MTM trigger at 40% of that arm’s previewed maximum loss. This is a per-position research variable. |
| `index_lower`, `index_upper` | Identical entry spot ± the prior sample’s 75th percentile of maximum absolute index excursion from 10:20 to 15:10, scaled from fractions to current points. Freeze at entry. |
| `time_exit` | 15:10 IST, no entry if the full session is unavailable |
| `premium_stop_pct`, `premium_target_pct`, `trailing_pct` | Explicit null for all three. Verify no other stop, target or trailing default survives. |

Reject if contracts, quantities, credit, expiry or policy changed between previews. Require exactly the MTM rule, two index barriers and time rule. Whichever triggers first claims one whole-structure exit. Log actual trigger, claim, fills, delays and residuals. A stop is a request to exit, with no guarantee of execution at its threshold.

For a later single Practice setup, require both hedges filled before corresponding shorts, then close shorts and prove fills before releasing wings. [Zerodha explains the exit sequence](https://support.zerodha.com/category/trading-and-markets/margins/margin-leverage-and-product-and-order-types/articles/margin-benefit-not-received-for-a-hedged-trade). Enforce ownership and outstanding-order checks at send. On uncertain acknowledgement, reconcile before any further send. On a manual mismatch, alert immediately, freeze additions and follow §0’s reconciliation and residual-exit policy. Preserve protection on verified residuals. Never infer ownership from account net. Neutral exits are server-only under §0. No ATO or GTT. A server outage can prevent timely exits.

## One adjustment experiment, only after the no-adjustment control

The first study holds or exits. There is no rolling the losing leg or adding lots. Later, compare one **early close** with one **recenter** on the same paths.

- Let B be the frozen distance to either index barrier. Two consecutive completed five-minute closes at least 60% of B from entry on the same side create a warning. Hard exit rules stay live continuously, including between samples. They always take priority.
- Recheck travel, directional movement, weighted breadth, concentration, IV and executable exit cost. If the move is accelerating, a common input is missing or an event is imminent, the defensive variant closes the whole structure. On a data outage, reconcile and escalate immediately. Never submit blind replacement orders.
- In the recenter variant only, consider a replacement before 13:00 if the movement has stabilised for two completed five-minute bars and the original entry filter passes again using **time-matched** reference windows. Fully close and reconcile first. Require a new snapshot, fresh generation, same expiry and size, and intact hedge checks. Keep the original index boundaries, deadline and loss budget. Never widen limits to make room for the replacement.
- Deduct realised losses and charges from the original stop budget, with no increase for gains. A replacement must fit its worst-case loss and additional costs within the remainder. If impractical, stay flat. No replacement after a hard exit, uncertain fill, ownership conflict or manual intervention. Record the outcome against simply exiting. Do not adopt the extra trades unless they add repeatable net value.

## Work and acceptance

| Stage and owner | Evidence required |
| --- | --- |
| 1 · Research developer, separate SDK workspace | Adapt [preview comparison](../../examples/hosted_platform/options_compare.py) and [SDK checks](../../sdk/python/kite_algo_worker/options/analysis.py). Replay a frozen chain twice with identical results. Record timestamps, versions, configuration, immutable leg identities, depth, costs and exclusion reasons. Historical underlying bars alone cannot recreate historical option quotes. |
| 2 · Research developer | Collect at least 20 valid paired study days after calibration. Publish all opportunities, skips, net results, worst adverse move, drawdown, stop slippage and time underwater by regime and expiry distance. Compare against both unfiltered arms and staying flat. |
| 3 · Independent reviewer | Freeze one candidate, then evaluate at least 10 later unseen sessions with base and doubled slippage. Require positive net expectancy after costs, stable paired advantage and no safety failures before considering Practice. Report uncertainty and extend the sample if inconclusive. These are research minimums, never qualification credit. |
| 4 · Backend and operator | Test stale inputs, one missing hedge, partial short fills, duplicate events, lost acknowledgement, restart during exit, manual close, concurrent ownership and cutoff. Require no excess short, duplicate send, released hedge against an open short or unaccounted residual. Verify a single pinned candidate through §4.9 independent Practice evidence. |
| 5 · Krishna | Decide whether to continue. Any funded pilot requires separate approval of the exact structure, maximum rupee exposure, timing, supervision and exit procedure. |

Only after the baseline holds, compare a profit target, then trailing, then one adjustment in separate experiments. An adjustment must reconcile the old generation and validate fresh hedges and limits before a new short. Keep only improvements that survive unseen data and added costs.

**What exists today.** [Intraday analysis](../../backend/assistant/intraday.py) supplies window data. [Since-entry analysis](../../backend/assistant/since_entry.py) uses sampled history for review. Neither is an exit trigger. The rollout checked two synthetic four-leg previews and exit compilation. The paired recorder, signal study, decision card and market rehearsal above are planned work.

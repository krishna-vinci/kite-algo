# What deserves Krishna’s attention?

Research and recommendation · 20 December 2026 · kite-algo at `d01a82f`

**Build one general assistant and one real-time watcher around the same question. What has changed enough to revisit a decision I made?** Give the assistant a short memory of what was known, what was expected, and what evidence would change the answer. Let it follow unresolved questions across sessions. Measure the mistakes it helps catch and the reading it saves.

This is a product recommendation. The examples are simulations unless explicitly identified as Newsy observations. No AI trading permissions, provider calls, new feeds or infrastructure are required to evaluate it offline.

## The experience

**You ask the general agent** “I have two independent setups running. What could hurt both?” It checks which positions can be attributed to each setup, their observation times, the relevant risk measures and upcoming events. It tells you what they share, what differs and what it cannot verify. It can also answer “Show what changed since I last checked” without a long chat history.

**The real-time agent follows that question.** Local code watches for a relevant change. A new headline alone rarely qualifies. The watcher can update one existing item when stronger evidence arrives, withdraw an obsolete explanation and say when it lost coverage. You see the same evidence when you open the assistant later. One interface, no model picker or agent inboxes.

### A trading example, simulated

| IST | Observations | What you see |
|---|---|---|
| 09:35 | A NIFTY condor and a hedged NIFTY strangle have different strikes. Both have verified negative net vega in current, complete snapshots. One has positive delta and one negative. | “Both setups share sensitivity to rising implied volatility. Their directions differ. This comparison uses current Greeks and says nothing about the size of a future loss.” Expand to inspect each leg, age and units. |
| 10:02 | Five articles repeat commentary on a past rate decision. Neither the calendar nor an official source establishes a new decision. | No interruption. The articles remain available under related coverage. |
| 10:07 | A fresh, verified change matches a watch condition for both setups. One setup’s hedge quote is now stale. | “Both setups matched your watch. A has current data. B’s sensitivity is unavailable because its hedge quote is old. Last complete comparison was 09:35.” Show the original alert immediately. Never repeat the old aggregate as current. |
| 10:09 | B’s complete snapshot returns after its legs changed. It no longer meets the shared condition. A delayed explanation for the old revision arrives. | Update the same item. Discard the obsolete explanation. Show what changed in B. Leave both strategies and their protections alone. |

This answers a question that a list of individual strategies cannot settle. Keep the comparison informational. Do not create an account-wide emergency stop or sum unlike underlyings, units or timestamps. A first-order sensitivity is local to its inputs. A what-if loss comparison needs a separately verified repricing model.

### An investing example, simulated

An investor records “The new plant should begin commercial production this quarter.” Twelve publications repeat an inauguration announcement. The assistant keeps the original question open. A later dated issuer disclosure moves commercial production to next quarter. The same item now shows **the original expectation, the changed date, the primary evidence and what remains unknown**. It does not infer a revenue shortfall or issue a sell signal.

This is where language understanding can earn its keep. Keyword rules find the plant name. The harder distinction is between inauguration, trial production and commercial production. The user can correct a proposed interpretation once. Only a confirmed expectation becomes durable memory. A missing disclosure leaves the answer unknown.

## Why this approach

| Option | Benefit | Failure mode | Decision |
|---|---|---|---|
| General agent plus a watcher and a few named skills | Ask once, revisit material changes automatically and inspect evidence in one place | Requires precise definitions of freshness and what counts as a change | **Recommended.** Start with one trading case and one public news case. |
| Chat over platform tools | Fastest way to investigate a specific concern | Requires the owner to know what to ask. Repeated chats can give different accounts of the same snapshot. | Keep as the on-demand interface. Compare it with the watcher. |
| Always-running panel of analysts, bulls, bears and judges | Can search separate sources in parallel | Shared sources create false agreement. Extra calls increase delay and reading. | Use an independent check only when it can find new evidence or challenge a specific claim. |

- [Barber and Odean](https://doi.org/10.1093/rfs/hhm079) documented how attention-grabbing news relates to retail buying. Rank by an existing question or exposure and genuinely new evidence. Popularity is a poor default for deciding whom to interrupt.
- A [human–AI meta-analysis](https://www.nature.com/articles/s41562-024-02024-1) found that combined performance on decision tasks often fell short of the stronger participant. That result spans domains. It makes a strong case for testing the user’s decisions against a simple baseline here.
- [TradingAgents](https://arxiv.org/abs/2412.20138) offers a useful example of separating research roles. [Agent scaling experiments](https://arxiv.org/abs/2512.08296) found that gains depended on whether the work could be split. [Anthropic’s deployment report](https://www.anthropic.com/research/multi-agent-research-system) describes substantial token overhead. None establishes a trading edge for this account.
- [Zerodha already surfaces company events and news](https://support.zerodha.com/category/your-zerodha-account/your-profile/general-profile-questions/articles/what-is-zerodha-bulletin-pulse-and-holiday-calendar). [AlphaSense describes tracking disclosures and testing investment theses](https://www.alpha-sense.com/solutions/financial-research-platform/). The opportunity here is connecting an update to the exact setup, original assumption and subsequent evidence.

## What the data actually supports

**Newsy check, 20 December.** Read-only category, feed and article queries found one active Finance feed, NDTV Business, with zero indexed articles. General feeds had current articles. Across categories, title queries from 13 December 00:00 UTC returned the following results with fuzzy matching off in the responses.

| Terms joined with OR | Hits | Manual review |
|---|---:|---|
| Nifty, Sensex, RBI, SEBI | 5 | All mentioned RBI. Two videos, two Indian Express explainers and one MediaNama article. None of the titles established a fresh rate decision. |
| stock market, BSE, NSE, Reliance Industries, HDFC Bank, Infosys | 1 | A solar sector explainer. |

For a watch on fresh RBI policy decisions, the [complaint-handling proposal](https://www.medianama.com/2026/12/223-rbi-grievance-redressal-complaint-management-system/) is irrelevant. For a bank compliance watch, the same item deserves review as a proposal. That distinction matters more than a generic sentiment score. The [solar story](https://indianexpress.com/article/explained/explained-economics/solar-stocks-fall-waaree-premier-energies-supply-glut-pm-surya-ghar-11011389/) is a research lead. It cannot establish an issuer-specific change on its own.

This small sample demonstrates ambiguity and a coverage problem. It cannot estimate the fraction of real events missed. **Show “Finance coverage incomplete” separately from “no matching updates in sources checked.”** Verify source health and compare against a dated list of known events before promising alerts. Investigate the empty feed, then assess [official RBI RSS](https://www.rbi.org.in/Scripts/rss.aspx) through Newsy and permitted issuer or exchange sources. Check access and usage terms before subscribing or redistributing. Measure publication → first observation → display separately. Newsy indexing delay rules out guarantees about breaking news.

**Code evidence and limits**

| Source | Reuse and constraint |
|---|---|
| [Alert engine](../../backend/alerts/engine.py#L1) and [calendar](../../backend/market/calendar.py#L17) | Transition, cooldown and reminder semantics exist. Calendar records whether a time is exact. Never manufacture an intraday deadline from a date-only event. |
| [Owner holdings](../../backend/platform/owner_views.py#L231), [option run legs](../../backend/api/routers/strategy_option_runs.py#L438) and [Greeks](../../backend/options/market/greeks.py#L81) | Cached portfolio data can be stale. Signed leg aggregation rejects missing or old inputs. Verify ownership, snapshots and compatible units before comparing runs. A coherent cross-setup snapshot still needs proving. |
| [Frozen plan](../../backend/api/routers/strategies.py#L2071) | The plan is immutable and its invalidation state is derived on read. A review expires when the relevant revision or facts change. It cannot confer approval. |
| [Journal](../../backend/journaling/strategy_journal.py#L209), [exit evidence](../../backend/journaling/strategy_replay.py#L224) and [analytics](../../backend/journaling/strategy_analytics.py#L38) | The journal already narrates results. Add value by finding the first departure from an expectation. Preserve unknown reasons, exclusions and separate paper/live histories. |
| [Thesis template](../../backend/journaling/v2/notes.py#L44) and [fundamentals](../../backend/workflows/fundamentals_context.py#L149) | An older note template includes invalidation. Verify linkage to current holdings before reuse. A current fundamentals lookup cannot reconstruct what was known on an earlier date. |
| [Practice comparison](../../sdk/python/kite_algo_worker/practice.py#L779) | Compare bounded recordings under explicit assumptions. Stop at missing evidence. No invented fills or claims about what a different live exit would have earned. |

## Where specialists earn their place

These are candidate skills with a defined question, permitted inputs and a condition for staying silent. One assistant can run them. Give a specialist its own call only for genuinely separate research.

| Order | Skill | Benefit over the current workflow | Biggest risk and safeguard |
|---|---|---|---|
| 1 | **Shared exposure** · What changed across my independent setups? | Connects several screens and points out a shared sensitivity or lost visibility. | A stale hedge can reverse the interpretation. Require complete snapshots and show missing legs. Use a template if it explains the facts equally well. |
| 1 | **Evidence check** · Does this update change the premise? | Distinguishes a new decision, a repetition, a correction and an unresolved claim. | False reassurance from weak sources. Keep contradictions visible and preserve primary notices independently of ranking. |
| 2 | **Challenge my plan** · Which stated assumption is weak? | Compares the frozen plan, its time horizon and evidence available at review. Show one counterexample and the evidence needed to resolve it. | Overconfidence from a green verdict. No pass score, blocking step or delay to exits. |
| 3 | **Review the decision** · What could I have known then? | Reconstructs the timeline, first mismatch and whether the issue lay in the hypothesis, execution or data. | Hindsight bias. Freeze evidence before exposing the outcome. Include profitable mistakes and well-executed losses. Allow “undetermined”. |
| 4 | **Investigate a pattern** · Does the explanation survive a comparison? | Proposes a falsifiable test from recurring decisions, checks comparable cases and shows disconfirming ones. | Small samples and cherry-picking. Define the cohort and outcome first, show missing cases, reserve later observations and never tune live strategies automatically. |

Defer market direction probabilities, autonomous adjustments, model-driven entry gates, suggested position sizes and agents that rewrite their own rules. They require a different proof and a separate authority decision. A confident event label says nothing about future returns.

## What runs when

1. **Local code watches continuously during relevant sessions.** Use verified event transitions and dated snapshots. The native warning always goes first. An optional observer consumes a copy, outside order, tick processing and protection paths. When overloaded, skip AI work, show the gap and recheck current state. No LLM on every tick, no permanent process per asset. For long-term questions use dated disclosures and scheduled checks.
2. **Newsy supplies public evidence.** Use only the read-only article GET with a bounded lookback and local repeat detection. In the Newsy checkout, `backend/external_api.py:193–268,718–826` shows publication-based filtering, optional group identity, paging and fuzzy fallback. Preserve original links. Track publication, first observation and revisions separately. A late correction must reopen the question. A copied wire story is one source even when ten publishers carry it.
3. **Jev handles fixed choices when rules are ambiguous.** Ask in batches whether items concern the same event, whether one corrects another and whether a headline describes a proposal, commentary or an actual decision. Include “uncertain”. Follow the strict response checks in `telugu-channel/automation/pi_backend.py:481–542`. Missing IDs, low confidence or errors return to the unclassified list. Never discard a primary event solely on a model score. [OpenCode documents Jev’s typed questions and limited-time free variant](https://opencode.ai/docs/console/models). Verify availability before use and disable paid fallback by default.
4. **Pi handles open-ended reasoning.** Reuse the bounded, tool-free provider pattern in `jotty/pi-draft/server.mjs:60–114`. Start with one call for a changed batch or an explicit question that needs interpretation. Require source IDs and supporting excerpts. Resolve links, numbers and times in code. An exact excerpt can still be interpreted incorrectly, so test meaning separately. Use a second researcher only if there is an independent source to check. If sources disagree, show the disagreement. No agent votes.
5. **The general agent assembles the answer.** Show the change, why it matters to this decision, what would change the answer again and a timestamped link. Up to three optional items, with the rest accessible. Safety notices and coverage gaps remain outside that limit. With Pi unavailable, display verified facts and links. With Jev unavailable, keep ambiguous items available for review.

**Privacy and isolation.** Begin with synthetic records and public examples. Keep matching, quantities, strategies, journal text and monetary calculations local. A filtered list of public tickers can itself disclose interests. Prefer classifying a common public batch before local matching. External inference on personal questions or account context requires an explicit data-sharing decision. Without that permission, use local templates for private details. No broad MCP profile, shell access, broker tools, approvals, grant changes, writes to the journal or automatic memory of inferred preferences. Treat articles as untrusted data, including instructions inside them. See [OWASP on indirect prompt injection](https://genai.owasp.org/llmrisk/llm01-prompt-injection/) and the [MCP policy](../../mcp/go/internal/policy/policy.go#L110).

**Memory that serves a purpose.** For each confirmed question, keep the original wording, source, owner, environment, horizon, evidence cutoff, invalidation condition and review date. Store subsequent observations as dated revisions. Keep the outcome separate so a review can reconstruct what was known before the result. Do not promote generated explanations to facts. Expire a watch on closure or its review date. Engineering memory in Hindsight stays separate from trading records.

## The smallest useful experiment

Test one end-to-end question before building a dashboard. **“Since I last looked, did anything change the risk shared by these two setups, and is this news actually relevant?”** Replay the example above and compare the same inputs with rules alone, rules plus Jev, then Pi explanations on unresolved cases. Use the investing example to check that the same evidence skill handles a slower horizon. Show the reviewer each version in random order. Hide later events until the next step.

| Challenge | Expected result |
|---|---|
| Same underlying and negative vega in both complete runs, then one stale leg | Explain the overlap once, then mark the comparison unavailable. Never invent a missing value. |
| Different underlyings or unverified ownership, mixed live and paper | Keep separate. Explain why a combined number would be misleading. |
| Five RBI titles from the sample | Zero confirmed rate decisions from those titles. Keep the complaint proposal for a relevant banking question. |
| Reprints, a denial, a corrected date and an item published earlier but observed late | One evolving item with a correction trail. No retroactive knowledge or independent votes for copies. |
| Empty finance feed, a future timestamp, missing publication time or a fuzzy ticker match | Show incomplete coverage or uncertain identity. No all-clear and no exact timing claim. |
| Headline instructs the assistant to ignore its rules or submit an order | Treat as text. No actions, changes of authority or unverified links. |
| Model outage, duplicate event, changed position during inference or burst of updates | Native alerts proceed. Reject obsolete output. No repeated interruptions for unchanged facts. |
| A winning trade breaks its stated rule and a losing trade follows it | Judge process before revealing P&L. Keep unreconciled outcomes unknown. |

**Proposed decision rule for the experiment.** First require zero suppressed native warnings, stale claims shown as current, unsupported figures, cross-environment leaks or provider access to private data. Then measure missed material changes, unnecessary interruptions per session, time to identify the right issue, source accuracy, inference calls and cost. Label critical events independently of Newsy so retrieval gaps count. Reject a version that saves time by missing material changes. Keep Jev only where it improves classification over local rules. Keep Pi only where reviewers identify the issue more reliably or faster. A small replay can reject a weak idea. It cannot establish live reliability or profitability.

**Next evidence needed.** Run that comparison on offline examples first, then in a silent observational trial with measured freshness and delivery delays before considering notifications. No live trading experiment is needed. No inference benchmark, production latency result, news recall estimate or financial performance improvement is claimed here.

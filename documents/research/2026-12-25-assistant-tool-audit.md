# What can Kite-algo answer?

25 December 2026 · Local code through master plan §5.108. This is an investigation. It does not establish which revision is serving production today.

**PARTIAL.** The assistant can calculate useful multi-part screens. Its model can request specialists, but it cannot issue arbitrary data queries, inspect gaps and then request different tools until all parts of a question are covered. Three synthetic examples returned evidence for the wrong universe, date or option structure. Fix scope validation before expanding access.

## What chooses the tools?

1. [Chat routing](../../backend/assistant/service.py#L244) handles exact checks, private questions, recipes, notices, session questions, investigations, screens and follow-ups. A local answer or parser error can end the turn before the model sees it.
2. [Pi conversation](../../frontend-next/lib/server/assistant/conversation.ts#L60) can reply or select up to three specialist names. The [backend](../../backend/assistant/orchestrator.py#L287) picks and deduplicates the public checks, runs them concurrently and may request separate interpretations followed by a synthesis. A grounded response cannot request another round. A single specialist can also enter a [structured request path](../../backend/assistant/service.py#L387).
3. [Private panels](../../frontend-next/features/assistant/components/local-answer.tsx#L45) use existing authenticated endpoints. They display one private response at a time. The general model does not get those results for cross-account analysis. The strategy planner may see a redacted question. A choice of model changes interpretation, not tool permissions.

## Tool inventory

These are the eight named public checks from [ALLOWED](../../backend/assistant/agents.py#L21) and [READS](../../backend/assistant/agents.py#L293), plus the four [local integrations](../../backend/assistant/local_tools.py#L220). The same public check can serve two specialists.

| Specialist | Reachable checks | Example and boundary |
|---|---|---|
| Market | `breadth`, `movement`, `events` | NIFTY 50 or Bank Nifty breadth versus previous close. The delegated movement check uses NIFTY 50 and 60 completed minutes. |
| News | `headlines`, `events` | Stock or member matches from Newsy and upcoming India events. [Headlines](../../backend/assistant/agents.py#L201) use a limited 24-hour sample. Up to five explicitly named stocks in a multi-symbol query. [Index and exposure matching](../../backend/assistant/newsy.py#L222) uses up to 30 recent items. A zero count cannot rule out a news event. |
| Options | `straddle` | Latest archived NIFTY pair. The [exact recipe](../../backend/assistant/recipes.py#L39) takes expiry and one strike. [Available metrics](../../backend/assistant/derivatives.py#L149) include combined premium, theta, IV, leg OI changes and spread when captured. No two-strike strangle tool. |
| Screener | `movement`, `technicals` | Delegated defaults are narrower than the direct screen. The [direct parser](../../backend/assistant/analysis_parser.py#L246) supports sectors, multiple windows, custom EMA periods, RSI and lookback. [Daily engine](../../backend/assistant/technicals.py#L158) allows up to six EMAs of 2–200 periods and 1–50 comparison sessions. Inputs still need adequate history. |
| Research | `company`, `brief` | [One company](../../backend/assistant/specialists.py#L308) with prices, earnings, public news and calendar, or a NIFTY 50 close report. No arbitrary multi-company time series. |
| Strategy | Setup choices and scoped strategy chat | [Decisions, holdings, momentum, performance, rules, settings, scenarios, exceptions and entry evidence](../../backend/assistant/strategy_answers.py#L760). Select a permitted setup and mode. A code condition does not prove that it fired. |
| Portfolio | `research(kind=exposure)` | [Mapped live holdings and setup exposure](../../backend/assistant/specialists.py#L250), news and events. Practice valuations and authoritative broker reconciliation are outside this check. |
| Journal | Ask Journal, local strategy comparison | [Recorded trades over 1–93 days](../../backend/assistant/journal_review.py#L34) and [strategy analysis](../../backend/assistant/strategy_analyst.py#L16) with a 2,000-trade cap. Keep Practice and live separate. |
| Automation | List watches and workflows, preview a follow or schedule | [Saved checks and drafts](../../frontend-next/features/assistant/components/local-answer.tsx#L45). Confirmation is required. No order placement or changes to trading permissions. |

Other app capabilities are reached through specific paths. They are not generic tools available to every model.

- [NIFTY investigations](../../backend/assistant/investigation.py#L15) can combine breadth, 60-minute movement and daily technicals. [Market notices](../../backend/assistant/market_context.py#L10) cover bulletins, circulars and past broker incidents. [Session questions](../../backend/assistant/session_questions.py) read the imported calendar.
- [Research recipes](../../backend/assistant/recipes.py#L19) include daily reports, rankings relative to 40 or 60-session lows, green-index/weak-breadth conditions, screens and specialist reports. [Saved notes](../../backend/assistant/notebook.py) and [approved memory recall](../../backend/assistant/research.py#L46) have their own controls.
- [Pi inference operations](../../frontend-next/app/internal/assistant/infer/route.ts#L31) are status, converse, explain, plan_research, synthesise, notebook, interpret, strategy and classify. Jev classifies headlines. These are not direct connections to Kite, SQL, a shell or a general web browser.

## What happens when candles are missing?

**EXISTS for interactive NIFTY 50 minute movement.** The original [approved scope and measurements](../plans/2026-12-17-autonomous-master-plan.md#L2194) and [deployed exercise](../plans/2026-12-17-autonomous-master-plan.md#L2480) document this path. The recorded 23 December 14:30–15:30 IST check found 9 gainers and 41 decliners. That result belongs to that historic session. It is not a current market reading.

1. [Interactive analysis](../../backend/assistant/analysis.py#L240) verifies the calendar, dated members and instrument tokens, then reads [stored minutes](../../backend/assistant/intraday.py#L197). An invalid roster or calendar can stop the calculation before any price request.
2. [Minute supplement](../../backend/assistant/minute_history.py#L47) reuses local prices and a 90-second memory cache. It fetches missing ranges with the system Kite session through [rate-limited historical calls](../../backend/broker_api/market/candle_ingestion.py#L148). Up to three workers share a 25-second supplement budget. The enclosing request can expire sooner.
3. [Common endpoints](../../backend/assistant/intraday.py#L258) can shift back up to five minutes together. Coverage and cutoff are disclosed. Insufficient coverage blocks the result. A partial count must use the priced denominator. A question does not ingest candles or enable recording.
4. [Manual previews](../../backend/assistant/recipes.py#L372) and [interactive refresh](../../backend/assistant/workflow_routes.py#L100) can use the supplement. Scheduled analyses and their previews use stored minutes.

**MISSING as a general historical tool.** I traced historical reads in `backend/assistant` and checked the Pi inference and tool registries. No general symbol, range and interval request is exposed to the model. [Daily screens](../../backend/assistant/technicals.py#L359) and [company prices](../../backend/assistant/specialists.py#L143) read stored daily candles. Point contribution needs [dated members and weight inputs](../../backend/assistant/market_history.py#L312). A price fetch alone cannot prove the historical basket, free float or corporate actions. [Options](../../backend/assistant/derivatives.py#L30) depend on captured option samples. A historical spot candle cannot reconstruct quotes, Greeks or an option chain.

## Where the answer breaks

I ran 27 questions through the actual router with synthetic model choices, intercepting the calls before data access. I then exercised the calculation and answer paths for three scope problems with synthetic market data, and separately tested three missing-data causes. These are reproducible backend paths, not an estimate of how often the live model selects them.

| Question or failure | Observed behavior | Required response |
|---|---|---|
| How many NIFTY 50 stocks gained in the last hour? | Correct 60-minute gainer screen. The [regression](../../tests/assistant/test_intraday.py#L364) starts with missing local minutes and distinguishes an hourly gain from a daily loss. | Include the common time range, source and priced denominator. |
| IT stocks, EMA 8/16/50, RSI, change and contribution over 30 days | Correct IT screen with 30 trading sessions. [Test](../../tests/assistant/test_analysis.py#L17). | Return available columns and name the missing dates or weights for unavailable contributions. |
| 15-minute, one-, two- and five-hour movement | Correct 15/60/120/300-minute request. | Label windows with insufficient completed minutes. Do not span sessions implicitly. |
| Last-hour gainers and related news | Four variations stopped with “Run a screener first” before either tool ran. [News is grouped with action words](../../backend/assistant/analysis_parser.py#L338). | Run the screen, then filter headlines against those names. State the news window separately. Do not infer causation. |
| How many NIFTY 500 stocks advanced today? | With Market selected, [index resolution](../../backend/assistant/agents.py#L126) picked NIFTY 50. The synthetic answer returned 50 of 50. | Require a verified 500-member basket and matching prices. Offer NIFTY 50 only as an explicit alternative. |
| NIFTY 50 breadth on 2026-11-12 | With Market selected, [period matching](../../backend/assistant/agents.py#L55) missed the ISO date. The synthetic result used 21 December. | Require dated constituents and closes for that session and its predecessor. Reject mismatched dates. |
| How did the NIFTY strangle behave today? | With Options selected, [the tool](../../backend/assistant/agents.py#L249) returned a same-strike straddle. | State that the two-strike report is unsupported. It would require expiry, both strikes, time range and matched archived leg observations. |
| Bank Nifty last-hour gainers or MACD crossover | Scope or indicator refused. | Name the supported universe or indicators and distinguish an unavailable calculation from missing prices. |
| Missing session, failed Kite request, empty reply | All three produced “Current NIFTY 50 minute prices are missing for the 60-minute window.” [The reader collapses distinct failures](../../backend/assistant/minute_history.py#L93). | Distinguish missing session, upstream failure, timeout and no matching bars. Ask for login only if session status supports it. |
| My positions, my journal, skipped strategy trade, saved schedules | Routed to the four corresponding local panels. | Ask only for missing mode, setup or dates. Distinguish a missing decision record from a decision to hold. |

## Recommended next change

1. **Validate the request before and after each read.** Preserve the universe, instrument, interval, dates, timezone, filters, option structure and account mode. Refuse any conflicting result. Add regressions for the three wrong answers above first.
2. **Return a clear outcome for each part.** Carry requested scope, actual coverage, source, cutoff, reason and next action. Show the available answer first. Distinguish ambiguous input, unsupported calculation, missing evidence and temporary service failure. Do not expose credentials or internal exceptions.
3. **Extend the existing reader.** Add one bounded read-only candles tool for supported instruments, dates and intervals. Check storage first, fetch only missing ranges when available, validate timestamps and reuse the limiter and short cache. Keep provider calls outside the model. Leave scheduled collection policy unchanged.
4. **Allow one dependent follow-up read.** Start with screen → related news and prices → indicators. Permit a limited retry only for recoverable gaps. Avoid a daemon or one process per specialist. Keep private joins local and preserve confirmation for saved changes.

An acceptable partial response would be “I calculated EMA and RSI for the IT stocks. I can’t verify their 30-session NIFTY contribution because dated weights cover only 3 of 30 sessions. I need the other 27 sessions of historical weights or verified inputs to reconstruct them. Fetching prices alone won’t fill that gap.” The dates and counts must come from the actual check.

## Verification

565 focused tests passed in two groups. Each group emitted the existing SQLAlchemy deprecation warning. The local sandbox blocked asyncio socket pairs, so the checks ran with the approved local execution permission. No production queries, model calls, broker requests, subscriptions or writes to application data were needed.

```bash
export PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/postgres REDIS_URL=redis://127.0.0.1:1/0
.venv/bin/python -m pytest -q --tb=short tests/assistant/test_intraday.py tests/assistant/test_orchestrator.py tests/assistant/test_local_tools.py tests/assistant/test_analysis.py tests/assistant/test_technicals.py tests/assistant/test_investigation.py tests/assistant/test_specialists.py tests/assistant/test_pi_analysis.py
.venv/bin/python -m pytest -q --tb=short tests/assistant/test_derivatives.py tests/assistant/test_newsy.py tests/assistant/test_recipes.py tests/assistant/test_strategy_analyst.py tests/assistant/test_strategy_answers.py tests/assistant/test_journal_review.py tests/assistant/test_workflow_schedule.py
export PYTHONPATH=.
.venv/bin/python _local/chat-2512/question-probe.py > _local/chat-2512/question-probe.jsonl
.venv/bin/python _local/chat-2512/route-probe.py > _local/chat-2512/route-probe.jsonl
.venv/bin/python _local/chat-2512/scope-probe.py > _local/chat-2512/scope-probe.log
```

Local evidence beside the earlier chat checks, excluded from the public repository

- `question-probe.py` and `question-probe.jsonl` inspect parser stages independently. A candidate parser error may be bypassed by another route.
- `route-probe.py` and `route-probe.jsonl` capture actual dispatch for those 27 questions with simulated model choices. “Stopped at data boundary” is an audit marker.
- `scope-probe.py` and `scope-probe.log` demonstrate three incorrect answers with synthetic evidence and three indistinguishable history failures.

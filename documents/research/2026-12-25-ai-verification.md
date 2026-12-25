# AI verification after Kite reconnection

> Historical test record. The [25 December release](../plans/2026-12-17-autonomous-master-plan.md#5122-release-and-browser-sign-in--25-december-2026-ist) supersedes the deployment status below.

25 December 2026 IST · Assistant candidate `90aff68` · **Partial. Hold the release.**

The [alerts and screeners review](2026-12-25-alerts-screeners-ai-review.md) correctly identifies a gap between chat and the alert engine. The new assistant can answer the last-hour question and help draft a morning report. It still cannot complete any of the four alert and screener tasks in that review. The broader [redesign](../plans/2026-12-25-screeners-alerts-ai-master-plan.md) awaits approval.

## What the trader sees

| Request | Verified outcome |
|---|---|
| Hi | DeepSeek replied conversationally with a short greeting. |
| How many NIFTY 50 stocks gained in the last hour? | **28 up, 22 down**, Dec 24 from 14:30 to 15:30 IST. The app used 60 minutes. |
| Last 15 minutes of gainers and related news | **30 up, 18 down, 2 flat**, Dec 24 from 15:15 to 15:30. The news lookup received exactly the 30 gainers. One of 30 recent headlines matched TATASTEEL and TMPV. It was published on Dec 25, after the price window. It cannot explain the move. The app explicitly declined a request restricted to the same 15 minutes. |
| Compare INFY and TCS from Nov 2 through Nov 30 | First to last daily close, 20 bars each, **+4.35%** and **+3.94%**. |
| HDFCBANK hourly RSI over 90 days | **RSI 14 of 39.09**, independently recalculated from 375 returned 60-minute bars. This gives the latest reading. There is no 90-day RSI trace in the answer. |
| INFY one week and three months | DeepSeek requested `market_returns` with 1W and 3M. The percentages match fresh Kite candles. See the date and fallback problems below. |
| NIFTY 50 IT stocks with EMAs, RSI, 30-session returns and index points | Partial. The phrase “return over 30 sessions” was refused as a threshold. Earlier wording in the parser tests succeeds. Directly evaluating the supported table produced four stocks, one with incomplete fields. Only 4 of 30 sessions had sufficient data for attribution. The earliest stored membership snapshot was Dec 21. The table withheld 30-session points. |
| My portfolio, journal, strategy or reports | Routed to local exposure, journal dates, setup choice and saved checks respectively. The portfolio route offers current exposure. It did not answer a daily performance question. No private account answers were sent to DeepSeek for these checks. |
| NIFTY 50 report every morning | Produced a reviewable request with schedules enabled. Nothing activated. |
| After-close breadth and leaders note | Real DeepSeek suggested the two sections and closing schedule. The app explained that leaders use estimated 30-session points. Verified note creation, edits, reopen, search, confirmation safeguards and ten simulated sessions without AI. |

Dec 25 was closed. The last completed cash session was Dec 24. Every constituent's sign and displayed percentage in both gainers tables was checked against the respective minute closes. The rate-limited read of all 50 members plus the index took 17.58 seconds for the combined missing windows. This is data retrieval time only.

## Two different return answers

| INFY daily close | Saved | Newly read from Kite |
|---|---:|---:|
| Sep 24 | 1,014.50 | 991.80 |
| Dec 17 | 1,095.20 | 1,095.20 |
| Dec 24 | 1,080.00 | 1,083.50 |
| One week | −1.39% | −1.07% |
| Three months (91 days) | +6.46% | +9.25% |

The saved and fresh closes differed on 62 of 100 comparable INFY dates and 2 of 43 TCS dates. On Dec 24 the saved closes equalled the final minute closes for both stocks. Kite's daily candles and quoted last prices agreed with one another. This observation alone does not establish why the older bars differ. No stored rows were repaired.

With the quote unavailable, the assistant correctly dated the fresh historical answer to Dec 24. With a quote available, the [returns service](../../backend/market/returns.py) supplied the fetch timestamp. DeepSeek described the same percentages as of Dec 25 at 13:41. Use the last included bar's date on closed days and keep the retrieval time separate. Check whether historical prices share the same adjustment basis and finalization time before treating saved history as interchangeable with fresh data.

## Four review prompts with production-equivalent flags

| Request | What actually happened |
|---|---|
| Alert me when INFY crosses 1600 | Chat offered the generic automation draft. Its recipe parser refused the request. The alert engine separately accepts an explicit price crossing. |
| Tell me when RELIANCE RSI drops below 30 | The model asked whether this meant past dates or future monitoring. The recipe parser cannot create this rule. |
| Screen NIFTY 500 for EMA 9 crossing above EMA 18 | The complete chat path declined the universe. The isolated helper selected Journal, as reported, but that was not the final answer. |
| Pause my INFY alert | Offered a list. No item was identified and no pause was proposed. |

Synthetic probes also reproduced a historical crossover matching again, a missed real crossover, a false crossover, percentage and previous-high errors, and a holiday resolving to a prior slot. These probes do not establish that a real notification was sent. The full set of eleven findings was not retested. Fix rule correctness before allowing chat to activate rules.

## Test boundary and evidence

Production was used for read-only public market observations, presence of dated snapshots and configuration checks. Public candles were retrieved through the deployed Kite readers. The assistant service replayed those observations and the Newsy sample against disposable PostgreSQL, with real Pi and DeepSeek 4.1 Flash on the candidate web image. Exact historical calculations and the filtered news lookup run in code. The separate production market-return read confirmed the fresh numbers. These were service and component tests, without a signed-in end-to-end production browser run. Live-session latency and actual notification delivery remain untested.

The production API still runs `callback-f460d07`, and web runs `release-5dbf61639fc0`. Preserve the callback when preparing a future release. No production notes, schedules, alerts, grants or orders were created or changed.

### Reproduction record

Local wrappers and logs are under `_local/verify-2512/resumed/`. The public snapshots are dated inputs. The first capture obtained daily and hourly data in `obs.raw` then failed unpacking the deployed minute reader's boolean return as the candidate's tuple. The corrected capture wrote `min.raw`. The model runs use the existing Pi subscription. Replaying them requires the candidate web image, the captured data and a free disposable PostgreSQL port 15433.

```bash
D=_local/verify-2512/resumed
bash "$D/observe.sh"
bash "$D/news.sh"
bash "$D/run"
bash "$D/extra"
bash "$D/flags"
python3 "$D/verify.py"
bash "$D/isolated"
(cd frontend-next && npx --no-install vitest run features/assistant/components/{conversation,local-answer,notebook,notebook-templates,assistant-workflows,analysis-table,assistant-home}.test.tsx features/strategies/components/strategy-chat.test.tsx)
for n in chat repro crossover-probe ability; do
  PYTHON_DOTENV_DISABLED=1 DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/postgres REDIS_URL=redis://127.0.0.1:1/0 .venv/bin/python "_local/alerts-audit-2512/$n.py"
done
```

- `run` passed 9 notebook cases. `extra` checked the quote-available path, ambiguity, supported periods and private routing. `flags` repeated six requests with watches on and external delivery off. The first isolated run had watches off, so its disabled schedule response is superseded.
- `verify.py` passed the independent return, Wilder RSI, breadth, news membership and greeting checks.
- `isolated` passed 493 backend tests with the strategy-context opt-in. The 8 UI files passed 124 tests. The four audit scripts completed and exposed the behavior described above.
- A separate run with the provider still enabled returned 484 passed, 6 skipped and 3 failures. Two comparisons received extra text or varying prose. The third produced a clarification instead of the expected fixed response. The failures were `test_analysis.py::test_a_new_period_right_after_a_narrowed_answer_reruns_the_screen` (line 553), `test_analysis.py::test_the_model_keeps_its_history_and_cannot_widen_a_group` (line 650) and `test_intraday.py::test_question_fills_missing_minutes_once_without_recording` (line 419). All three passed in the normal isolated run. The provider-enabled run remains a separate result.

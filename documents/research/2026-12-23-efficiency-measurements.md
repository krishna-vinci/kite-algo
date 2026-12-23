# Kite Algo efficiency measurements · 23 December 2026

**Keep the current service boundaries.** The options metadata and Pi import changes are live in build `6829a8f9e083` from `4af90aa`. The candle pipeline and Go implementation are experiments. The Go prototype processed this workload 15.81 times as fast, but the production candle aggregator had zero subscriptions during the sample. Moving that loop today would save essentially no CPU at that observed load.

## What the running system used

Ten Docker snapshots from 11:06:53 to 11:07:48 IST, after the restart, with Practice protection running. CPU percentages measure fractions of one logical core. Memory is Docker-reported container usage. Each row gives the median of the samples, with totals calculated per snapshot first.

| Service | Memory, MiB | CPU | Peak sampled CPU |
|---|---:|---:|---:|
| PostgreSQL | 848.3 | 8.89% | 13.61% |
| Python app | 516.3 | 26.00% | 69.41% |
| Go market runtime | 106.6 | 1.94% | 13.12% |
| Frontend | 87.0 | 0.00% | 0.00% |
| Strategy runner | 23.2 | 0.00% | 72.56% |
| MCP | 18.4 | 0.00% | 0.00% |
| Redis | 15.5 | 2.62% | 6.93% |
| Worker gateway | 13.4 | 0.00% | 0.01% |
| Backup | 4.4 | 0.00% | 0.00% |
| **Nine containers** | **1,633.0** | **49.77%** | **111.78%** |

Total memory ranged from 1,594 to 1,648 MiB. The database and app accounted for about 84% of the median footprint. Database pages can be useful cache. The short window cannot establish a full-day peak, leakage, a minimum server size or how much memory the release saved. The runner spike merits a longer sample before tuning.

## What changed in production

### Option chain lookups

As an index moves, the app looks up different groups of strikes around it. [OptionsSession](../../backend/broker_api/options/options_sessions.py) keeps the contract details in memory so it can reuse them. Previously a group could stay there indefinitely if the market never revisited it. A miss now evicts entries aged 60 seconds or more. Hits keep the original deadline. Idle sessions do no background work.

“Synthetic” describes the test input. It used 200 distinct groups ten simulated seconds apart, 62 fictional instrument records per group and two lookups of each group. The production cache holds real contract metadata. Neither the test nor this eviction change generates a price, position, fill or order.

| Same exercise | Before | Deployed logic |
|---|---:|---:|
| Retained groups | 200 | 6 |
| Traced retained Python bytes | 3,859,790 | 106,244 |
| Catalog loads | 200 | 200 |

That freed about **3.58 MiB (97.25%)** of traced allocations in this stress case. Six is a consequence of the test timing. Faster changes can keep more groups. Releasing objects need not immediately lower operating system memory usage.

### AI startup

[The adapter](../../frontend-next/lib/server/assistant/pi.ts) loads the Pi SDK model registry through its narrower export. The [earlier isolated import test](2026-12-23-memory-and-pi-bolt.md) measured median incremental RSS of 13.66 → 7.30 MiB and setup time of 75.44 → 28.79 ms. Those figures cover an import in a fresh Node process.

For the built app comparison, seven alternating pairs started the previous and deployed Next images with external networking disabled and throwaway credentials. Each process rejected an invalid request, accepted an internal status request, confirmed both chat and Jev registration and handled ten further status requests. All 14 processes passed. The table reports medians across fresh processes.

| Built Next server | Previous | Deployed |
|---|---:|---:|
| First authorized status request including response read | 130.79 ms | 73.42 ms |
| RSS before authorized request | 143.72 MiB | 143.11 MiB |
| RSS after 11 authorized requests | 154.34 MiB | 150.13 MiB |

The first check was **44% faster**. The observed post-check process difference was about **4.2 MiB**. The memory ranges overlap (152.68–157.10 and 149.68–153.70 MiB). No model inference took place. Do not add the import and server figures together. The existing SDK serves this workload directly. The [Pi-Bolt review](2026-12-23-memory-and-pi-bolt.md#pi-bolt-decision) found no evidence that adding a coding CLI would improve it.

## Where a small Go migration could help

[The Python aggregator](../../backend/broker_api/market/candle_aggregator.py) updates eight timeframes for ordinary subscribed instruments. The replay compared its current path with one non-transactional Redis pipeline per tick, then repeated both designs in a small Go prototype. Each trial sent 20,400 SET, 400 DEL and 400 PUBLISH commands. Pipelining reduced client waits from 21,200 to 2,500 (88.2%) while keeping the same command count.

| Variant | Seconds for 2,500 ticks | Ticks/s | Client CPU s per 1,000 | Median tick ms | p99 tick ms | Speed vs baseline |
|---|---:|---:|---:|---:|---:|---:|
| Python sequential | 5.356 | 467 | 1.852 | 1.924 | 6.474 | 1.00× |
| Python batched | 2.118 | 1,180 | 0.788 | 0.782 | 1.846 | 2.53× |
| Go sequential | 1.721 | 1,452 | 0.461 | 0.624 | 2.143 | 3.11× |
| Go batched | 0.339 | 7,378 | 0.098 | 0.122 | 0.304 | 15.81× |

Relative to sequential Python, batching in Python cut client CPU by 57.5%. Batched Go cut it by 94.7%. Against **batched Python**, batched Go ran 6.25× as fast and used 87.5% less client CPU. At a hypothetical steady 100 eligible ticks/s, linear extrapolation gives about 18.5%, 7.9% and 1.0% of a core for sequential Python, batched Python and batched Go respectively. This excludes Redis CPU and all other app work. At zero eligible ticks/s the projected saving is zero. Option quote subscriptions are separate from this candle workload.

**Method.** The main run used the deployed Python image with uvloop and a static Go prototype. The client and a disposable Redis 7 each had a one-CPU limit and shared isolated loopback. The input contained 50 fictional tokens at 50 timestamps three seconds apart, starting at 09:28:30 IST, with price changes, a volume reset and bucket rollovers. Each variant ran one warm-up and five measured trials in shuffled order. Figures are medians of trial statistics. Throughput uses the median elapsed time. The measured loop begins after loading input and ends after Redis replies. Production services received no benchmark traffic.

**Checks and limits.** All six comparisons agreed on 750 decoded final Redis keys per variant and passed expiry checks. All 20 timed trials had the expected command counts and 400 completed buckets. This covers a narrow success path. It does not establish publication order or payload equivalence for subscribers, byte equality, day rollover, late or duplicate ticks, disconnects, persistence, capture or recovery. These are candle-loop timings. Order latency, whole-service RAM savings from Go and end-to-end strategy speed remain unmeasured.

A second environment using the host Python and a published loopback Redis port also favored batching. Its median trial times were 6.777, 1.773, 4.070 and 0.694 seconds respectively. The middle two changed rank. This is why a language change alone is a poor basis for a production estimate.

## Recommended order

1. Sample a full market session including open and close. Pair app memory and CPU with counts of candle subscriptions, option windows, queue depth, database waits and protection observation gaps. Compare equivalent workloads before and after a warm-up. Prioritize the Python app and database because they dominate the footprint.
2. If candle writes become material, test batching in Python first. Preserve per-token ordering and TTLs. Inject partial Redis failures and disconnects, check actual subscriber output and compare late ticks, minute boundaries, persistence and capture with the existing path.
3. If batching still leaves a measured bottleneck, trial only candle construction inside the existing Go market runtime. Compare every bucket and publication against Python in isolation before switching writers. Include runtime RSS, Redis CPU, event-loop lag and protection timing in the decision. Keep order authority, accounting and protective exits in place. No new service is needed for the experiment.

## Follow-up · target below 1 GB for all nine containers

The [9 December inventory](../plans/2026-12-09-next-round.md#e-memory-and-speed-and-what-to-move-to-go) estimated 1.06 GB. The [12 December plan](../plans/2026-12-12-production-ready-plan.md) described a sub-1 GB stack. The exact scope of the remembered 800 MB measurement is unknown.

From 11:18:20 through 11:19:45 IST, 18 read-only snapshots at five-second intervals gave these medians. The earlier sample in this report covered a different time window.

| What counted | MiB |
|---|---:|
| All nine containers, Docker convention | **1,559** |
| Eight containers outside PostgreSQL | 766 |
| PostgreSQL | 793 |
| Active file pages within PostgreSQL | 657 |
| All nine after subtracting only those pages, illustrative | 902 |
| Anonymous, shared and kernel memory combined across nine services | 854 |
| Additional swap in use across nine services | 13 |

On this cgroup v2 host [Docker subtracts inactive file pages](https://docs.docker.com/reference/cli/docker/container/stats/) from current memory, so active pages still count. The [kernel memory counters](https://docs.kernel.org/admin-guide/cgroup-v2.html#memory) describe page categories. Active file pages have a real cost. The 902 MiB figure assumes every active PostgreSQL file page could be dropped without affecting the workload. It is an accounting illustration only. The later 11:23:10 sample had 545 MiB in that category. Shared buffers were already configured at 48 MiB. No cache was flushed and no service limits were applied.

**Budget.** Using the stricter decimal GB gives 953.7 MiB. At the measured median outside PostgreSQL, only about 188 MiB remains for the entire database including cache and any simultaneous bursts elsewhere. That leaves about 52 MiB beyond the measured non-active-file portion of PostgreSQL. Reducing application allocations and data touched per query matters more than imposing a kill threshold. The production API varied from 363 to 571 MiB in earlier checkpoints spanning multiple releases. Do not assume a quiet sample represents peak demand.

**Local change.** Three alternating pairs of isolated API processes used the deployed image with and without the checklist import change. After importing the app and prewarming the existing options kernels, median process RSS was 340 → 312 MiB and anonymous memory 228 → 203 MiB. The full server lifespan, database and feeds were excluded. The first checklist or worker request requiring pandas can spend the savings again. Moving the import also shifts its initialization time to first use. Replacing the SDK with the alert functions changed 41 of 1,000 synthetic checklists at numerical boundaries, so that alternative was discarded. The deferred SDK import matched all 1,000.

**Acceptance.** Measure the complete nine-container total through a market open, option monitoring, the first report, concurrent strategy launches, daily data refresh and backup. Track swap, memory pressure, DB query latency and protection gaps together. Test lower memory budgets against an isolated representative workload before changing production. A hard cap risks losing the database or protection process. A [soft pressure limit](https://docs.kernel.org/admin-guide/cgroup-v2.html#memory) can still stall a query. Neither is a substitute for verifying the workload.

## Opus review and implementation · 11:40 IST

**The complete stack remains over the requested 1 GB.** At 11:40:32 the nine production containers used 1,414.88 MiB under Docker accounting, about 461 MiB above 1,000,000,000 bytes. No production settings or code were switched for these experiments. The earlier Pi Opus 5.6 High session reviewed selected source again with tools disabled. Local benchmarks used generated records. The temporary PostgreSQL server was removed.

### Why PostgreSQL looks larger

The 11:40 sample split into 766.04 MiB outside PostgreSQL and 648.84 MiB inside. Of the database figure, 515.17 MiB was active file pages. That component alone fell from a median 657.14 MiB around 11:19 without restarting PostgreSQL or clearing pages. The rest of the database footprint was about 134 MiB. The 48 MiB shared buffer setting covers just one part of that. [Docker counts active file pages on this host](https://docs.docker.com/reference/cli/docker/container/stats/). A cold read of a database file and a later cache hit can therefore leave very different memory and latency measurements.

The database occupied 1,204 MB on disk. Large relations, including indexes, were catalog staging (266 MB), catalog records (206 MB), daily and intraday history (167 MB), journal position observations (146 MB) and fundamentals (127 MB). These sizes identify potential sources of cache demand. They cannot assign resident pages to individual tables. A backup or a full scan can also read many pages. There was no comparable per-table memory capture from the earlier 800 MB period.

A concrete change since 16 December is the [position observation trigger](../../backend/schema.sql). [Practice marks](../../backend/paper_runtime/service.py) update the current position. An insert or update of a Practice position also records its time, quantity and mark in the journal. From 11:28:23 to 11:30:24 the statistics counters increased by 1,867 Practice position updates and 1,867 journal observation inserts. The journal relation had about 743,000 live rows by 11:37. There was no full scan of it in that two-minute period. The cumulative figures showed 7,332 sequential scans and 1.66 billion rows read sequentially since statistics collection began. Statistics are shared by all queries, so attribution of every scan to a single endpoint would be speculative.

### Local changes, prior to release

| File | Measurement and guardrail |
|---|---|
| [Journal query](../../backend/journaling/repositories/strategy_trades.py) | Walk the existing primary key by instrument and product, then seek each latest observation at or before the requested time. Keep account and execution mode in every probe. Reuse local fill dictionaries after allocation. Preserve historical rows, including zero quantity and missing marks. |
| [Instrument publication](../../backend/broker_api/instruments/catalog.py) | Generate SQL values one page at a time. For 50,000 normalized fictional contracts, extra traced peak during staging fell from 22.89 to 0.15 MiB. Peak process RSS without tracing fell from 204.2 to 185.6 MiB. Median serialization time was 537 → 503 ms over three runs each. The staged tuple digests matched. This test simulates the 100-row driver pages and excludes the server write. |
| [Go store](../../market-runtime/internal/instruments/store.go) | Share the qualified key's symbol bytes and reuse identical names. For 100,000 fictional contracts, median retained heap fell from 37.81 to 34.02 MiB. Twelve paired runs checked every token and symbol. Median catalog load time changed from 231.4 to 234.9 ms with overlapping ranges. A small load-time cost is possible. |
| [NIFTY report](../../backend/assistant/nifty_report.py) | Earlier local change defers the SDK import. The isolated 28 MiB startup difference can disappear after a report. |

The journal comparison used 400,000 observations over 20 instrument/product pairs, with an identical result set for each cutoff. Times are medians of five PostgreSQL 16 EXPLAIN ANALYZE runs. PostgreSQL shared buffer accesses count hits plus reads. They do not measure unique memory saved.

| Cutoff | Original ms | Changed ms | Original → changed shared blocks accessed |
|---|---:|---:|---:|
| Latest | 869.645 | 1.273 | 4,124 → 175 |
| One minute into the series | 26.540 | 1.004 | 4,272 → 175 |
| Before the first row | 21.553 | 0.764 | 4,272 → 167 |

The latest lookup also avoided 2,116 temporary blocks written. The speedup depends on the number of observations per position. A wide universe with little history per key may benefit less. The change preserves the original snapshots and uses no extra index or migration.

### Database memory versus latency

PostgreSQL 16 ran on the disposable port 15433 with the same 48 MiB shared buffers, 50 connections maximum and 4 MiB work memory. The exercise mixed the changed journal lookup, committed inserts, 32 random indexed lookups per request and full reads of a 232 MB synthetic catalog. Each budget ran two passes. The table gives the second pass medians from 480 operations of each short type and six scans. The run order was uncapped, 176, 320, 512, 256 and 288 MiB. The container was reused between runs, so cache order is a limitation.

| Scratch DB limit | Docker MiB | Journal ms | Insert ms | 32 lookups ms | Scan ms |
|---|---:|---:|---:|---:|---:|
| Uncapped | 341.8 | 2.033 | 2.645 | 0.766 | 201.7 |
| 176 MiB | 95.4 | 2.358 | 2.665 | 3.635 | 632.1 |
| 256 MiB | 167.3 | 2.210 | 2.668 | 1.956 | 577.2 |
| 288 MiB | 235.1 | 2.164 | 2.694 | 0.988 | 349.4 |
| 320 MiB | 288.1 | 2.071 | 2.627 | 0.784 | 202.0 |
| 512 MiB | 289.3 | 2.137 | 2.687 | 0.816 | 206.7 |

At 766 MiB outside PostgreSQL, a decimal GB leaves about 188 MiB for the database. Even combining that production figure with the 320 MiB experiment's **observed** 288 MiB leaves about 100 MiB to save, before allowing for bursts. That is a planning estimate across two environments. A real 1,204 MB database may need more. The 176 MiB budget materially slowed reads. No production cap, cache flush, data deletion, change in recording frequency, or change to trading permissions was made.

**Next decision.** Retain the uncapped database. Measure the tested code after an approved release at matching uptime and load. Profile Python allocations through option startup, a report, a scheduled worker and the daily refresh. The post-release test must include each component, simultaneous peaks, protection gaps, query latency and swap. Do not claim a 1 GB deployment from a process-only or a cache-adjusted number.

## Python backend follow-up · 23 December, 11:54 IST

Resumed the same Opus 5.6 High review session. Tested two changes locally against PostgreSQL 16. Both reduce peak memory during specific jobs. A fresh process ran each case. The figures cannot be added together or subtracted from the running server's steady memory use.

| Synthetic task | Before, peak process RSS | After, peak process RSS | Wall time before → after |
|---|---:|---:|---:|
| Backfill all 75,000 contracts | 400.8 MiB | 112.4 MiB | 28.51 → 27.63 s |
| Backfill only 15,000 missing rows out of 75,000 | 165.0 MiB | 112.1 MiB | 5.79 → 5.90 s |
| Fetch option marks for 40 runs with 4,500 observations each | 226.8 MiB | 115.9 MiB | 1,219 → 12.5 ms |

**Instrument backfill.** One timed run per variant. The [backfill](../../backend/broker_api/broker_api.py) selects the required columns in token order and advances past the last token. Flushing every 1,000 rows prevents pending objects from accumulating. A single commit preserves atomicity. Result counts and ordered digests matched. Injecting an exception after the first flush exposed a cursor problem in a discarded streaming version. The final paged implementation passed rollback and retry with 2,501 rows, including an unresolved row.

**P&L.** Median of three fresh runs per variant, measuring only the [protection evidence read](../../backend/journaling/strategy_journal.py). This fixture uses timestamps five seconds apart, with every fifth MTM missing. The summary returned 40 rows instead of 180,000. Each selected value and timestamp matched the latest priced row from full replay. The [P&L callers](../../backend/journaling/strategy_pnl.py) can skip marks for closed episodes, whose P&L comes from fills. The Ideas overview uses the summary path. Detailed trade views keep full paths for drawdown, gain and index movement. The new tests cover pre-entry, exact boundary, future and index-only observations, including agreement with full replay at five cutoffs.

**Why the recording policy matters.** Current balances, historical position observations and option protection observations serve different uses. Ordinary day-end P&L requires a trustworthy last mark through the prior day's cutoff. Open status also depends on actual signed quantity and timing relative to fills. A full record of every price update goes beyond those two needs. It supports exact arbitrary historical cutoffs and preserves when the price was observed. The separate protection path supplies intratrade drawdown and index movement. Changing that path could hide short-lived losses.

## Practice minute recording · release 95141b3462ee

The owner chose one final observed price per active minute for unchanged Practice positions. The current row still receives each update. The [trigger](../../backend/alembic/versions/20261223_paper_minute_marks.py) copies that row to history when the next minute arrives, before a position change, or on removal. At session end the newest price can remain in the current row until the next update. The journal reads both sources. Opening, size, cost and flat transitions are recorded immediately. No historical rows were compacted.

On isolated PostgreSQL, 3,600 consecutive one-second price updates produced 60 archived marks plus entry and close. That is 98.3% fewer price-only records for this workload. Within a minute, a historical request may show an earlier price with its original timestamp. There is no change to protection observations, live reconciliation or fill history.

Before the switch the nine containers used 1,155 MiB at 12:05 IST, including 268 MiB of PostgreSQL active file pages. A single sample is sensitive to other host activity. The next measurement covers 08:10 through 16:05 IST on 24 December, once per minute. Record whole-stack median, p95 and sampled maximum, individual services, PostgreSQL active file pages and swap. Leave PostgreSQL uncapped.

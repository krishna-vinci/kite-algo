# Handoff to Astra: everything the orchestrator (Claude) knows, 17 Dec 2026

Purpose: Astra owns the next phase end to end: brainstorm, grill itself (with sub-agents), ask the owner only important
questions, and write the complete plan in documents/plans/2026-12-17-autonomous-master-plan.md §4 (progress in §5).
After the plan is ready the owner returns to Claude for frontend work and releases. Read this file fully first.

## 1. Owner and working rules
- Owner: Krishna Teja (IST). Wants short, plain answers; recommend, don't survey. Uses Telugu/English.
- Single Zerodha account XJJ446. App is in development: restart/deploy any time, BUT every new real-money order/test needs
  the owner's OK (small 1-lot OTM option tests were authorized on 15-17 Dec).
- Never touch .env*, ~/.kite-admin-pass, ~/.kite-paper.cookies (read the cookie only via curl -b), examples/*/evidence/.
  Prod DB `docker exec kite-postgres psql -U postgres -d postgres` = SELECT only (owner-approved exceptions: the 16 Dec run-C
  fill correction, the 17 Dec strategy-ideas backfill/merge/archive through the app's own APIs).
- PG tests only on 127.0.0.1:15433. Targeted tests per AGENTS.md; full suite once per release.
- Commits: `git -c commit.gpgsign=false`, NO AI attribution lines. Never stage .claude/, AGENTS.md, AGENT_MEMORY.md,
  documents/hosted-strategies-architecture-r1.md (owner's uncommitted edits). Push only when the owner says.
- Delegation (owner): DeepSeek (`fastgo`, opencode-go deepseek-v4.1-flash = the 1214 model) for reading/insights and small
  scoped work; Codex (sol62 / astra) for complex backend, used precisely (GPT quota hit until 19 Dec 19:17 IST for sol62;
  astra63 still answered on 17 Dec); frontend by Claude or Sonnet (GitHub Sonnet 5.5 via `pi -p --model
  github-copilot/claude-sonnet-5.5`, run as a tracked foreground/background job, not detached; it can exit silently).
  Verify every agent's diff and rerun tests before merge. Agents drift if briefs are vague: give file:line, scope,
  acceptance, exact test commands, "never read ~/.codex or ~/.local/state".
- Dispatch: `.claude/skills/codex-orchestrate/dispatch.sh worktree <id>` / `run [--read-only] <id> <alias> <dir> <brief>` /
  `resume <id> <dir> <brief>` / `ask <id> <alias> <prompt>`; reports in ~/.local/state/codex-orchestrate/kite-algo/<id>/last.md
  (sometimes empty: read events.jsonl agent_message, or resume asking for the report). Runs now pass approval_policy=never.

## 2. System as of 17 Dec 15:45 IST (development abe1afa, pushed to origin)
- Stack: FastAPI finance-app (kite-app), strategy-runner (hosted supervisor), Go market-runtime (Kite WS, ticks, candles,
  options), Next.js frontend-next, Postgres, Redis. compose: compose.yml + compose.worker.yml + compose.supervisor.yml +
  compose.backup.yml. Release: tag `rollback-<date>` images, build, `up -d --no-deps finance-app` (runs migrations), wait
  healthy, then strategy-runner + frontend-next; re-login `python3 ~/.kite-login.py`; readiness GET /api/platform/readiness.
- Strategy -> Setup -> Run (live 17 Dec): strategy_ideas table + strategies.idea_id; ideas: Bull Call Spread (11 setups),
  Iron Condor (7), NIFTY Trend (6, live+practice); 10 test ideas archived. APIs in documents/plans/api/strategy-ideas.md,
  strategies-v2.md, journal-v3.md. Builder launch: Strategy -> Setup (reuse via setup-match) -> Review.
- One-off builder trades: no daily schedule any more; server-side near-expiry close (staged, reason "expiry") (de9d851).
- Protection (server, independent of strategy process): index stop, premium stop %, target, trailing, max-loss cap, time
  exit, neutral range, staged exits (shorts first, hedges after proof), one-click owner exit (94ff86d), kill switch,
  optional backup ATO (per short at 3x premium today; see ATO rules in the master plan §0).
- Journal v3: one trade per run, shared per-trade P&L (backend/journaling/strategy_pnl.py), per-strategy performance,
  analytics group=strategy/template/idea, audited fill reassignment API, daily review job.
- Readiness: broker probe 60 s, ingest, ticks, unknown outcomes, backups, heartbeats, stuck work, calendar (2027 NSE
  calendar not yet published: warning, auto-imports nightly).
- Kite token: auto recovery mid-session (1c26b8c); daily TOTP login 08:00.
- Watchdog: systemd user timer every 60 s (scripts/ops/watchdog.sh) -> ntfy https://ntfy.krishna.quest/kite-algo for
  container down/unhealthy and red readiness in NSE hours. App's own owner alerts also go to ntfy.
- Tests: full backend 4900 passed / 0 failed (974090a); frontend vitest all green; phase-2a MIS 39/39.

## 3. Real-money evidence (documents/research/live-test-evidence-2026-12-15/16.jsonl, 17 Dec appended)
- 15 Dec: owner exit, index stop (926 ms), kill switch, time exit, premium stop after app restart.
- 16 Dec: premium target, trailing (best 27.4%, give-back 3%), max-loss cap, owner exit of iron condor, Kite token expiry
  drill, rollback drill (41 s back / 37 s forward), 60 s network drop (no duplicate, protection continuous).
- 17 Dec: one-click owner exit: short bought back 0.7 s after click, hedge sold automatically 1.6 s later, 0 duplicates.
- CNC: nifty-trend-live real BUY/SELL NIFTYBEES 8-10 Dec, holding 6 (documents/research/cnc-readiness-2026-12-16.md).

## 4. Bugs found live and fixed (lessons for the plan)
- Duplicate close: staged exit retried before the first fill reached run trades; another run's lot of the same contract let
  it through (26aafaa fill fence). Lesson: two strategies on the same contract are dangerous; reconcile before retry.
- Second entry leg waited 35-50 s (LTP outside frozen 0.5% band); fixed with hedge-credited band, no resting entry LIMITs
  (bafae1a, 4069bb9). Lesson: never re-price immediate legs against a minutes-old frozen price.
- Supervisor launched queued jobs only when a running job ended (bafae1a: rediscovery while busy).
- Owner exit needed a second request for hedges (1m43s gap) -> one click (94ff86d); a stalled owner exit must not block
  protection.
- Strategies page showed false errors/holdings for flat runs (e614ff5); journal was per leg not per run (journal v3).
- Test suite: global fake psycopg2/kiteconnect stubs leaked into later tests (974090a).
- Ops gotchas: Docker DOCKER-USER iptables rules are bypassed by tailscale's forward chain -> use the container netns
  (nsenter) for network-drop tests; a second Kite headless login returns the SAME daily token (use invalidate to test
  expiry); zsh does not word-split $VARS holding flags; the rtk wrapper rewrites grep/diff output (use `command grep`).
- ATO danger (owner): per-leg ATO on a short straddle can leave one naked leg; an ATO basket fires all legs with no
  documented order/rejection behaviour. Rules in master plan §0.

## 5. Open items and known gaps (input to the plan)
- Always-on code strategies: session jobs can already make many decisions (SessionContext.next_evaluation_id), but no
  durable evaluation sequence/state across restarts, no restart policy, no streaming SDK API, no heartbeat alert, CPU
  RLIMIT 1 h per child, supervisor concurrency 3, one runner container. Draft: documents/plans/2026-12-17-always-on-strategies.md.
- Event triggers: alerts notify only; no alert -> proposal link. Webhooks deferred (owner does not use TradingView/Chartink).
- Risk: daily loss = realized for strategy admission, MTM for account; needs one policy (round-2 Q2). Limits per setup /
  account / trading vs investing budgets pending owner numbers (Astra proposed a ₹1L pilot table in §3b).
- Backup ATO: optional, per short, arms after full entry; cancel result discarded in staged-exit callback
  (backup_stop.py:316-348, protection_runtime.py:1943-1944, staged_exit.py:1605-1606) -> race to fix.
- Investing: CNC sell needs eDIS/TPIN readiness; no AMO path; partial fill blocks until repair.
- Security: market-runtime and /ws have no auth; Postgres/Redis default creds on host ports; MCP token optional.
- Single host risk (Debian-home): Uptime Kuma (.228) external check recommended.
- Backtest/replay with the same strategy code: missing. Code editor is basic. World markets page: mock only.
- Approve-from-phone (ntfy action buttons) suggested for approval-based setups.
- Tomorrow-type proof still pending: one approval-based CNC run (approve within 120 s) and ~₹5k size.
- Sonnet noted LIVE_MIS_EXIT_SIZE_CHANGED (mis_squareoff.py:177) may be unreachable after the Kite-positions pre-check.

## 6. Documents to read (in this order)
1. documents/plans/2026-12-17-autonomous-master-plan.md (§0 decisions incl. ATO rules, §2 DeepSeek OpenAlgo report,
   §3 Astra round-2 review, §3b open questions)
2. documents/kite-algo-platform-reference.md (architecture, capability matrix §11, gaps §12)
3. documents/plans/2026-12-17-always-on-strategies.md
4. documents/plans/2026-12-16-strategy-setup-run-design.md + 2026-12-17-strategy-setup-run-mock.html
5. documents/research/{journal-audit,cnc-readiness,strategy-setup-run-map}-2026-12-16.md, openalgo-gap-report-2026-12-17.md
6. AGENT_MEMORY.md (log) and AGENTS.md (rules)

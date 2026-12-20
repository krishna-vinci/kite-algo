# Kite-algo in-app assistant

20 December 2026 · Implementation plan · [Master §4.14 and §5.27](2026-12-17-autonomous-master-plan.md)

**Owner decisions.** Embed the Pi AI SDK in Kite-algo. Use DeepSeek for questions and Jev for headline classification through Pi. This supersedes the earlier DeepSeek-only direction. Use Newsy's direct API with the existing authorized credential, and Hindsight for learning preferences. Start with breadth, stock news and scheduled events. The development agent adds capabilities in code. The trader describes work in plain language.

**Recommended first release.** One conversation beside Market. Ask a factual question, inspect the evidence, refine the question and optionally follow the answer. Scheduled checks and memory ship separately after that conversation works. No trading tools, portfolio export, pattern discovery, persona picker or user-written agent code.

**Deployment.** See the [20 December release and remaining checks](../operations/2026-12-20-assistant-rollout.md). [§6](#6-local-implementation-and-release-evidence) records the earlier local build. Checkboxes distinguish verified steps from broader release gates. The original trader walkthrough below is a target. Some examples still need additional data or filters.

## 1. Where chat lives

Desktop sketch, using illustrative data

```text
 Market       | Index strip               Feed · Trading · Safety · Time
 Strategies   |-------------------------------------------------------------
 Portfolio    | NIFTY 50   5m   [Ask] | Movers  | Assistant   History  ×
 Alerts       |                       |         | [NIFTY 50 ×]   10:12 IST
 Ask          |                       |         | Is the rise broad?
              |       Chart           |         | 32 up · 15 down · 1 flat
 Options      |                       |         | 48/50 priced · 2 missing
 Journal      |-----------------------+---------| [See constituents]
              | Sigma   Options   Global   Events| [Follow…]
 Safety       |                                 | Ask a follow-up…    Send
 Settings     |-------------------------------------------------------------
              | Existing bottom deck
```

- **Desktop** — Put an Ask button immediately below Alerts in the rail, including its collapsed state. Open a 360–400 px right column in the signed-in shell, below the top bar and above the deck. Keep the current page mounted. Start closed. No floating bubble, extra dashboard feed or permanent empty panel.
- **Market** — Give each chart a small contextual Ask button beside its label. A selected mover opens “Ask about INFY”. In paired view the clicked chart determines the index. A straddle reference never implies owned contracts. The first version can discuss the underlying, with the scope visible. No chart image, pixels or indicators sent to the model.
- **Small screens** — Use that same chart action and an Assistant entry in More. Preserve the four primary tabs. When the remaining page cannot fit, show the same conversation as a full-height view inside the shell. Back or Close restores the exact chart, selected stock, interval, scroll and focus. Keep the top status and safety navigation reachable. Avoid a second chat route or duplicate history in v1.
- **Continuity** — Keep the thread while navigating. Each sent question records the visible scope and observation time. Switch charts mid-conversation and offer “Use BANKNIFTY” without silently changing the subject. The rail resumes the thread. An explicit chart action selects a new scope for the next message. New chat clears it. Never infer positions from a portfolio or strategy page.
- **Trading takes priority** — Collapse chat when a run drawer or critical confirmation opens. Never cover exit controls. Escape closes the active layer once. Suppress chart shortcuts while composing. The standalone charts popout stays unchanged. Clear client state on logout, expiry or owner change.

**Why this fits the repo.** [Signed-in layout](../../frontend-next/app/(app)/layout.tsx) already separates the popout and shares a market data provider. [AppShell](../../frontend-next/components/app-shell.tsx) owns the rail, deck and drawer. [Navigation](../../frontend-next/lib/navigation.ts) already reserves the four phone slots. [MarketPage](../../frontend-next/features/market/components/market-page.tsx) holds focused stock in component state, while [useMarketView](../../frontend-next/features/market/hooks/use-market-view.ts) holds index and interval in the URL. Pass those values explicitly. [useLayoutMode](../../frontend-next/features/market/hooks/use-layout-mode.ts) uses viewport widths of 1024 and 1600 px. Measure available content width when docked so the middle layout can take over before the chart gets squeezed. Preserve current behaviour when closed.

## 2. Walk through a trading day

All examples are synthetic. The answers should be short enough to read without leaving the chart.

| What Krishna asks | What he gets | What would make the answer wrong |
|---|---|---|
| “Is this NIFTY rise broad?” | “32 of 48 priced constituents are up from the previous close. 15 down, 1 flat, 2 missing. 10:12 IST.” Open the constituent rows behind the count. | Counting missing quotes as flat, using a short chart interval as the baseline or claiming the index rose without an index observation. |
| “What changed for INFY since I checked?” | New, deduplicated items for the selected company since the last successful check. Show publisher, publication time and original link. On first use, show the explicit lookback. | Inferring why the price moved, mixing in unrelated tickers or calling an empty feed proof of no news. |
| “Only notify me when results are out. Ignore board meeting notices.” | Preview the actual inclusion and exclusion using sample headlines. Show the symbol, check cadence, delivery destination, coverage and next check. Offer Save, Edit or Cancel. | Enabling a watch from a model response, treating a meeting as results or quietly changing all future watches. |
| “What’s scheduled in India before close?” | Exact upcoming economic events in IST. Date-only events appear separately with “Time unavailable”. On a closed day show the next relevant session explicitly. | Claiming a corporate earnings calendar, inventing a time or using a fixed close across segments. |
| “What changed since this morning?” | Compare two saved observations for the same universe and baseline. Show only differences with timestamps. With no comparable snapshot, say so. | Reconstructing prices or earlier coverage from chat memory. |

**Watch example.** “During the session, tell me once when fewer than 15 NIFTY 50 stocks are advancing.” Preview the threshold, exchange session, coverage requirement, sampling interval and once-per-session rule. Require complete, fresh coverage for this absolute threshold. Show an insufficient-data state on gaps. On recovery evaluate the next valid observation and identify any gap. Never claim a crossing that was not observed. A notification opens its original evidence in the same thread, with a separate Refresh action for current data.

## 3. Application boundary

```text
Signed-in web app → /api/assistant/* → FastAPI owner, data and policy
                                      ├─ market reads · Newsy GET · saved observations
                                      ├─ validated question → server-only Pi AI SDK → DeepSeek / Jev
                                      └─ approved follows → checks → in-app Alerts
                                          approved preferences ↔ scoped Hindsight memory
```

**One general assistant and one watcher.** News and focused research are skills the assistant invokes on demand. The watcher executes confirmed rules in code even with the browser closed. No model listening to ticks, no agent per symbol and no chain of autonomous model conversations. If a question needs clarification, ask one concrete question. If a request exceeds the supported skills, explain the missing capability.

**Runtime choice.** Reuse the existing Next.js server process for a small stateless Pi adapter. FastAPI remains the only public assistant API and owner of data, permissions and schedules. [Next rewrites](../../frontend-next/next.config.ts) already forward `/api/*` to FastAPI. Use an authenticated server-to-server POST outside that prefix, e.g. `/internal/assistant/infer`. [Compose](../../compose.yml) publishes the frontend port, so a private-looking pathname alone provides no protection. Require a dedicated service credential on every invocation, reject browser cookies alone, deny ingress at the proxy where available and test the direct port. No arbitrary endpoint, provider, model, tool or credentials accepted in a request. No new daemon or dependency on Next for app startup, market reads, watches or execution.

- The [frontend image](../../frontend-next/Dockerfile) now targets Node 22.19.0 in both stages. The local production build passed on this Node version. Qualification in the actual deployment image is outstanding.
- Import `@earendil-works/pi-ai` only in server code. The allowlist is `opencode-go/deepseek-v4.1-flash` for bounded interpretation and `opencode-go/jev-1.14` for title classification. The first receives a thread UUID as its routing ID. The second sees public headline text alone. Neither receives execution tools. No automatic provider or model fallback.
- Keep the existing [local brief](2026-12-20-pi-market-brief.md) as reference fixtures while migrating. Port the useful validation and examples once, then retire the duplicate product path. Never run its CLI, Jev classifier, project extensions or local state files in the application.

**Request contract.** FastAPI uses the existing [app user](../../backend/app/auth.py) and server-derived owner, never a caller-supplied owner or worker credential. Check ownership on every read and mutation. Enforce the app's origin protections for writes. UI sends a message ID, thread ID, text and visible scope. Resolve symbols and time windows server-side. Cap input, history, output and simultaneous calls. Repeated message IDs return the recorded result. Keep a cancelled or failed turn distinct from a completed one.

1. Resolve explicit prompts directly. For free text, allow DeepSeek to propose a typed skill and arguments. Validate against a short schema and tool allowlist. At most one interpretation and one optional synthesis per turn. No open-ended loops.
2. Fetch facts on the backend. Render numbers, dates, freshness, links and watch previews from those records. Any generated explanation must refer to known evidence IDs. Reject unsupported numbers, symbols, links or conclusions. Fall back to the factual card if validation or inference fails. Show progress and allow cancellation without streaming unverified claims.
3. Default outbound scope is the question, necessary public symbols, bounded public evidence and explicitly approved preferences. Show the destination before first use. Do not automatically attach balances, positions, strategy code, account IDs, raw transcripts, cookies, keys or page contents. Treat headlines as untrusted data. No arbitrary URL fetch, shell, SQL, broker or order actions. Keep prompts and secrets out of routine logs.

## 4. Implementation order and acceptance

Owners below describe development work only. Codex integrates and reviews each stage. Claude owns frontend implementation. DeepSeek can prepare fixtures and bounded checks. The application uses only DeepSeek and Jev.

### A. Prove one in-app conversation first

- [x] **Codex** — Add a server-only adapter in `frontend-next/lib/server/assistant/` and protected route under `frontend-next/app/internal/assistant/infer/`. Prove the Node build, two-model allowlist, timeout, disabled state and direct-port rejection. Include no key in the client bundle.
- [x] **Codex** — Add `backend/assistant/` and `backend/assistant/router.py`. Implement a signed-in turn and read-only NIFTY breadth skill. Return an evidence card with numerator, denominator, missing, timestamp, baseline, source and freshness. Retain the latest 40 completed turns per owner. Provide a deterministic action when inference is unavailable.
- [x] **Claude** — Build one conversation component under `frontend-next/features/assistant/`. Wire it into the shell, rail, phone More and chart header. Include source detail, clear scope, cancel, retry, empty, unavailable and stale states. No fake responses in the shipped UI.
- [ ] **Gate** — On a clean self-host install without Pi CLI or a home directory mount, open Market, ask in natural language, inspect evidence, ask a follow-up, resize, close and return. Verify one real authorized DeepSeek exchange before calling the integration working. A mock, a local terminal demo or a package import cannot pass this gate.

### B. Add stock news, events and continuity

- [x] **Codex** — Read [movers](../../backend/market/movers.py), [calendar](../../backend/market/calendar.py) and [source envelope](../../backend/market/envelope.py) through existing services. Distinguish stored fallback prices from verified live quotes. If per-stock freshness is unknown, label it and suppress freshness-dependent rules. [Workflow breadth](../../backend/workflows/breadth.py) counts triggers and is unsuitable for constituent counts.
- [ ] **Codex + DeepSeek fixtures** — Implement bounded Newsy GET `/api/external/articles` with the authorized Telugu Channel secret supplied read-only to FastAPI alone. Verify the exact file is readable in the deployed environment. A host symlink alone is insufficient. Match known names and tickers locally, deduplicate updates, preserve original article IDs and links, and distinguish publication from retrieval time. No Newsy MCP dependency. The earlier empty Finance sample leaves real stock coverage unproven.
- [ ] **Codex + Claude** — Add owner-scoped threads, turns and evidence snapshots through the repo's database migration path. Support History, New chat, remove history and return to source. Define retention visibly. Save the last successful check per scope so failed or partial fetches cannot advance the verified baseline. Store timestamps in UTC, display IST.
- [ ] **Gate** — Show a real relevant stock item and an unrelated near match, duplicate headlines, a meeting versus results, exact versus date-only events, and unavailable sources. Inspect the links. With inadequate coverage show “Coverage limited” and keep any dependent automatic watch disabled.

### C. Make “follow this” dependable

- [ ] **Codex** — Compile a proposed follow into a typed rule with scope, conditions, session, frequency, expiry, destination and examples. Only an explicit owner confirmation of that exact version can save or activate it. Validate again on the server. Do not let model tools invoke confirmation endpoints.
- [ ] **Claude** — Preview inline with one positive and one excluded example. Manage active, paused and degraded watches in existing Alerts with last check, next check, last delivery, edit, pause and remove. Use the chat thread for context. Avoid a second alert dashboard.
- [ ] **Codex** — Run due checks using existing background worker infrastructure, isolated from order and protection tasks. Reuse [alert transition semantics](../../backend/alerts/engine.py) and the [notification outbox](../../backend/notifications/worker.py) where compatible. Use a durable observation cursor, unique event key and atomic enqueue. Recheck current rule version and pause state before dispatch. Expire stale alerts after downtime. Show uncertain delivery separately. External delivery retries can duplicate a notification.
- [ ] **Gate** — With browser closed and model unavailable, replay a crossing, repeated polls, a restart and a second worker. One logical event survives. No stale catch-up flood, notifications for paused rules or changed rules without approval. State the actual sampling interval and source lag. No “real-time” promise for polled news.

### D. Learn from corrections

- [ ] **Codex** — Keep approved preferences and watch versions authoritative in Kite. Separate runtime memory per owner from the engineering bank `kite-algo`. Use Hindsight retain and recall for approved examples, consolidation for recurring preferences, and reflection to propose changes when examples disagree. Verify available operations and inference configuration first. Disable any model-backed operation that cannot satisfy the approved model policy, including background processing. Core chat and watches must work with memory offline.
- [ ] **Claude** — Offer “Just this answer”, “Remember for INFY” or “Apply to my results watches” when a correction is ambiguous. Show the precise effect and an undo option. Provide review and forget controls. An inferred preference cannot modify a saved watch. Forgetting must also exclude obsolete derived memories on later recall.
- [ ] **Gate** — Teach “published results only”, open a fresh conversation, confirm the relevant preference is visible, override it for another company, forget it and verify no stale recall or cross-owner leakage. Recheck with Hindsight down.

## 5. Release checklist

| Check | Evidence required |
|---|---|
| Product | Desktop 1920/1440/1280 and phone 390/360 px. Test paired indices, selected mover, open deck, run drawer, keyboard, Back, refresh and logout. Confirm unchanged chart selection and working safety controls. |
| Trust | Reject anonymous, worker, cross-owner and direct adapter requests. Test hostile headlines, fabricated citations, attempted orders, alternate model IDs and out-of-scope questions. Audit outbound payloads with synthetic data. |
| Reliability | Distinguish stale, partial, empty, failed and closed-market cases. Test SDK timeout, Newsy outage, duplicate requests, memory outage and clock boundaries. No broker writes or real-money tests. |
| Self-hosting | Compare disabled, idle, one active chat and concurrent checks on the target-sized machine. Record RSS, CPU, request latency, market freshness, protection delay and model calls. Block rollout if normal trading degrades. No background inference while idle. |
| Rollout | Start disabled. Enable owner-only chat first, then sources, then a dry-run watch, then a single confirmed delivery, then memory. Document how to disable each. Keep confirmed deterministic watches running if only inference is disabled. A full assistant shutdown pauses deliveries and makes that state visible. |

Use targeted tests for new assistant modules, frontend components and the affected auth and notification boundaries. Use only the disposable PostgreSQL server on port 15433 for integration tests. Record commands, counts, screenshots or written walkthrough results, model identity and outstanding gates in master §5. Update the platform reference as functionality lands. No live deploy, paid test or trading permission follows from this plan.

## 6. Local implementation and release evidence

20 December 2026 · Local implementation only · Default off

**What works today.** Ask opens from Market, the desktop rail and phone More. At 1440 px and above it docks beside the page. Smaller screens show a full conversation between the existing navigation and deck. The chat interprets bounded questions about breadth, one stock’s headlines or India’s economic calendar. Direct skill buttons fetch facts without a DeepSeek call. Jev can label public titles even on a direct news check. It cannot hide items or place orders. History contains the latest 40 completed turns per owner. Clear history leaves watches and preferences intact.

**Current boundaries.** Questions go to OpenCode Go with the scope, opaque thread ID and previous skill and scope. Do not type secrets. The application sends neither chart images nor account context. DeepSeek selects a typed request and FastAPI composes the answer. This is a focused assistant. A general research conversation, arbitrary new skills and chart pattern detection are outside this release.

- Breadth uses previous close. The watch expects 50 or 12 members respectively and an exchange timestamp within 90 seconds for each quote. A changed universe or a missing timestamp suppresses a threshold notice. Check actual constituent coverage before relying on it. The first valid below-threshold observation each session can trigger a notice.
- The Newsy reader uses a bounded company query over the preceding 24 hours. It reads up to 30 records and displays up to eight locally matched headlines. An empty result cannot prove the absence of news. The sample is incomplete and a late publication can be missed. No external watch was activated.
- Indian economic events use the existing high and medium importance feed. Date-only entries have no timed reminder. Corporate earnings dates and arbitrary time windows are outside this feed.
- Follows require a separate Save action. The worker polls breadth during market hours and checks news and events about every five minutes. A durable in-app event is the notification. No push, Telegram, phone or email delivery. News skips initial backfill, filters by publication time and ignores items older than 15 minutes. Results filtering uses a conservative headline rule. Pausing or removing a follow fences in-flight checks. Removing it clears the associated in-app notices. To replace a saved rule, pause it and save a new preview. The existing workflow outbox requires a trading signal event and is kept separate.
- Memory is optional. Remembering a stock’s published-results preference requires a separate confirmation. The local preference takes priority, with Hindsight retain, recall and document removal behind an opt-in flag. Each owner uses a separate runtime bank. No engineering memories, chat transcripts or account records enter that bank. Automatic consolidation, reflection-based suggestions and live memory qualification remain open. Verify external inference and retention settings before enabling memory. A failed synchronization can leave the local preference in place. Review History and retry removal if needed.

### Operator configuration

The standard stack keeps the assistant disabled. The optional [Compose overlay](../../compose.assistant.yml) reuses the two existing processes. A release needs the new migration, a rebuilt backend and frontend, and a private read-only Newsy config on the deployment host. No app process needs Pi CLI or access to a developer’s home directory.

| Setting | Purpose |
|---|---|
| `KITE_ASSISTANT_SECRET` | Independent random service credential of at least 32 characters, shared only by FastAPI and the Next.js server. Restrict ingress to the internal route as well. |
| `KITE_OPENCODE_GO_KEY` | Next server only. Use an authorized service credential for the two fixed models. Never set a public browser variable. |
| `KITE_ASSISTANT_NEWSY_FILE` | Source path for the existing authorized client config. The overlay mounts one file at `/run/secrets/newsy` in FastAPI. The reader derives API port 8765 from the linked client definition and uses GET only. |
| `KITE_ASSISTANT_WATCHES` | Explicitly set to 1 after qualifying sampling. Off by default. The chat can operate independently. |
| `KITE_ASSISTANT_MEMORY_ENABLED`, `KITE_ASSISTANT_MEMORY_URL`, `KITE_ASSISTANT_MEMORY_TOKEN` | Enable local memory independently. Remote use also needs an approved Hindsight installation, `KITE_ASSISTANT_MEMORY_REVIEWED=1`, the trusted service root and any required credential in FastAPI alone. |

The overlay sets `KITE_ASSISTANT_ENABLED=1`. Removing this opt-in disables chat and checks on the next application start. Leave stored data intact. The migration refuses downgrade when data remains. Rollback should disable the feature and preserve the database.

### Verification log

- **15 Python tests passed** in the targeted command below. Includes two disposable PostgreSQL integration tests using the migration, owner isolation, duplicate turn replay, preference lifecycle with a fake Hindsight transport, watch fencing and duplicate suppression. One existing Starlette deprecation warning. Disposable server stopped afterwards.
- **17 frontend tests passed** across three files. The Next production build, ESLint, TypeScript and Ruff passed. Next reported its existing middleware file convention warning.
- **Browser test passed** on the production build with a temporary signed-in cookie, disposable schema, loopback FastAPI, synthetic quotes and one synthetic article. The real Pi SDK used DeepSeek for the chart question and Jev for the example article. The app received 32 advancing out of 50 synthetic constituents. A phone chart reopened Ask and explicit Save created a test watch. The 1600, 1280, 390 and 360 px checks found no horizontal overflow or overlap of the footer with the deck. An unauthenticated request directly to the adapter returned 403.
- **Source coverage is open.** The authorized direct Newsy GET returned zero matches for INFY, RELIANCE and TCS in the sample. No live market, live Hindsight, real session restart, deployment image, external delivery or resource-load proof is claimed. No real-money operation was attempted.

```sh
PYTHON_DOTENV_DISABLED=1 ASSISTANT_TEST_PG=1 .venv/bin/python -m pytest tests/assistant tests/integration/test_assistant_postgres.py -q -x
.venv/bin/ruff check backend/assistant tests/assistant tests/integration/test_assistant_postgres.py backend/alembic/versions/20261220_assistant.py
cd frontend-next
npx vitest run features/assistant app/internal/assistant features/alerts/components/alerts-list-page.test.tsx
npx eslint features/assistant lib/server/assistant app/internal/assistant features/market/components/chart-panel.tsx features/market/components/market-page.tsx features/market/hooks/use-layout-mode.ts components/app-shell.tsx components/left-rail.tsx features/ideas/components/run-drawer.tsx features/alerts/components/alerts-list-page.tsx next.config.ts middleware.ts
npx tsc --noEmit
NEXT_TELEMETRY_DISABLED=1 npm run build
```

### Changed files

- `backend/assistant/__init__.py` marks the application package.
- `backend/assistant/router.py` defines authenticated app endpoints.
- `backend/assistant/pi.py` validates typed intent and advisory labels.
- `backend/assistant/evidence.py` calculates breadth and renders upcoming Indian events.
- `backend/assistant/newsy.py` retrieves, validates and filters stock news.
- `backend/assistant/service.py` assembles grounded turns and comparisons.
- `backend/assistant/store.py` handles scoped transactions, claims and recorded evidence.
- `backend/assistant/watches.py` evaluates confirmed rules independently of inference.
- `backend/assistant/preferences.py` synchronizes approved stock preferences.
- `backend/alembic/versions/20261220_assistant.py` adds the four assistant tables.
- `backend/main.py` registers the app-only router.
- `backend/app/bootstrap.py` starts and cancels the optional watcher.
- `compose.assistant.yml` wires optional runtime settings and the Newsy file.
- `frontend-next/Dockerfile` uses Node 22.19.0.
- `frontend-next/package.json` pins the Pi SDK.
- `frontend-next/package-lock.json` locks its dependency tree.
- `frontend-next/next.config.ts` leaves the Pi SDK external to the Next server bundle.
- `frontend-next/middleware.ts` lets the exact service route authenticate its own bearer credential.
- `frontend-next/lib/server/assistant/pi.ts` binds the two Pi models.
- `frontend-next/app/internal/assistant/infer/route.ts` authenticates and bounds inference.
- `frontend-next/components/app-shell.tsx` places the assistant beside the page.
- `frontend-next/components/left-rail.tsx` adds Ask and mobile More access.
- `frontend-next/features/market/components/chart-panel.tsx` passes the selected instrument.
- `frontend-next/features/market/components/market-page.tsx` accounts for an open assistant.
- `frontend-next/features/market/hooks/use-layout-mode.ts` adjusts the wide grid threshold.
- `frontend-next/features/ideas/components/run-drawer.tsx` exposes whether the drawer is active.
- `frontend-next/features/alerts/components/alerts-list-page.tsx` includes confirmed follows.
- `frontend-next/features/assistant/lib/api.ts` defines the browser contract.
- `frontend-next/features/assistant/components/ask-button.tsx` opens a scoped question.
- `frontend-next/features/assistant/components/assistant-provider.tsx` manages turns and preferences.
- `frontend-next/features/assistant/components/assistant-panel.tsx` presents chat, context, sources and history.
- `frontend-next/features/assistant/components/follow.tsx` previews and saves a rule.
- `frontend-next/features/assistant/components/assistant-watches.tsx` manages follows and shows notices.
- `frontend-next/features/assistant/components/preference.tsx` handles Remember and Forget.
- `frontend-next/features/assistant/components/assistant-panel.test.tsx` exercises user flows.
- `frontend-next/app/internal/assistant/infer/route.test.ts` tests service authentication and model availability.
- `tests/assistant/test_evidence.py` tests breadth and calendar coverage.
- `tests/assistant/test_newsy.py` tests bounded direct news reads.
- `tests/assistant/test_runtime.py` tests model failure and watch eligibility.
- `tests/integration/test_assistant_postgres.py` verifies durable behaviour on a disposable schema.
- `documents/plans/2026-12-17-autonomous-master-plan.md` records the revised model decision and progress.
- `documents/plans/2026-12-20-pi-market-brief.md` labels the earlier prototype.
- `documents/plans/2026-12-20-in-app-assistant.md` records the implementation and release checks.
- `documents/kite-algo-platform-reference.md` describes the actual application boundary and open gaps.
- `AGENT_MEMORY.md` records the handoff and reusable development sessions.

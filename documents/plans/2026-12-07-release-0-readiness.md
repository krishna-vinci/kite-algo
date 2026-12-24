# Release 0: readiness gate, backups, clean-up, quote hotfix — Implementation Plan

> **For agentic workers:** implement task-by-task. Steps use checkbox (`- [ ]`) syntax. Do not commit; the
> orchestrator reviews and commits. Read `AGENTS.md` and `AGENT_MEMORY.md` first.

**Goal:** the platform refuses new live exposure when it is not safe to trade, backs itself up, has no stuck
Sep-30 rows, and the deferred hosted reduction path no longer crashes on the async quote reader.

**Architecture:** a small `backend/platform/trading_readiness.py` computes named checks from injected readers;
one `entry_gate()` predicate is consulted only where NEW live exposure is admitted or released. Exits never
consult it. A one-off versioned admin command performs the audited clean-up. Ops changes are compose-only.

**Tech stack:** Python 3.11, FastAPI, SQLAlchemy, PostgreSQL, Redis, pytest; docker compose.

**Spec:** `docs/superpowers/specs/2026-12-07-exits-and-readiness-design.md` (rev 2) §8 Release 0, §10 O1.

## Global constraints

- Never touch: `.env*`, `~/.kite-admin-pass`, `examples/*/evidence/`, `.claude/`,
  `documents/hosted-strategies-architecture-r1.md`. Prod DB SELECT only. No broker orders. No container restarts.
- PG tests only on `postgresql://postgres:testonly@127.0.0.1:15433`.
- Python tests: `/home/krishna/kite-algo/.venv/bin/python -m pytest <file> -q -x` from the worktree root.
- Reductions (anything whose every leg reduces exposure) must never be refused by the entry gate.
- Refusal code for the gate: `LIVE_ENTRY_NOT_READY`, detail `{"failing": [<check names>], "checks": {...}}`.
- Time zone for market logic: IST via existing `backend/strategies/market_session.py`.

## File map

| File | Task | Responsibility |
|---|---|---|
| `backend/strategies/live_adapter.py:2174-2177` | 1 | await async quote reader |
| `tests/strategies/test_live_lane_gate.py` | 1 | regression |
| `backend/platform/trading_readiness.py` (new) | 2 | checks + `entry_gate()` |
| `backend/app/background.py` | 2 | broker profile probe loop (5 min) |
| `backend/api/routers/platform.py` | 2 | `GET /api/platform/readiness` |
| `backend/main.py` | 4 | `GET /api/health/ready` |
| `tests/platform/test_trading_readiness.py` (new) | 2 | unit tests |
| `backend/strategies/live_service.py:261,820` | 3 | gate hosted increasing admission + release |
| `backend/api/routers/worker_execution.py` (`_submit_live_worker_intent`, basket, bracket entry) | 3 | gate live worker entries |
| `tests/strategies/test_live_lane_gate.py`, `tests/api/test_worker_execution*.py` | 3 | gate tests |
| `compose.yml`, `compose.backup.yml`, `scripts/ops/pg_backup.sh` | 4 | healthcheck, redis aof, backup status mount |
| `backend/strategies/reconciliation_service.py:255-262` | 5 | collector fix |
| `tests/strategies/test_reconciliation.py` | 5 | |
| `backend/ops/cleanup_20261207.py` (new), `backend/strategies/live_repair.py` | 6 | audited clean-up |
| `tests/ops/test_cleanup_20261207.py` (new) | 6 | PG tests |

---

### Task 1: await the async quote reader in `dispatch_step` (model: sol62)

**Files:** Modify `backend/strategies/live_adapter.py:2174-2177`. Test `tests/strategies/test_live_lane_gate.py`.

- [ ] **Step 1: failing test.** In `tests/strategies/test_live_lane_gate.py`, reuse the file's existing
  `dispatch_step` fixture/helper (search `quote_reader=`) and add:

```python
@pytest.mark.asyncio
async def test_dispatch_step_awaits_async_quote_reader():
    """Sep 30: deferred owner-flatten release passed the async live_quote_for_leg."""
    calls = []

    async def reader(leg):
        calls.append(leg)
        return {"ltp": 266.5, "as_of": _now_iso(), "is_stale": False}

    result = await _dispatch_reducing_step(quote=None, quote_reader=reader)  # existing helper shape
    assert calls, "reader was not called"
    assert result["state"] in {"pending", "uncertain"}  # reached the send seam, no TypeError
```

  If the file has no suitable helper, build the adapter exactly as the nearest existing `dispatch_step` test does
  and assert the fake intent handler received one order. Do not invent new fixtures beyond that.

- [ ] **Step 2:** run `… -k awaits_async_quote_reader` → FAIL (`'coroutine' object` error or quote missing).
- [ ] **Step 3: fix** (same pattern as `live_adapter.py:1471-1475`):

```python
        leg = self._leg_view(spec)
        if quote is None and callable(quote_reader):
            candidate = quote_reader(leg)
            if hasattr(candidate, "__await__"):
                candidate = await candidate
            quote = candidate
```

- [ ] **Step 4:** run the test → PASS; then the whole file and `tests/strategies/test_live_submission_store.py`.

### Task 2: trading readiness module + endpoint (model: sol62)

**Files:** Create `backend/platform/trading_readiness.py`, `tests/platform/test_trading_readiness.py`.
Modify `backend/app/background.py` (probe loop), `backend/api/routers/platform.py` (route).

**Interfaces (produced):**

```python
@dataclass(frozen=True)
class Check:
    name: str            # redis | broker | ingest | ticks | unknown_outcomes | backups | heartbeats | stuck_work
    status: str          # ok | degraded | down | skipped
    age_s: float | None
    detail: str
    gates_entries: bool  # True for redis, broker, ingest, ticks, unknown_outcomes

@dataclass(frozen=True)
class Readiness:
    checked_at: datetime
    checks: dict[str, Check]
    entry_open: bool     # all gates_entries checks are ok/skipped
    failing: list[str]   # names of gating checks not ok/skipped

async def evaluate(*, now: datetime | None = None, readers: Readers | None = None) -> Readiness
async def current(*, max_age_s: float = 10.0) -> Readiness   # cached evaluate(); never older than max_age_s
async def entry_gate() -> tuple[bool, dict]                  # (open, {"failing": [...], "checks": {...}})
def record_broker_probe(*, ok: bool, user_id: str | None, detail: str, at: datetime) -> None
```

`Readers` is a dataclass of injectable async callables (defaults hit real Redis/DB):
`redis_ping`, `market_status` (existing `redis_market_status` in `backend/platform/status.py`),
`ingest_states` (rows from `account_ingest_state` for live accounts), `unknown_outcomes`
(count of `live_plan_submissions` state `uncertain` + `hosted_execution_requests` state `dispatch_unresolved`
per account), `backup_last_success` (mtime/contents of `/backup-status/LAST_SUCCESS`), `components`
(`backend.app.monitor.get_components()`), `oldest_unresolved` (min `created_at` over `LIVE_UNRESOLVED_STATES`).

**Rules (one test each):**

| Check | ok | down | gates |
|---|---|---|---|
| redis | PING ≤ 500 ms | error/timeout | yes |
| broker | last probe ok, ≤ 10 min old, user id matches system session | probe failed, none yet, or older | yes |
| ingest | every live account `last_complete_ingest_at` ≤ 180 s | older / missing / status error | yes |
| ticks | NSE open (`session_state("NSE", now)["open"]`) and last tick ≤ 15 s; NSE closed → `skipped` | open and stale/missing | yes |
| unknown_outcomes | count 0 | count > 0 (detail lists ids) | yes |
| backups | LAST_SUCCESS ≤ 26 h | older / missing → `degraded` | no |
| heartbeats | every known component heartbeat ≤ 3× its interval | → `degraded` | no |
| stuck_work | oldest unresolved ≤ 10 min | → `degraded` | no |

Any reader raising → that check `down` with the exception class in `detail` (never `ok`).
`entry_gate()` returns closed if `current()` itself raises (fail-closed).

- [ ] **Step 1:** write tests in `tests/platform/test_trading_readiness.py` with fake `Readers`, one per table row
  above (ok case and down case), plus: reader raising → down; `entry_gate` closed when evaluate raises;
  backups/heartbeats/stuck degraded do NOT close the gate; NSE closed → ticks skipped and gate open.
- [ ] **Step 2:** run → FAIL (module missing).
- [ ] **Step 3:** implement the module. Cache in a module-level `(Readiness, monotonic)` guarded by an
  `asyncio.Lock`.
- [ ] **Step 4:** broker probe loop in `backend/app/background.py`: every 300 s, in a thread,
  `kite.profile()` with the system session (`get_system_access_token` + `build_kite_client`, as
  `backend/app/bootstrap.py:429-452` does); call `record_broker_probe`; `heartbeat("broker_probe")`. On a change
  from ok → not ok, `alert_owner_nowait(key="readiness:broker:<date>", ...)`. Same alert pattern for the gate
  flipping closed (`key="readiness:gate:<failing names>:<date-hour>"`).
- [ ] **Step 5:** `GET /api/platform/readiness` (owner session auth, same dependency as
  `/api/platform/status`) returns `{"checked_at", "entry_open", "failing", "checks": {name: {status, age_s,
  detail, gates_entries}}}`. Route test with fake readers via dependency override or monkeypatch.
- [ ] **Step 6:** run `tests/platform/test_trading_readiness.py` and the existing platform status tests
  (`grep -rl "platform_status_view\|market_data_view" tests/`).

### Task 3: entry gate at the exposure-increasing seams (model: sol62)

**Files:** `backend/strategies/live_service.py` (lines ~261 admission and ~820 release, both already inside
`if increasing ...` / `if bool(spec.increases_exposure) ...`), `backend/api/routers/worker_execution.py`
(`_submit_live_worker_intent`, live basket and bracket-entry paths; NOT `/exit`, NOT order cancel).

**Interfaces:** consumes `entry_gate()` from Task 2.

- [ ] **Step 1: failing tests.**
  - `tests/strategies/test_live_lane_gate.py`: monkeypatch `trading_readiness.entry_gate` →
    `(False, {"failing": ["broker"], "checks": {}})`. (a) increasing plan admission → `ExecutionRefusal`
    `LIVE_ENTRY_NOT_READY`; (b) reduction-only plan admission → still admitted; (c) withheld increasing step at
    release → blocked with `LIVE_ENTRY_NOT_READY`, nothing sent; (d) gate open → unchanged behaviour.
  - Worker routes test file (find with `grep -rl "_submit_live_worker_intent\|submit_worker_intent" tests/`):
    live intent with gate closed → HTTP 503 `{"code": "LIVE_ENTRY_NOT_READY", ...}`; dry-run intent and
    `POST …/exit` unaffected.
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** implement. In `live_service.py` the gate check goes right after the existing lane check, only when
  `increasing` is true (admission) / `spec.increases_exposure` is true (release). The service methods are
  async already; if a call site is sync, use the cached `current()` value via a sync accessor
  `trading_readiness.entry_gate_cached()` returning closed when no fresh (≤ 120 s) evaluation exists — add it to
  Task 2's module and test it there.
- [ ] **Step 4:** run both test files + `tests/strategies/test_execution_authorization.py`.

### Task 4: health endpoint, healthcheck, Redis AOF, backup status (model: fastgo)

**Files:** `backend/main.py` (beside `/`), `compose.yml`,
`compose.backup.yml`.

- [ ] **Step 1:** `GET /api/health/ready` (no auth): `SELECT 1` on the DB (≤ 2 s) → 200 `{"ok": true}`, else 503.
  Test with the app TestClient and a failing session factory.
- [ ] **Step 2:** `compose.yml` finance-app healthcheck URL → `http://127.0.0.1:8777/api/health/ready`.
- [ ] **Step 3:** `compose.yml` redis command →
  `["redis-server", "--appendonly", "yes", "--aof-load-truncated", "yes"]`.
- [ ] **Step 4:** `compose.backup.yml`: add an override for `finance-app` mounting
  `${BACKUP_DIR:-/home/krishna/kite-algo-backups}:/backup-status:ro`. Task 2's default
  `backup_last_success` reader returns `None` when `/backup-status` is absent (check reports `degraded`).
- [ ] **Step 5:** `docker compose -f compose.yml -f compose.backup.yml config -q` succeeds. Do not start anything.

### Task 5: reconciliation collector treats dispositions as resolved (model: fastgo)

**Files:** `backend/strategies/reconciliation_service.py:255-262`, `tests/strategies/test_reconciliation.py`.

- [ ] **Step 1: failing test:** a live strategy whose only submission is `residual_abandoned` reports
  zero unresolved steps (follow the file's existing collector test shape).
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** change the SQL to count only `LIVE_UNRESOLVED_STATES`:

```python
from backend.api.services.owner_actions import LIVE_UNRESOLVED_STATES  # if this import cycles, copy the
# frozenset into backend/strategies/live_states.py and import it from both places
...
                      AND state = ANY(:unresolved)
                    """
                ),
                {"account_id": account_id, "strategy_id": strategy_id,
                 "unresolved": sorted(LIVE_UNRESOLVED_STATES)},
```

- [ ] **Step 4:** run `tests/strategies/test_reconciliation.py` → PASS.

### Task 6: audited one-off clean-up command (model: sol62)

**Files:** create `backend/ops/__init__.py` (if missing), `backend/ops/cleanup_20261207.py`,
`tests/ops/test_cleanup_20261207.py`; add one method to `backend/strategies/live_repair.py`.

**Command:**
```bash
docker exec kite-app python -m backend.ops.cleanup_20261207 --dry-run
docker exec kite-app python -m backend.ops.cleanup_20261207 --apply --hash <hash-from-dry-run> \
    --actor owner --evidence /evidence/kite-console-tradebook-ITC-2026-09-30.png
```

Dry run prints a JSON plan: one item per row below with its current state, `updated_at`, the action, and a
`hash` = sha256 of the canonical JSON of all items' (id, state, updated_at). `--apply` recomputes; mismatch →
exit 2, nothing written. Each item applies in its own transaction with a row-version check
(`WHERE … AND updated_at = :seen`) and writes one audit row (reuse the owner-action audit table used by
`LiveRepairService`; `actor`, `reason="cleanup-20261207"`, evidence path + sha256 of the file).

| Item | Expected current state | Action |
|---|---|---|
| plan `864a614d-0703-4c60-b71d-7435293af150` step 1 `live_sub_629a97be847449f58fb0d1a5c730b578` | `releasing`, no order ids, no intent | `LiveRepairService.abandon_residual(plan_id=…, step_no=1, actor, reason)` |
| plan `8ccd5ab5-2d96-4772-9e05-936d3f34abe7` step `live_sub_68d43d35cb0644c0b935e550d184658f` | `uncertain`; intent `lint_ae3610ec022a4b2faa255e606b048fe2` failed, null broker id | new `LiveRepairService.resolve_uncertain_with_broker_evidence(plan_id, step_no, actor, evidence)`: requires the step `uncertain`, every linked intent with null broker id, the evidence file present; sets step `rejected` with detail `{"resolution": "owner_broker_evidence", "evidence_sha256": …}`, writes the trail event, then runs the same parent/capacity settlement `abandon_residual` uses |
| request `f2449eb0-3ef0-4be9-979d-222a983d80f1` | `dispatch_unresolved` | → terminal `rejected` with the same evidence detail, via the request service's existing state-transition helper |
| reservation `f5d9323f-1a11-4a8b-b9b9-bec56f998185` | `active`, expired | release via `ReservationLedger` release API, reason cleanup |
| flatten ops `877e9bdb-37c8-46f7-be32-03b06ee3e1e7`, `b679e9f4-1c32-4a20-a3aa-d4fb7a1e05d1` | blocked | status → `cancelled` (allowed by the 000049 constraint) |
| phantom ITC MIS +1 books for `hs_0f0406063dad4619b94438917ff516b7`, `hs_ce31971068164b9d8723193adf7765f7` | projection +1, Kite flat | only if a fresh `kite.positions()` shows ITC MIS net 0: one owner `owner_reclassification` adjustment line −1 each (token 424961, NSE, ITC, MIS) with evidence, then `publish` live |
| two hosted PLACED `order_state_projection` rows | PLACED | `kite.order_history(id)`; served → write its terminal status; not served → leave PLACED, list in the report (never invent a status) |

Recovery jobs `hsj_*` are NOT touched by the command; the orchestrator clears them afterwards through the
existing reconciliation route.

- [ ] **Step 1:** PG tests (`tests/ops/test_cleanup_20261207.py`, scratch DB on 15433 created through the admin DSN,
  schema from `backend/schema.sql`): seed copies of each row shape; dry-run lists all items and a hash;
  apply with a wrong hash writes nothing; apply with the right hash moves every item and writes one audit row
  each; re-apply is a no-op (items already resolved are reported `skipped`); a row changed between dry-run and
  apply → that item fails, others unaffected; `resolve_uncertain_with_broker_evidence` refuses when an intent has
  a broker order id. Kite is a fake object injected through a `--kite-factory` seam used only by tests.
- [ ] **Step 2:** run → FAIL. **Step 3:** implement. **Step 4:** run →
  PASS, plus `tests/strategies/test_live_submission_store.py` and the live repair tests
  (`grep -rl "abandon_residual" tests/`).

---

## Orchestrator-only steps (not for agents)

1. Review and commit tasks 1–6 on `codex/r0-readiness`; run `tests/strategies/` (live execution area) once.
2. Owner yes → release per codex-orchestrate skill; also
   `docker compose -f compose.yml -f compose.backup.yml up -d db-backup` and one
   `run --rm -e BACKUP_ONCE=1 db-backup`; restore that dump into a scratch DB on 15433 and count rows of
   five key tables against prod (SELECT only).
3. Copy the tradebook screenshot into the container path used by `--evidence`; run the clean-up dry-run, show
   the owner, apply on yes. Then clear the four `hsj_*` jobs via the reconciliation route.
4. Check `GET /api/platform/readiness` on the next market day: gate open, ticks ok.

## Self-review

- Spec §8 R0 items 1–7 → tasks 1, 2, 3, 4 (healthcheck, redis), 4+orchestrator (backups), 6 (clean-up),
  5 (collector). O1 evidence → task 6. Per-segment ticks: R0 checks NSE only (all current live lanes are NSE);
  per-segment is in A1 when F&O exits land.
- Names: `entry_gate`, `entry_gate_cached`, `LIVE_ENTRY_NOT_READY`, `resolve_uncertain_with_broker_evidence`
  used consistently.

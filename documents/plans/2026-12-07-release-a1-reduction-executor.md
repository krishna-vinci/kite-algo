# Release A1: single writer, coordinate admission, reduction executor, owner exits — Implementation Plan

> **For agentic workers:** implement task-by-task, TDD. Steps use checkbox (`- [ ]`) syntax. Do not commit; the
> orchestrator reviews and commits. Read `AGENTS.md` and `AGENT_MEMORY.md` first.

**Goal:** owner Flatten, account close and the kill switch close positions by reading Kite and sending protected
MARKET orders through one fenced executor that can never double-send, cross flat, or release a hedge early.

**Architecture:** (1) every Kite write goes through one in-process writer with priority queues; (2) every
`OrdersService.place_order` call first takes a durable per-coordinate claim (`kite_write_claims`);
(3) `backend/execution/reduction/` sizes from fresh Kite positions, sends, waits for terminal status, accounts
fills, retries up to 3 rounds, and recovers after restarts. Owner surfaces call the executor instead of building
target-zero plans.

**Tech stack:** Python 3.11, FastAPI, SQLAlchemy + alembic, PostgreSQL advisory locks, kiteconnect, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-exits-and-readiness-design.md` (rev 2) §4–§8 A1, owner decisions O2–O4.

## Global constraints

- Invariants I1–I5 from spec §4 are acceptance criteria for every task.
- Never touch: `.env*`, `~/.kite-admin-pass`, `examples/*/evidence/`, `.claude/`,
  `documents/hosted-strategies-architecture-r1.md`. Prod DB SELECT only. No broker calls in tests (fake Kite only).
- PG tests only on `postgresql://postgres:testonly@127.0.0.1:15433`; scratch DB per test module via admin DSN.
- MARKET orders carry `market_protection=-1`. No Kite autoslice from the executor (we slice ourselves).
- Max 3 rounds per reduction operation, initial send included.
- Kite write rate: 9/s total, reductions and their cancels first.
- Refusal codes: `COORDINATE_WORKING` (409), `REDUCTION_FINGERPRINT_MISMATCH` (409),
  `KITE_WRITER_NOT_OWNED` (503).
- Base: `development` after Release 0 is merged.

## File map

| File | Task |
|---|---|
| `backend/alembic/versions/2026120x_000059_reduction_executor.py` (new; set `down_revision` to `alembic heads` at start) | 1 |
| `backend/schema.sql` (append the same DDL) | 1 |
| `backend/broker_api/orders/writer.py` (new), `backend/broker_api/orders/service.py:95-213` | 2 |
| `backend/broker_api/orders/admission.py` (new), `service.py:336-531` (`place_order`) | 3 |
| `backend/broker_api/orders/order_runtime.py` (`sync_dirty_orders`, projection terminal updates) | 3 |
| `backend/execution/reduction/{__init__,models,positions,sizing}.py` (new) | 4 |
| `backend/execution/reduction/{store,executor,recovery}.py` (new), `backend/app/background.py` | 5 |
| `backend/execution/reduction/{ordering,account_close}.py` (new), `backend/api/routers/platform.py` | 6 |
| `backend/api/services/owner_actions.py:3096` (`_close_non_option_book`), `backend/api/services/option_run_repair.py:458-570` (owner `place_orders` callback) | 7 |
| `backend/api/services/kill_switch.py` (`_start`, resume) | 8 |
| tests: `tests/execution/reduction/*`, `tests/broker_api/orders/test_writer.py`, `tests/broker_api/orders/test_admission_postgres.py`, existing owner-action / kill-switch test files | all |

---

### Task 0: recovery of a live job closed outside the app (model: sol62)

Found 2026-12-07 while clearing `hsj_fbcbb944b1a04875811019ca54130ac1` and `hsj_8fa10a3961c544f98f98b5c458091deb`.

**Files:** `backend/api/routers/strategies.py` (`reconcile_job`, blocked branch), `backend/strategies/settlement.py`
(`_run_execution_inflight`, `_intent_inflight`). Tests: `tests/api/test_reconciliation_api.py`, the settlement PG suite.

1. The blocked branch stores `barrier_state` with a raw `last_proof_at` datetime in a JSON column, so the route
   returns 500 instead of 409 `EXECUTION_WORK_OUTSTANDING`. Serialize it as ISO text. Test: a book with a previous
   proof and outstanding work returns 409 and writes the `blocked` audit row.
2. An order whose ingested broker trades add up to its full ordered quantity is complete even when no broker status
   row says `COMPLETE` (postbacks do not arrive; the projection holds `COMPLETE_FROM_FILLS`). Accept exactly that
   proof by comparing fills with the ordered quantity. Never accept the label alone, a partial quantity, or
   `EXPIRED_EOD_DERIVED`.
3. `execution_link_unresolved` uses the run's raw net fills and ignores an audited owner reclassification, so a
   position the owner closed by hand blocks forever. Count the owner adjustment lines for the same book and
   coordinate. A nonzero remainder still blocks.

After deploy: retry both jobs through `POST .../reconciliation {"attempt":1}`. Never edit their rows by hand.

### Task 1: schema (model: sol62)

DDL (alembic + `schema.sql`):

```sql
CREATE TABLE public.kite_write_claims (
  claim_id text PRIMARY KEY,                 -- 'kwc_' + uuid hex
  account_id text NOT NULL,
  exchange text NOT NULL, tradingsymbol text NOT NULL, product text NOT NULL,
  side text NOT NULL CHECK (side IN ('BUY','SELL')),
  quantity integer NOT NULL CHECK (quantity > 0),
  purpose text NOT NULL CHECK (purpose IN ('entry','reduction','other')),
  client_order_ref text NOT NULL,           -- the tag sent to Kite
  broker_order_id text,
  state text NOT NULL CHECK (state IN ('pending','placed','working','terminal','unknown','not_sent','rejected')),
  broker_status text, filled_quantity integer NOT NULL DEFAULT 0,
  fills_accounted_quantity integer NOT NULL DEFAULT 0,
  source text NOT NULL,                     -- caller name, e.g. 'reduction', 'worker_intent', 'hosted_adapter'
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX kite_write_claims_open ON public.kite_write_claims (account_id, exchange, tradingsymbol, product)
  WHERE state IN ('pending','placed','working','unknown')
     OR (state = 'terminal' AND fills_accounted_quantity < filled_quantity);
CREATE UNIQUE INDEX kite_write_claims_ref ON public.kite_write_claims (account_id, client_order_ref);

CREATE TABLE public.reduction_operations ( ... columns exactly as spec §6 ... );
CREATE TABLE public.reduction_operation_orders ( ... columns exactly as spec §6, plus claim_id text REFERENCES kite_write_claims ... );
```

Column types for `reduction_operations`: text ids, `target_qty integer NULL` (NULL = close fully),
`close_side text CHECK IN ('BUY','SELL')`, `rounds_used smallint DEFAULT 0 CHECK (rounds_used <= 3)`,
`filled_qty integer DEFAULT 0`, `state text CHECK IN (<spec §6 list>)`, `accounting_complete boolean DEFAULT false`,
`ledger_version bigint NULL`, `last_error jsonb DEFAULT '{}'`, `fingerprint text NOT NULL`,
`UNIQUE (chain_key)`.

- [ ] Step 1: PG test `tests/execution/reduction/test_schema_postgres.py`: migration upgrade/downgrade on scratch DB;
  constraint rejects `rounds_used = 4`, duplicate `chain_key`, duplicate `(account_id, client_order_ref)`.
- [ ] Step 2: FAIL → Step 3: write migration + schema.sql → Step 4: PASS.

### Task 2: single Kite writer with priority (model: sol62)

**Produces:**

```python
class KiteWriter:
    async def execute(self, action: str, corr_id: str, func: Callable[[], Any], *,
                      priority: Literal["reduction", "normal"] = "normal",
                      meta: dict | None = None) -> Any
    def owns_writer_lock(self) -> bool
async def run_kite_write_action(action, corr_id, func, *, meta=None, priority="normal") -> Any  # same name, new kwarg
```

Rules: one process-wide `pg_try_advisory_lock(hashtext('kite-writer'))` on a dedicated connection taken at app
startup (`backend/app/bootstrap.py`); not owned → every `execute` raises `HTTPException(503, "KITE_WRITER_NOT_OWNED")`;
connection health checked every 10 s, lost → stop dequeueing. Token bucket 9/s; when both queues have work,
reductions dequeue first. Minute (≤ 200) and day (≤ 3000) counters, persisted every minute in a one-row table
`kite_write_budget` (add to Task 1 DDL: `day date PK, count integer, minute_window jsonb`) and reloaded on start.
Redis is no longer used by the write limiter (delete `_reserve_global_slot` path and
`KITE_WRITE_LIMIT_REQUIRE_REDIS` reads; keep Redis idempotency untouched).

- [ ] Tests (`tests/broker_api/orders/test_writer.py`, fake clock): 20 normal requests then 1 reduction → the
  reduction runs within the next slot; rate never exceeds 9 in any 1 s window; lock not owned → 503 and func never
  called; minute cap reached → waits, not errors; counters reload.
- [ ] Wire: `place_order` passes `priority="reduction"` when the admission purpose is `reduction`; cancel calls made
  by the executor pass it too.
- [ ] Run new file + `grep -rl "run_kite_write_action\|write_throttler" tests/` files.

### Task 3: coordinate admission in `OrdersService.place_order` (model: sol62)

**Produces:**

```python
class CoordinateWorking(HTTPException)  # 409, detail {"code": "COORDINATE_WORKING", "claims": [...]}
def claim_write(db, *, account_id, exchange, tradingsymbol, product, side, quantity,
                purpose: str, client_order_ref: str, source: str) -> str          # returns claim_id
def mark_claim(db, claim_id, *, state, broker_order_id=None, broker_status=None,
               filled_quantity=None, fills_accounted_quantity=None) -> None
def open_claims(db, *, account_id, exchange, tradingsymbol, product) -> list[dict]
```

`place_order` gains `purpose: str = "other"` and `claim_source: str = "orders_service"` kwargs. Before any
broker call, in one transaction under `pg_advisory_xact_lock(hashtextextended('coord:'||account||':'||exchange||':'||symbol||':'||product,0))`:
- refuse if any claim on the coordinate is `pending`/`unknown`, or `terminal` with `fills_accounted_quantity < filled_quantity`;
- if `purpose == "reduction"` also refuse on `placed`/`working` claims;
- insert the claim `pending` and commit.

`account_id` comes from the Kite session's broker user id (the caller's attribution account when present, else
`kite.profile` cached per session in `backend/broker_api/session`). Tag: attribution `client_order_ref` when a
session is attributed; otherwise the request tag; if neither, generate `KA` + 8 hex (existing behaviour) and use it.

After the send: accepted → `placed` + id; `BrokerOrderRejected` or HTTP 400/401/403/404/422 → `rejected`;
any other failure → `unknown`. Order runtime (`order_runtime.py`, where projection status changes and
`sync_dirty_orders` inserts fills) updates the claim by `broker_order_id`: OPEN-like → `working`; COMPLETE /
REJECTED / CANCELLED → `terminal` with `filled_quantity`; after fills insert,
`fills_accounted_quantity = SUM(order_trade_fills.quantity)` for that order. An `unknown` claim becomes `placed`
when an order with its tag appears (tag lookup in the order runtime's order-book poll, and in the executor).

- [ ] PG tests (`tests/broker_api/orders/test_admission_postgres.py`): unknown claim blocks entry and reduction;
  working claim blocks reduction, not entry; terminal unaccounted blocks both, accounted frees; two concurrent
  `place_order` reductions on one coordinate (asyncio.gather, fake Kite) → exactly one broker call; rejected
  frees; claim inserted before the fake Kite is called (fake asserts row exists).
- [ ] Run new file + `tests/broker_api/orders/` files that import `OrdersService` (cap at 4 most relevant).

### Task 4: models, fresh positions, sizing (model: fastgo)

**Produces** (`backend/execution/reduction/models.py`): `ReductionTarget`, `ReductionAuthority`,
`ReductionResult` exactly as spec §5; plus

```python
@dataclass(frozen=True)
class BrokerPosition:
    exchange: str; tradingsymbol: str; instrument_token: int; product: str
    quantity: int; day_buy_quantity: int; day_sell_quantity: int

async def read_positions(kite) -> dict[tuple[str, str, str], BrokerPosition]   # key (exchange, symbol, product)
class PositionsUnavailable(Exception)

@dataclass(frozen=True)
class Sizing:
    outcome: Literal["send", "noop", "mismatch", "sign_changed", "sub_lot"]
    quantity: int        # abs, > 0 only for "send"
    side: str | None     # BUY | SELL
    reason: str

def size_reduction(*, remaining_target: int | None, own: int, broker: int, original_side: str | None,
                   lot_size: int, attributed: bool) -> Sizing
```

`read_positions`: `await asyncio.to_thread(kite.positions)`; payload not a dict with a list `net` → raise
`PositionsUnavailable`; a row missing quantity/exchange/symbol/product → raise. Never returns "flat" on error.

Sizing rules (spec §7.2), table-tested in `tests/execution/reduction/test_sizing.py`:

| remaining | own | broker | orig | lot | attributed | → |
|---|---|---|---|---|---|---|
| None | 10 | 10 | None | 1 | T | send 10 SELL |
| None | 10 | 4 | None | 1 | T | send 4 SELL |
| 4 | 10 | 10 | None | 1 | T | send 4 SELL |
| 2 | 10 | 10 | SELL | 1 | T | send 2 SELL |
| None | 0 | 10 | None | 1 | T | noop |
| None | 10 | 0 | None | 1 | T | noop |
| None | 10 | -3 | None | 1 | T | mismatch |
| None | -50 | -50 | None | 50 | T | send 50 BUY |
| None | -75 | -75 | None | 50 | T | send 50 BUY |
| None | -25 | -25 | None | 50 | T | sub_lot |
| None | — | 7 | None | 1 | F | send 7 SELL (own := broker) |
| 5 | 10 | -2 | SELL | 1 | T | mismatch |
| 5 | 3 | 3 | BUY | 1 | T | sign_changed |

- [ ] Write table test + positions tests (malformed payload raises; good payload keys correctly) → FAIL → implement → PASS.

### Task 5: executor, store, recovery (model: sol62)

**Produces:**

```python
class ReductionExecutor:
    def __init__(self, *, session_factory, kite_for_account, orders_service, attribution_service,
                 clock=..., sleep=..., alert=alert_owner_nowait, catalog=InstrumentCatalog): ...
    async def reduce(self, target: ReductionTarget, authority: ReductionAuthority) -> ReductionResult
    async def recover(self) -> dict[str, int]      # called every 15 s and at startup
```

Store (`store.py`): `open_or_resume(target, authority) -> OperationRow` (fingerprint = sha256 of target +
authority kind; existing chain with other fingerprint → `REDUCTION_FINGERPRINT_MISMATCH`),
`record_order(op_id, round_no, slice_no, claim_id, tag, qty)`, `update_order(...)`, `finish(op_id, state, ...)`.

Loop: exactly spec §7 steps 1–9 and §7.3 retry classes. Notes binding the implementer:
- Lot and freeze qty from `InstrumentCatalog` by token; missing → `blocked` with reason `INSTRUMENT_METADATA_MISSING`.
- Step 2 broker open orders: `await asyncio.to_thread(kite.orders)`; working statuses list from spec §7 step 2.
  Own same-strategy entry orders are cancelled via `OrdersService.cancel_order(..., priority="reduction")`, then
  wait (poll `order_history` 1 s, ≤ 15 s) for any terminal status.
- Step 3 catch-up: compare `day_sell_quantity` (closing SELL) or `day_buy_quantity` (closing BUY) with the sum of
  this account+coordinate's `kite_write_claims.fills_accounted_quantity` for today in that side; position row must
  be ≥; else re-read 3× over 3 s, then `blocked` `POSITIONS_LAGGING`.
- Step 6 send: `OrdersService.place_order(kite, PlaceOrderRequest(variety=regular, order_type=MARKET,
  market_protection=-1, product, exchange, tradingsymbol, transaction_type, quantity, tag=<RX+10 hex>,
  attribution=<server-built when strategy_id>), corr_id, idempotency_key=<op_id:round:slice>,
  session_id=<real system session id when attributed, else None>, purpose="reduction", claim_source="reduction")`.
- Step 6 unknown outcome: tag lookup `kite.orders()` every 2 s ≤ 10 s; found → `mark_claim(placed)`; else op
  `uncertain` + `alert(key=f"reduction:uncertain:{op_id}")`.
- Step 7 terminal wait: `order_history` 1 s ≤ 30 s; still OPEN → cancel (priority reduction), wait for any terminal.
- Step 8 accounting: call `OrderEventRuntime.sync_dirty_orders` for this order (or the order-trades ingest it
  uses) until `fills_accounted_quantity == filled_quantity`; then
  `StrategyAttributionService.publish(account_id, strategy_id, "live")`; store returned version as
  `ledger_version`; set `accounting_complete`.
- Every exit path writes the operation state before returning. Alerts on `blocked`, `uncertain`, `exhausted`,
  `mismatch`, `sign_changed`.
- `recover()`: spec §7.5. Background loop in `backend/app/background.py` every 15 s with `heartbeat("reduction_executor")`.

Tests (`tests/execution/reduction/test_executor_postgres.py`) with a scripted `FakeKite`
(`positions`, `orders`, `order_history`, `order_trades`, `place_order`, `cancel_order`, each scriptable per call):
- full fill → `closed`, one order, publish called once, `accounting_complete`.
- partial 6/10 COMPLETE-partial then remainder resting OPEN → cancel at 30 s → CANCELLED → round 2 sends 4 → closed.
- cancel races to COMPLETE → no round 2.
- sync `InputException` margin → `blocked`, no retry; 3 retryable rounds failing → `exhausted`, alert once.
- 429 → backoff, same round, succeeds.
- lost response, order appears at 4 s → adopted, one order total.
- lost response, never appears → `uncertain`, no second `place_order`; `recover()` later finds the tag → adopted.
- crash after claim insert (raise after `claim_write`) → `recover()` does tag lookup; no resend.
- positions lag → re-read then proceed; lag persists → `blocked POSITIONS_LAGGING`.
- slicing: qty 1800 with freeze 900 → two slices, both claims created before first send.
- same operation called twice concurrently → one chain, one order. Different fingerprint → 409.
- Sep 30 shape: attributed ITC MIS +1, stopped run, `reduce(close fully)` → one SELL 1, book publishes 0.

### Task 6: ordering + account close (model: sol62)

**Produces:**

```python
def phase_of(position: BrokerPosition, catalog) -> Literal[1, 2, 3]   # 1 short option, 2 fut/equity, 3 long option
def per_strategy_hedge_block(target: ReductionTarget, account_positions, catalog) -> str | None  # reason or None
class AccountClose:
    async def preview(self, *, account_id) -> dict   # targets by phase, orders to cancel, offsetting books, confirm_token
    async def run(self, *, account_id, confirm_token, actor, reason) -> dict
```

`POST /api/platform/account-close` body `{confirm_token, reason}` (owner session), `GET …/account-close/preview`.
`confirm_token` = sha256 of the preview content, valid 120 s. `run`: close entry lanes
(`update_live_settings` all false, actor, reason), cancel open orders on the target coordinates, then phase 1 →
2 → 3; within a phase, for each coordinate: strategy books first (each its own `reduce` with strategy/run), then
residual (`strategy_id=None`). Strategy books whose sum is 0 while broker is 0 (offsetting) → listed + alert, no
order. A phase-1 failure blocks later phases for that underlying (report says which).

`per_strategy_hedge_block`: target is a long option, a future or equity, and any open SHORT option exists on the same
underlying in Kite positions (any owner, any expiry) not closed earlier in the same operation → reason
`HEDGE_PROTECTS_OPEN_SHORT`. Executor calls it at step 4 for `authority.kind` other than `account_close`.

Tests: short CE + long CE hedge + manual stock: phases order 1,2,3, hedge sent only after short closed and accounted;
short close `exhausted` → no hedge order; +10/−10 books → alert, no order; per-strategy long-option close with an open
short of another strategy → `blocked HEDGE_PROTECTS_OPEN_SHORT`; confirm token stale → 409.

### Task 7: owner flatten and owner option exit use the executor (model: sol62)

- `_close_non_option_book` (`owner_actions.py:3096`), live branch only: after the canonical non-option book selection
  and existing preflight/cancel, for each book leg call `executor.reduce(ReductionTarget(..., strategy_id, run_id of
  the latest bound run, target_qty=None), ReductionAuthority(kind="owner_flatten", operation_id=<flatten op id>, ...))`.
  Map `closed|noop` → book complete; `working|partial` → manifest stays in progress (resume continues the same
  operation ids); `blocked|uncertain|exhausted|mismatch|sign_changed` → manifest blocked with the result detail.
  Paper branch unchanged. Remove the target-zero plan build from the live branch only.
- Owner option exit (`option_run_repair.py:458-570`): replace the live `place_orders` callback with one that calls
  `executor.reduce` per leg in the order the staged engine gives, returning the same ack shape
  (`{leg_ref: order_id(s)}`), so staged role/claim/leg mapping is unchanged.
- Tests: extend the existing owner-actions flatten tests (`grep -rl "_close_non_option_book\|owner-actions/flatten" tests/`):
  live flatten calls executor once per book leg with `owner_flatten` authority; no plan/reservation/approval rows
  created; resume after `working` reuses the operation id; paper path unchanged. Option: short closed before long.

### Task 8: kill switch uses account close (model: sol62)

- `KillSwitchService._start` (`kill_switch.py`): after stopping jobs and closing lanes, call
  `AccountClose.run` with an internally generated confirm (owner already confirmed the kill switch). Strategy targets
  recorded today stay as the report; the physical work is account close. Resume re-asserts lane closure and job stop
  before resuming account close (idempotent by operation ids).
- Tests: extend kill-switch tests: manual-only position gets closed; resume after crash does not double-send
  (fake Kite counts); lanes closed again on resume.

### Binding amendments from the Task 4 review (Tasks 5, 6, 7, 8)

1. **Holdings are not positions.** Kite moves settled CNC shares to `holdings()`, which this release never reads (owner
   decision Q2). When the strategy book is nonzero and the broker position is absent or 0, the executor result is `noop`
   for sending, but Task 7 must NOT mark the book complete. Manifest item is `blocked` with reason
   `BROKER_POSITION_ABSENT`; for CNC the message says the shares may be in holdings and must be sold in Kite.
   Only `noop` with an own book of 0 counts as complete.
2. **A negative CNC quantity is a sale of holdings, not a short.** The executor never sends a BUY for product CNC:
   `blocked`, reason `CNC_NEGATIVE_IS_HOLDING_SALE`. Account close and the kill switch list such rows as "nothing to
   close" and send nothing. Test: account with CNC -10 only -> zero orders.
3. **MCX is refused.** Kite reports MCX quantity in lots while the catalog lot size may be in units. Exchange `MCX` ->
   `blocked`, reason `EXCHANGE_NOT_SUPPORTED`, with an alert. Never size it by guess. Other exchanges without verified
   unit rules (CDS, BCD, NCO) are refused the same way. Supported: NSE, BSE, NFO, BFO.
4. Account close reports every row it did not close with its reason, and is `complete` only if none is open.

5. **No freeze quantity exists** in our data. NFO and BFO reductions use Kite autoslice, one claim per round, children tracked by
   `kite_write_claim_orders`. This replaces every "slice ourselves" rule above and in the spec.
6. Placement is allowed only on the system account (owner decision 2026-12-07: one account).

---

## Orchestrator-only

- Worktrees: Tasks 1→2→3 sequential in `a1-core` (sol62); Task 4 parallel in `a1-sizing` (fastgo), merged before Task 5;
  Tasks 5→6→7→8 sequential in `a1-core`.
- After review: run `tests/strategies/`, `tests/execution/`, `tests/broker_api/orders/` once.
- Owner yes → deploy; owner live certification on a market day (buy 1 ITC by hand, Flatten from app via a
  strategy-owned 1-share position, then account close on 1 manual share).

## Self-review

- Spec §5 components → tasks 2 (writer), 3 (admission), 4 (positions/sizing), 5 (store/executor/recovery),
  6 (ordering/account close), 7 (owner flatten/options), 8 (kill switch). §6 data → task 1. I1 → task 3 + 5;
  I2/I3 → task 4 + 5; I4 → task 5; I5 → task 6.
- Generic protection, hosted reductions, MIS → Release A2 (separate plan).
- GTT placement is not routed through admission (out of scope; noted for A2 review).
- Worker raw live entries (single order / basket) are not readiness-gated in R0 (no exposure classification at that seam). Task 3 admission must call `trading_readiness.entry_gate()` for `purpose="entry"` sends and refuse with 503 `LIVE_ENTRY_NOT_READY`; worker routes classify a leg as `reduction` when the run's attributed position on that coordinate has the opposite sign and |qty| <= |position|, else `entry`.

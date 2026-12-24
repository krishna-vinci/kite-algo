"""Owner-confirmed, phased reduction of the system account."""

import asyncio
import hashlib
import hmac
import json
import logging
from collections import defaultdict
from datetime import datetime, timedelta

from fastapi import HTTPException

from backend.app.auth import _jwt_secret
from backend.broker_api.orders.admission import CoordinateWorking, TERMINAL_ORDER_STATUSES
from backend.platform.settings import LIVE_LANE_KEYS, update_live_settings
from backend.strategies.market_session import IST

from .account_close_store import AccountCloseStore, linked_owner_override
from .account_close_gtt import classify, covered_quantities
from .executor import PROTECTIVE_ORDER_TYPES, ReductionBlocked, _WORKING_STATUSES
from .metadata import MetadataMissing, SUPPORTED_EXCHANGES
from .models import ReductionAuthority, ReductionTarget
from .ordering import attributable_quantities, next_reduction_attempt, phase_of
from .positions import PositionsUnavailable, read_positions
from .recovery import lock_operation
from .sizing import size_reduction, unreserved_quantity

logger = logging.getLogger(__name__)

_ACTIVE = {"open", "working"}
_CHILD_PENDING = _ACTIVE | {"partial", "uncertain"}
_DONE = {"closed", "noop", "blocked", "unsupported", "exhausted"}
_COORDINATE = ("exchange", "tradingsymbol", "product")
_ORDER_FIELDS = (*_COORDINATE, "order_id", "instrument_token", "transaction_type", "order_type", "status",
                 "quantity", "filled_quantity", "pending_quantity", "cancelled_quantity", "price",
                 "trigger_price", "variety", "parent_order_id", "tag", "tags", "validity", "disclosed_quantity")
_REASONS = {
    "ACCOUNT_NOT_RECONCILED": "The original system trading account cannot be verified.",
    "MARKET_CLOSED": "The exchange is closed. No order was placed for a later session.",
    "BROKER_OUTCOME_UNKNOWN": "Kite has not confirmed the earlier order. Verify the order in Kite.",
    "ACCOUNT_CLOSE_ENDED": "The account close has ended. Any previously sent orders are still being reconciled.",
    "OPERATION_STALE": "This confirmation is from an earlier trading day. Review and confirm a fresh preview.",
    "INSTRUMENT_METADATA_MISSING": "The instrument identity or lot size could not be verified.",
    "CNC_NEGATIVE_IS_HOLDING_SALE": "This is a CNC holding sale. There is nothing to buy back.",
    "HOLDINGS_NOT_TOUCHED": "Kite reports no open position. Check settled holdings separately in Kite.",
    "EXCHANGE_NOT_SUPPORTED": "This exchange is outside the supported reduction exchanges. Handle it in Kite.",
    "HEDGE_PROTECTS_OPEN_SHORT": "A short option on this underlying did not close and still needs its hedge.",
    "OPTION_BACKUP_STOP_UNRESOLVED": "Verify outstanding Kite option alerts, orders and fills.",
    "UNKNOWN_HEDGE": "An open instrument could not be identified, so long option hedges were kept in place.",
    "COORDINATE_WORKING": "Earlier broker work still needs a confirmed and accounted outcome.",
    "POSITION_REMAINS": "Kite still shows exposure or working orders. Review the rows and confirm a fresh preview.",
    "HOLDING_ORDER": "Order on holdings, not touched.",
    "UNKNOWN_ORDER_STATUS": "Kite returned an unknown order status on this coordinate. Check the order in Kite.",
    "PHASE_TIMED_OUT": "The phase timed out. Review the remaining position and confirm a new close.",
    "ROW_FAILED": "This coordinate could not be processed. Check its orders and position in Kite.",
    "UNAPPROVED_ORDER": "A working order differs from the confirmed preview. Review it in Kite.",
    "STRATEGY_BOOK_UNAVAILABLE": "The platform could not verify the strategy book or its live run.",
    "STRATEGY_RUN_NOT_BOUND": "The approved strategy run is no longer bound to this live account.",
    "POSITION_FLAT": "Kite confirms the broker position is flat.",
    "ORPHAN_ORDERS_CANCELLED": "The confirmed working orders were settled on this flat coordinate.",
    "NO_POSITION": "There was no broker position to close.",
    "POSITIONS_UNAVAILABLE": "Kite did not return verifiable positions. Check the remainder in Kite.",
    "POSITIONS_CHANGED": "The position changed direction or instrument. Confirm a fresh preview.",
    "SUB_LOT": "The broker position cannot be closed in a valid lot.",
    "BROKER_REJECTED": "Kite rejected the reduction. Review the order and remaining position in Kite.",
    "GTT_CANCEL_FAILED": "A GTT that could add exposure was not cancelled. Cancel it in Kite now.",
    "REDUCTION_ROUND_LIMIT": "Three reduction rounds ended with a remainder. Review it in Kite.",
}


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def confirmation(preview, account, actor, timestamp, secret):
    expiry = int(timestamp) + 120
    approved = {key: value for key, value in preview.items() if key not in {"gtts", "gtt_warning"}}
    message = _json([account, actor, expiry, approved]).encode()
    return f"{expiry}." + hmac.digest(secret.encode(), message, hashlib.sha256).hex()


def confirmed(token, preview, account, actor, timestamp, secret):
    expiry, dot, signature = token.partition(".")
    if not dot or not expiry.isascii() or not expiry.isdecimal() or len(expiry) > 12 or len(signature) != 64:
        return False
    end = int(expiry)
    if not timestamp <= end <= int(timestamp) + 120:
        return False
    return hmac.compare_digest(token.encode(), confirmation(preview, account, actor, end - 120, secret).encode())


def _coordinate(row):
    return tuple(row[key] for key in _COORDINATE)


def _key(row):
    return _json(_coordinate(row))


def _order(row):
    return {field: row.get(field) for field in _ORDER_FIELDS}


def _holding_order(order, quantity):
    return not quantity and order["product"] == "CNC" and order.get("transaction_type") == "SELL"


def _supported_position(row):
    return row.quantity and row.exchange in SUPPORTED_EXCHANGES and not (row.product == "CNC" and row.quantity < 0)


def _reason(code):
    return _REASONS.get(code, "The platform could not safely finish this coordinate. Check orders and positions in Kite.")


class AccountCloseService:
    def __init__(self, executor, *, secret=_jwt_secret, lane_update=update_live_settings):
        self.executor = executor
        self.store = AccountCloseStore(executor.store.session_factory)
        self.clock = executor.clock
        self.secret = secret
        self.lane_update = lane_update
        self._tasks = set()
        self._stopping = False

    def day(self):
        return self.clock().astimezone(IST).date()

    async def _account(self):
        account = await asyncio.to_thread(self.executor._system_account)
        if not account:
            raise HTTPException(503, "KITE_SESSION_UNAVAILABLE")
        return account

    async def _positions(self, kite):
        try:
            return await read_positions(kite)
        except PositionsUnavailable as exc:
            raise ReductionBlocked("POSITIONS_UNAVAILABLE") from exc

    async def _read_gtts(self, kite):
        gtts = await asyncio.to_thread(kite.get_gtts)
        if not isinstance(gtts, list) or any(
            not isinstance(row, dict) or not row.get("id") or not isinstance(row.get("status"), str)
            or not row["status"] or ("condition" in row and not isinstance(row["condition"], dict))
            or ("orders" in row and not isinstance(row["orders"], list))
            for row in gtts
        ):
            raise ValueError("invalid GTT response")
        rows = [{key: value for key, value in row.items() if key in {"id", "status", "type", "condition", "orders"}}
                for row in gtts]
        return sorted(rows, key=_json)

    async def _gtts(self, kite):
        try:
            return await self._read_gtts(kite), "Protective sell GTTs on holdings stay active in Kite. Other active GTTs are cancelled."
        except Exception:
            return [], "GTTs could not be read, check them in Kite."

    async def _stop_gtts(self, op, kite):
        """Cancel active GTTs that could add exposure; keep sells covered by holdings. Idempotent per operation."""
        if op["progress"].get("gtt_done"):
            return
        try:
            gtts = await self._read_gtts(kite)
        except Exception:
            logger.warning("GTTs could not be read during account close", exc_info=True)
            await self._save(op, {"gtt_done": True, "gtt_unread": True})
            return
        active = [row for row in gtts if row["status"] == "active"]
        cancelled, kept, failed = [], [], []
        if active:
            try:
                holdings = await asyncio.to_thread(kite.holdings)
                if not isinstance(holdings, list):
                    raise ValueError("invalid holdings response")
                cancel, keep = classify(active, covered_quantities(holdings, await self._positions(kite)))
            except Exception:
                logger.warning("Holdings could not be read to classify GTTs", exc_info=True)
                cancel, keep = [], []
                failed = [{"id": row["id"], "symbol": None, "reason": "holdings_unreadable"} for row in active]
            kept = keep
            for item in cancel:
                try:
                    await asyncio.to_thread(kite.delete_gtt, item["id"])
                    cancelled.append(item)
                except Exception:
                    logger.warning("GTT %s could not be cancelled", item["id"], exc_info=True)
                    failed.append(item)
        # A retry only sees GTTs still active; keep the ones an earlier attempt already cancelled.
        cancelled = list(op["progress"].get("gtt_cancelled") or []) + cancelled
        await self._save(op, {"gtt_done": not failed, "gtt_cancelled": cancelled, "gtt_kept": kept,
                              "gtt_failed": failed})

    async def _manifest(self, kite, account):
        positions, orders, books, (gtts, gtt_warning) = await asyncio.gather(
            self._positions(kite), self.executor._orders(kite),
            asyncio.to_thread(self.store.books, account), self._gtts(kite),
        )
        working = defaultdict(list)
        attributed = defaultdict(list)
        for row in sorted(orders, key=lambda item: item["order_id"]):
            if row["status"] not in TERMINAL_ORDER_STATUSES:
                working[_coordinate(row)].append(_order(row))
        for row in books:
            attributed[_coordinate(row)].append(row)
        rows = []
        for coordinate in sorted(positions.keys() | working.keys() | attributed.keys()):
            position = positions.get(coordinate)
            quantity = position.quantity if position else 0
            current_orders, current_books = working[coordinate], attributed[coordinate]
            if not quantity and not current_orders and not current_books:
                continue
            token = position.instrument_token if position else (
                current_orders[0].get("instrument_token") if current_orders else current_books[0]["instrument_token"]
            )
            row = dict(zip(_COORDINATE, coordinate), instrument_token=token, quantity_at_start=quantity,
                       orders=current_orders, books=current_books, phase=0, underlying=None, lot_size=None,
                       state="open", code="", offset=0, targets=[])
            if row["exchange"] not in SUPPORTED_EXCHANGES:
                row.update(state="unsupported", code="EXCHANGE_NOT_SUPPORTED")
            elif row["product"] == "CNC" and quantity < 0:
                row.update(state="noop", code="CNC_NEGATIVE_IS_HOLDING_SALE")
            elif quantity:
                try:
                    instrument = await self.executor.metadata.resolve(kite, token, row["exchange"], row["tradingsymbol"])
                    row.update(phase=phase_of(position, instrument), underlying=instrument.underlying_key,
                               lot_size=instrument.lot_size)
                except MetadataMissing:
                    row.update(state="blocked", code="INSTRUMENT_METADATA_MISSING")
            elif not current_orders:
                code = "HOLDINGS_NOT_TOUCHED" if row["product"] == "CNC" and current_books else "NO_POSITION"
                row.update(state="noop", code=code)
            if row["state"] not in {"unsupported", "noop"} and any(
                order["status"] not in _WORKING_STATUSES for order in current_orders
            ):
                row.update(state="blocked", code="UNKNOWN_ORDER_STATUS")
            assigned, row["offset"], retained = attributable_quantities(current_books, quantity)
            row["retained_books"] = retained
            row["targets"] = [dict(strategy_id=book["strategy_id"], run_id=book["run_id"], quantity=qty)
                              for book, qty in assigned]
            if quantity and row["state"] == "open" and (
                any(book["instrument_token"] != token or book["unresolved_reason"]
                    for book in current_books)
                or any(not book["run_id"] for book, _ in assigned)
                or len({book["strategy_id"] for book in current_books}) != len(current_books)
            ):
                row.update(state="blocked", code="STRATEGY_BOOK_UNAVAILABLE")
            rows.append(row)
        return {"rows": rows, "gtts": gtts, "gtt_warning": gtt_warning}

    def _preview(self, manifest, account, actor):
        return {**manifest, "account_id": account,
                "confirm_token": confirmation(manifest, account, actor, self.clock().timestamp(), self.secret())}

    async def preview(self, actor):
        account = await self._account()
        try:
            kite = await self.executor._kite({"account_id": account})
            return self._preview(await self._manifest(kite, account), account, actor)
        except ReductionBlocked as exc:
            raise HTTPException(503, str(exc)) from exc
        except Exception as exc:
            logger.exception("Account-close preview unavailable")
            raise HTTPException(503, "ACCOUNT_CLOSE_PREVIEW_UNAVAILABLE") from exc

    def _response(self, op):
        progress = op["progress"]
        rows = []
        for approved in op["manifest"]["rows"]:
            current = progress.get(_key(approved), {})
            code = current.get("code", approved["code"])
            reason = _reason(code) if code else "Waiting for the coordinate's phase."
            if approved["offset"]:
                reason += f" {approved['offset']} units of opposing strategy books were reserved on each side."
            rows.append(dict(symbol=approved["tradingsymbol"], exchange=approved["exchange"],
                             product=approved["product"], quantity_at_start=approved["quantity_at_start"],
                             quantity_left=current.get("left", approved["quantity_at_start"]),
                             state=current.get("state", approved["state"]), reason=reason, reason_code=code or None))
        return dict(operation_id=op["operation_id"], account_id=op["account_id"], state=op["state"],
                    complete=op["state"] == "complete", rows=rows, phase=progress.get("phase", 0),
                    gtts=op["manifest"]["gtts"], gtt_warning=op["manifest"]["gtt_warning"],
                    gtts_cancelled=progress.get("gtt_cancelled", []), gtts_kept=progress.get("gtt_kept", []),
                    gtts_failed=progress.get("gtt_failed", []),
                    awaiting_settlement=progress.get("awaiting_settlement", False),
                    reason_code=progress.get("code") or None,
                    reason=_reason(progress["code"]) if progress.get("code") else None)

    def snapshot(self, operation_id):
        op = self.store.get(operation_id)
        return self._response(op) if op is not None else None

    async def status(self, operation_id):
        response = await asyncio.to_thread(self.snapshot, operation_id)
        if response is None:
            raise HTTPException(404, "ACCOUNT_CLOSE_NOT_FOUND")
        return response

    async def start_internal(self, actor, reason, *, link, expected_account=None):
        """Start the already-confirmed kill switch or durably adopt an open close."""
        account = await self._account()
        if expected_account is not None and account != expected_account:
            raise HTTPException(409, "ACCOUNT_NOT_RECONCILED")
        for _ in range(25):
            async with lock_operation(self.store.session_factory, f"account-close:{account}") as lock:
                op = await asyncio.to_thread(self.store.active, account)
                if op is not None:
                    await asyncio.to_thread(link, None, op["operation_id"], account)
                    if lock is None:
                        return self._response(op)
                elif lock is not None:
                    kite = await self.executor._kite({"account_id": account})
                    manifest = await self._manifest(kite, account)
                    manifest["authority_kind"] = "kill_switch"
                    await lock.fetchval("SELECT 1")
                    op = await asyncio.to_thread(self.store.create, account, actor, reason, self.day(), manifest,
                                                 self.clock(), on_create=link)
                if op is not None:
                    return await self._drive(op, lock)
            await asyncio.sleep(0.2)
        raise HTTPException(409, "ACCOUNT_CLOSE_CONFIRMATION_IN_PROGRESS")

    async def continue_internal(self, operation_id, *, recovering=False):
        await self._recover_one(operation_id, throttle_old=recovering)
        return await self.status(operation_id)

    async def retire_internal(self, operation_id):
        """Release the active account slot while retaining reconciliation of its orders."""
        await asyncio.to_thread(self.store.retire, operation_id, self.clock())

    @staticmethod
    def _open_working_orders(orders, positions):
        return [row for row in orders if row["status"] not in TERMINAL_ORDER_STATUSES
                and row["exchange"] in SUPPORTED_EXCHANGES
                and not (row["status"] in _WORKING_STATUSES and _holding_order(
                    row, positions[_coordinate(row)].quantity if _coordinate(row) in positions else 0
                ))]

    async def live_remainder(self, expected_account=None):
        """Fresh completion/retry evidence, scoped to the same system account."""
        account = await self._account()
        if expected_account is not None and account != expected_account:
            raise HTTPException(409, "ACCOUNT_NOT_RECONCILED")
        kite = await self.executor._kite({"account_id": account})
        positions, orders = await asyncio.gather(self._positions(kite), self.executor._orders(kite))
        open_positions = [
            dict(symbol=row.tradingsymbol, exchange=row.exchange, product=row.product, quantity_left=row.quantity)
            for row in positions.values() if _supported_position(row)
        ]
        working = self._open_working_orders(orders, positions)
        working_ids = {row["order_id"] for row in working}
        holdings = [row["order_id"] for row in orders if row["order_id"] not in working_ids
                    and row["status"] in _WORKING_STATUSES and _holding_order(
                        row, positions[_coordinate(row)].quantity if _coordinate(row) in positions else 0
                    )]
        unsettled = await asyncio.to_thread(self.store.unsettled, account, ignored_orders=holdings)
        return {"positions": open_positions, "orders": working, "unsettled": unsettled}

    async def _save(self, op, changes, *, state=None):
        await asyncio.to_thread(self.store.save, op["operation_id"], self.clock(), changes, state=state)
        op["progress"].update(changes)

    def _track(self, callback, *args):
        if self._stopping:
            raise HTTPException(503, "ACCOUNT_CLOSE_STOPPING")
        task = asyncio.create_task(callback(*args))
        self._tasks.add(task)

        def finished(task):
            self._tasks.discard(task)
            if not task.cancelled() and task.exception():
                exc = task.exception()
                logger.error("Account-close task failed", exc_info=(type(exc), exc, exc.__traceback__))

        task.add_done_callback(finished)
        return task

    async def _tracked(self, callback, *args):
        return await asyncio.shield(self._track(callback, *args))

    async def stop(self, timeout=10):
        self._stopping = True
        if self._tasks:
            _, pending = await asyncio.wait(tuple(self._tasks), timeout=timeout)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    async def start(self, actor, token, reason):
        return await self._tracked(self._start, actor, token, reason)

    async def submit(self, actor, token, reason):
        accepted = asyncio.get_running_loop().create_future()

        async def background():
            try:
                result = await self._start(actor, token, reason, accepted)
                if not accepted.done():
                    accepted.set_result(result)
            except BaseException as exc:
                if not accepted.done():
                    accepted.set_exception(exc)
                else:
                    raise

        self._track(background)
        result = await asyncio.shield(accepted)
        return {key: result[key] for key in ("operation_id", "state")}

    async def active(self):
        op = await asyncio.to_thread(self.store.active, await self._account())
        if op is None:
            raise HTTPException(404, "ACCOUNT_CLOSE_NOT_FOUND")
        return self._response(op)

    async def _start(self, actor, token, reason, accepted=None):
        account = await self._account()
        for _ in range(25):
            response = await self._try_start(account, actor, token, reason, accepted)
            if response is not None:
                return response
            await asyncio.sleep(0.2)
        raise HTTPException(409, "ACCOUNT_CLOSE_CONFIRMATION_IN_PROGRESS")

    async def _try_start(self, account, actor, token, reason, accepted):
        async with lock_operation(self.store.session_factory, f"account-close:{account}") as lock:
            active = await asyncio.to_thread(self.store.active, account)
            if active:
                return self._response(active)
            if lock is None:
                return None
            try:
                kite = await self.executor._kite({"account_id": account})
                manifest = await self._manifest(kite, account)
            except ReductionBlocked as exc:
                raise HTTPException(503, str(exc)) from exc
            except Exception as exc:
                raise HTTPException(503, "ACCOUNT_CLOSE_PREVIEW_UNAVAILABLE") from exc
            if not confirmed(token, manifest, account, actor, self.clock().timestamp(), self.secret()):
                raise HTTPException(409, detail={"code": "ACCOUNT_CLOSE_PREVIEW_CHANGED",
                                                 "preview": self._preview(manifest, account, actor)})
            await lock.fetchval("SELECT 1")
            op = await asyncio.to_thread(self.store.create, account, actor, reason, self.day(), manifest, self.clock())
            if accepted is not None:
                accepted.set_result(self._response(op))
            return await self._drive(op, lock)

    async def recover(self):
        if self._stopping:
            return
        ids = await asyncio.to_thread(self.store.active_ids, self.clock(), self.day())
        for operation_id in ids:
            try:
                await self._tracked(self._recover_one, operation_id)
            except Exception:
                logger.exception("Could not recover account close %s", operation_id)

    async def _recover_one(self, operation_id, *, throttle_old=False):
        op = await asyncio.to_thread(self.store.get, operation_id)
        async with lock_operation(self.store.session_factory, f"account-close:{op['account_id']}") as lock:
            if lock is not None:
                op = await asyncio.to_thread(self.store.get, operation_id)
                recently_checked = (throttle_old and op["trading_day"] != self.day()
                                    and self.clock() - op["updated_at"] < timedelta(minutes=10))
                if op["state"] in _ACTIVE and not recently_checked:
                    await self._drive(op, lock)
                elif op["progress"].get("settlement_pending") and not recently_checked:
                    await self._settle_retired(op, lock)

    async def _settle_retired(self, op, lock):
        rows = []
        for row in op["manifest"]["rows"]:
            progress = op["progress"].get(_key(row), {})
            if progress.get("steps") or progress.get("cancelling"):
                rows.append(row)
        if not rows:
            await self._save(op, {"settlement_pending": False})
            return
        await self._save(op, {})
        kite = await self.executor._retry_reads(self.executor._kite, op)

        async def verify_lock():
            await lock.fetchval("SELECT 1")

        pending = False
        for row in rows:
            try:
                await self._drive_row(op, row, kite, verify_lock, True, "", None)
                progress = op["progress"].get(_key(row), {})
                pending |= bool(progress.get("cancelling"))
                for step in progress.get("steps", {}).values():
                    child = await asyncio.to_thread(self.store.child, step["authority_id"])
                    pending |= bool(child and (child["state"] in _CHILD_PENDING or not child["accounting_complete"]))
            except Exception:
                logger.exception("Could not settle retired account-close row %s", _coordinate(row))
                pending = True
        await self._save(op, {"settlement_pending": pending})

    async def _drive(self, op, lock):
        account_id = op["account_id"]
        await self._save(op, {}, state="working")
        try:
            kite = await self.executor._retry_reads(self.executor._kite, op)
        except ReductionBlocked as exc:
            await self._save(op, {"code": str(exc)})
            return self._response({**op, "state": "working"})

        stale = op["trading_day"] != self.day()
        if not stale and not op["progress"].get("lanes_closed"):
            await lock.fetchval("SELECT 1")
            now = self.clock()

            def mark_closed(db):
                if linked_owner_override(db, op["operation_id"]):
                    raise ReductionBlocked("ACCOUNT_CLOSE_ENDED")
                self.store.save_lanes_closed(db, op["operation_id"], now)

            await asyncio.to_thread(
                self.lane_update, {lane: False for lane in LIVE_LANE_KEYS}, actor_id=f"account-close:{op['actor']}",
                reason=op["reason"], session_factory=self.store.session_factory, now=now,
                on_write=mark_closed,
            )
            op["progress"]["lanes_closed"] = True
        from backend.options.execution.durable_store import DurableOptionRunStore
        from backend.options.protection.backup_stop import backup_stop_exit_candidates, backup_symbols, cancel_backup_stops

        blocked_symbols = set()
        inventory_unknown = False
        try:
            factory = self.store.session_factory
            runs = DurableOptionRunStore(session_factory=factory)
            run_ids = await asyncio.to_thread(backup_stop_exit_candidates, factory, account_id=account_id)
            for run_id in run_ids:
                if stale or not await asyncio.to_thread(cancel_backup_stops, run_id, kite, session_factory=factory):
                    run = await asyncio.to_thread(runs.get_run, run_id)
                    blocked_symbols.update(leg["tradingsymbol"] for leg in run.legs)
                    for stop in run.metadata["backup_stops"].values():
                        blocked_symbols.update(backup_symbols(stop))
        except Exception:
            logger.warning("Could not sweep option backup stops for account close")
            inventory_unknown = True
        if not stale:
            await self._stop_gtts(op, kite)
        lock_gate = asyncio.Lock()

        async def verify_lock():
            async with lock_gate:
                await lock.fetchval("SELECT 1")

        rows = op["manifest"]["rows"]
        for row in rows:
            if row["offset"]:
                await self._alert_once(op, row, "offset", row["quantity_at_start"],
                            f"{row['offset']} units of opposing strategy books were reserved on each side.")
            if row["state"] in {"unsupported", "blocked"}:
                await self._alert_once(op, row, row["code"], row["quantity_at_start"], _reason(row["code"]))

        missing = any(row["code"] == "INSTRUMENT_METADATA_MISSING" or (
            row["code"] == "UNKNOWN_ORDER_STATUS" and row["exchange"] in {"NFO", "BFO"} and not row["underlying"]
        ) for row in rows)
        failed_shorts = set()
        phase_waiting = False
        settling = set()
        previous = await asyncio.to_thread(self.store.get, op["previous_id"]) if op["previous_id"] else None
        try:
            for phase in range(4):
                current = [row for row in rows if row["phase"] == phase and row["state"] == "open"]
                if current:
                    started_key = f"phase_started:{phase}"
                    started = op["progress"].get(started_key) or self.clock().isoformat()
                    if started_key not in op["progress"]:
                        await self._save(op, {started_key: started, "phase": max(phase, op["progress"].get("phase", 0))})
                    deadline = datetime.fromisoformat(started) + timedelta(seconds=120)
                    gate = asyncio.Semaphore(3)

                    async def run(row, held, gate):
                        async with gate:
                            try:
                                return await self._drive_row(op, row, kite, verify_lock, stale, held, previous)
                            except Exception:
                                logger.exception("Account-close coordinate failed for %s", _coordinate(row))
                                key = _key(row)
                                progress = op["progress"].get(key, {})
                                await self._save(op, {key: {**progress, "state": "blocked", "code": "ROW_FAILED",
                                                            "left": progress.get("left"),
                                                            "needs_settlement": bool(progress.get("steps") or
                                                                                     progress.get("cancelling"))}})
                                note = _reason("ROW_FAILED")
                                if progress.get("protection") == "cancelled":
                                    note += " The stop-loss was cancelled. Verify whether the position is open without it."
                                await self._alert_once(op, row, "unexpected", progress.get("left"), note)
                                return "blocked"

                    tasks = {}
                    for row in current:
                        held = "UNKNOWN_HEDGE" if phase == 3 and missing else ""
                        if phase > 1 and row["underlying"] in failed_shorts:
                            held = "HEDGE_PROTECTS_OPEN_SHORT"
                        if row["tradingsymbol"] in blocked_symbols or (
                                inventory_unknown and row["exchange"] in {"NFO", "BFO"}):
                            held = "OPTION_BACKUP_STOP_UNRESOLVED"
                        tasks[asyncio.create_task(run(row, held, gate))] = row
                    settling.update(tasks)
                    done, pending = await asyncio.wait(tasks, timeout=max(0, (deadline - self.clock()).total_seconds()))
                    settling.difference_update(done)
                    waiting_rows = [tasks[task] for task in pending]
                    waiting_rows.extend(tasks[task] for task in done if task.result() == "working")
                    for row in current:
                        if op["progress"].get(_key(row), {}).get("code") == "PHASE_TIMED_OUT":
                            if row["underlying"]:
                                failed_shorts.add(row["underlying"])
                            elif row["exchange"] in {"NFO", "BFO"}:
                                missing = True
                    if waiting_rows:
                        if not pending and self.clock() < deadline:
                            if settling:
                                await asyncio.gather(*settling)
                            return self._response({**op, "state": "working"})
                        phase_waiting = True
                        for row in waiting_rows:
                            if row["underlying"]:
                                failed_shorts.add(row["underlying"])
                            elif row["exchange"] in {"NFO", "BFO"}:
                                missing = True
                if phase == 1:
                    failed_shorts.update(row["underlying"] for row in rows if row["phase"] == 1 and (
                        op["progress"].get(_key(row), {}).get("state", row["state"]) not in {"closed", "noop"}
                    ))

            if settling:
                await asyncio.gather(*settling)

        finally:
            for task in settling:
                if not task.done():
                    task.cancel()
            if settling:
                await asyncio.gather(*settling, return_exceptions=True)

        # A broker read after all children have accounted is the completion evidence.
        try:
            positions, orders = await asyncio.gather(self._positions(kite), self.executor._orders(kite))
            remaining = [row for row in positions.values() if _supported_position(row)]
            holdings = {row["order_id"] for row in orders if row["status"] in _WORKING_STATUSES and
                        _holding_order(row, positions[_coordinate(row)].quantity if _coordinate(row) in positions else 0)}
            working = self._open_working_orders(orders, positions)
            unsettled = await asyncio.to_thread(self.store.unsettled, account_id, ignored_orders=sorted(holdings))
        except ReductionBlocked as exc:
            await self._save(op, {"code": str(exc)})
            return self._response({**op, "state": "working"})

        for row in rows:
            current = op["progress"].get(_key(row), {})
            position = positions.get(_coordinate(row))
            left = position.quantity if position else 0
            change = {}
            if current.get("left", row["quantity_at_start"]) != left:
                change["left"] = left
            if position and _supported_position(position) and current.get("state") in {"closed", "noop"}:
                change.update(state="blocked", code="POSITION_REMAINS")
                if current.get("protection") == "cancelled":
                    await self._alert_once(op, row, "position-remains:cancelled", left,
                                           "The stop-loss was cancelled and the position is open without it.")
            if change:
                await self._save(op, {_key(row): {**current, **change}})
        own_unsettled = unsettled and await asyncio.to_thread(self.store.unsettled, account_id,
                                                             ignored_orders=sorted(holdings), retired=False)
        pending = phase_waiting or any(
            op["progress"].get(_key(row), {}).get("needs_settlement") for row in rows
        )
        gtt_failed = bool(op["progress"].get("gtt_failed"))
        backup_blocked = bool(blocked_symbols) or inventory_unknown
        complete = not backup_blocked and not remaining and not working and not unsettled and not pending and not gtt_failed
        state = "complete" if complete else "working" if own_unsettled or pending else "blocked"
        code = {"complete": "", "working": "COORDINATE_WORKING",
                "blocked": "OPERATION_STALE" if stale else "GTT_CANCEL_FAILED" if gtt_failed and not (
                    remaining or working) else "POSITION_REMAINS"}[state]
        if backup_blocked:
            code = "OPTION_BACKUP_STOP_UNRESOLVED"
        await self._save(op, {"code": code, "awaiting_settlement": state == "working"}, state=state)
        return self._response({**op, "state": state})

    async def _alert_once(self, op, row, key, left, explanation):
        marker = f"alert:{_key(row)}:{key}"
        if op["progress"].get(marker):
            return
        await self._save(op, {marker: True})
        self.executor.alert(key=f"account-close:{op['operation_id']}:{_key(row)}:{key}",
                            title=f"Account close for {row['tradingsymbol']}",
                            message=f"{row['tradingsymbol']} ({row['exchange']} {row['product']}): {explanation} Quantity left is "
                                    f"{left if left is not None else 'unverified'}. Check orders and positions in Kite.")

    async def _size_before_cancel(self, local, kite, broker, side, cap):
        instrument = await self.executor._instrument(local, kite)
        for target in local["targets"]:
            scope = {**local, **target}
            await self.executor._assert_bound_strategy(scope)
            own = await self.executor._retry_reads(self.executor._own_quantity, scope)
            own = unreserved_quantity(own, local["retained_books"].get(target["strategy_id"], 0))
            sized = size_reduction(remaining_target=min(cap, target["quantity"]), own=own, broker=broker,
                                   original_side=side, lot_size=instrument.lot_size, attributed=True)
            if sized.outcome != "noop":
                return sized
        return size_reduction(remaining_target=cap, own=broker, broker=broker, original_side=side,
                              lot_size=instrument.lot_size, attributed=False)

    async def _drive_row(self, op, row, kite, verify_lock, stale, held, previous):
        key = _key(row)
        progress = {"steps": {}, "cancelled": [], **op["progress"].get(key, {})}
        needs_settlement = progress.get("needs_settlement", False)
        started = op["progress"].get(f"phase_started:{row['phase']}")
        timed_out = started is not None and (
            self.clock() >= datetime.fromisoformat(started) + timedelta(seconds=120)
        )

        async def save():
            await self._save(op, {key: progress.copy()})

        async def finish(state, code, left=None):
            progress.update(state=state, code=code, left=left)
            await save()
            if state in {"blocked", "exhausted", "working"}:
                text = _reason(code)
                if progress.get("protection") == "cancelled":
                    if left:
                        text += " The stop-loss was cancelled and the position is open without it."
                    elif left is None:
                        text += " The stop-loss was cancelled. Verify whether the position is open without it."
                elif progress.get("protection") == "requested":
                    text += " A stop-loss cancellation was requested. Verify protection in Kite now."
                await self._alert_once(op, row, f"{state}:{progress.get('protection', 'status')}", left, text)
            return state

        async def note_protection(state):
            if progress.get("protection") != "cancelled":
                progress["protection"] = state
                await save()

        def broker_quantity(positions):
            position = positions.get(_coordinate(row))
            if position and position.instrument_token != row["instrument_token"] and position.quantity:
                raise ReductionBlocked("POSITIONS_CHANGED")
            return position.quantity if position else 0

        if progress.get("state") in _DONE and not needs_settlement:
            return progress["state"]
        initial = row["quantity_at_start"]
        side = "SELL" if initial > 0 else "BUY"
        left = None
        authority_kind = op.get("manifest", {}).get("authority_kind", "account_close")
        local = {**row, "op_id": op["operation_id"], "parent_id": op["operation_id"], "account_id": op["account_id"],
                 "authority_kind": authority_kind, "strategy_id": None}
        steps = progress["steps"]
        prior_steps = ((previous or {}).get("progress", {}).get(key) or {}).get("steps", {})

        async def check_session():
            if self._stopping or stale or op["trading_day"] != self.day():
                raise ReductionBlocked("OPERATION_STALE")
            if started and self.clock() >= datetime.fromisoformat(started) + timedelta(seconds=120):
                raise ReductionBlocked("PHASE_TIMED_OUT")
            await verify_lock()
            if await asyncio.to_thread(self.executor._system_account) != op["account_id"]:
                raise ReductionBlocked("ACCOUNT_NOT_RECONCILED")
            await self.executor._assert_send_session(local, False)

        try:
            used = 0
            # Resolve every recorded child before checking flatness or attempting any new work.
            for step in steps.values():
                child = await asyncio.to_thread(self.store.child, step["authority_id"])
                if child and (child["state"] in _CHILD_PENDING or not child["accounting_complete"]):
                    await verify_lock()
                    await self.executor.resume(child["op_id"], settle_only=bool(held) or stale or timed_out or needs_settlement)
                    child = await asyncio.to_thread(self.store.child, step["authority_id"])
                if child and (child["state"] in _CHILD_PENDING or not child["accounting_complete"]):
                    if needs_settlement:
                        return "blocked"
                    return await finish("working", "BROKER_OUTCOME_UNKNOWN" if child["state"] == "uncertain"
                                        else "COORDINATE_WORKING")
                if child:
                    used += child["filled_qty"]
                    if child["state"] not in {"closed", "noop"}:
                        current = await self._positions(kite)
                        progress.pop("needs_settlement", None)
                        return await finish("exhausted" if child["state"] == "exhausted" else "blocked",
                                            (await self.executor._db(self.executor.store.result, child["op_id"])).detail,
                                            broker_quantity(current))

            left = broker_quantity(await self._positions(kite))
            if needs_settlement or timed_out:
                await self._settle_cancellations(kite, local, progress, note_protection)
            if held:
                return await finish("blocked", held, left)
            if stale:
                await self._settle_cancellations(kite, local, progress, note_protection)
                progress.pop("needs_settlement", None)
                return await finish("noop" if left == 0 else "blocked",
                                    "POSITION_FLAT" if left == 0 else (
                                        "ACCOUNT_CLOSE_ENDED" if op["progress"].get("settlement_only") else "OPERATION_STALE"
                                    ), left)
            if initial and left * initial < 0:
                return await finish("blocked", "POSITIONS_CHANGED", left)
            if not initial and left:
                return await finish("blocked", "POSITIONS_CHANGED", left)

            approved = {order["order_id"]: order for order in row["orders"]}
            orders = await self.executor._orders(kite)
            coordinate = _coordinate(row)
            observed = {order["order_id"]: order for order in orders if _coordinate(order) == coordinate}
            if any(order["status"] not in _WORKING_STATUSES | TERMINAL_ORDER_STATUSES for order in observed.values()):
                return await finish("blocked", "UNKNOWN_ORDER_STATUS", left)
            await self.executor._observe(local, list(observed.values()))
            if await asyncio.to_thread(self.store.unsettled, op["account_id"], coordinate, retired=True):
                return await finish("blocked", "BROKER_OUTCOME_UNKNOWN", left)
            if any(order["status"] not in TERMINAL_ORDER_STATUSES and order_id not in approved
                   for order_id, order in observed.items()):
                return await finish("blocked", "UNAPPROVED_ORDER", left)
            if await asyncio.to_thread(self.store.unsettled, op["account_id"], coordinate):
                await self.executor._sync(local, kite, [oid for oid, order in observed.items()
                                                 if order["status"] in TERMINAL_ORDER_STATUSES])
                if await asyncio.to_thread(self.store.unsettled, op["account_id"], coordinate):
                    if needs_settlement:
                        return "blocked"
                    return await finish("working", "COORDINATE_WORKING", left)
            if needs_settlement or timed_out:
                progress.pop("needs_settlement", None)
                reason = "ROW_FAILED" if needs_settlement else "PHASE_TIMED_OUT"
                return await finish("closed" if not left else "blocked", "POSITION_FLAT" if not left else reason, left)
            async def cancel_approved(defer_protection):
                # A protective stop stays while the position is open: the close goes
                # first and the stop is cancelled only once the position is flat.
                nonlocal left

                async def guard():
                    # Cancelling a stop on a flat position must still run after the
                    # phase window; only the operation lock is required then.
                    await (check_session() if defer_protection else verify_lock())

                book = observed if defer_protection else {
                    order["order_id"]: order for order in await self.executor._orders(kite)
                    if _coordinate(order) == coordinate
                }
                for order_id, approved_order in approved.items():
                    if order_id in progress["cancelled"]:
                        continue
                    if _holding_order(approved_order, initial) and not left:
                        progress["holding_orders"] = sorted(set(progress.get("holding_orders", [])) | {order_id})
                        await save()
                        continue
                    actual = book.get(order_id) or await self.executor._history(local, kite, order_id)
                    if actual is None:
                        return await finish("working", "COORDINATE_WORKING", left)
                    if actual["status"] in TERMINAL_ORDER_STATUSES:
                        await self._account_cancelled(local, kite, actual, progress, note_protection)
                    else:
                        if _order(actual) != approved_order:
                            return await finish("blocked", "UNAPPROVED_ORDER", left)
                        await guard()
                        left = broker_quantity(await self._positions(kite))
                        if left and initial and defer_protection and actual.get("order_type") in PROTECTIVE_ORDER_TYPES:
                            # An open platform claim fences the close, so such a stop is
                            # cancelled first as before; an unclaimed stop stays until flat.
                            if await asyncio.to_thread(self.executor.store.coordinate_claimed, local):
                                progress["protection_path"] = "cancel_first"
                            else:
                                progress["protection_path"] = "close_first"
                                progress["protection_deferred"] = sorted(
                                    {*progress.get("protection_deferred", []), order_id})
                                await save()
                                continue
                        if left:
                            if not initial:
                                return await finish("blocked", "POSITIONS_CHANGED", left)
                            sizing = await self._size_before_cancel(local, kite, left, side, max(0, abs(initial) - used))
                            if sizing.outcome != "send":
                                return await finish("blocked", sizing.outcome.upper(), left)
                        elif actual.get("transaction_type") not in {"BUY", "SELL"}:
                            return await finish("blocked", "POSITIONS_CHANGED", left)
                        elif _holding_order(actual, left):
                            progress["holding_orders"] = sorted(set(progress.get("holding_orders", [])) | {order_id})
                            await save()
                            continue
                        fresh = {order["order_id"]: order for order in await self.executor._orders(kite)}.get(order_id)
                        if fresh is None or _order(fresh) != approved_order:
                            return await finish("working", "COORDINATE_WORKING", left)
                        await guard()
                        scope = await asyncio.to_thread(self.executor.store.order_cancel_scope, local, actual,
                                                        preparing_cancel=True)
                        if scope != "allowed":
                            return await finish("working", "COORDINATE_WORKING", left)
                        progress["cancelling"] = order_id
                        await save()
                        await self.executor.cancel_and_account(local, kite, actual, note_protection)
                    progress["cancelled"] = [*progress["cancelled"], order_id]
                    progress.pop("cancelling", None)
                    await save()
                return None

            early = await cancel_approved(True)
            if early:
                return early

            if not initial:
                left = broker_quantity(await self._positions(kite))
                return await finish("blocked" if left else "noop",
                                    "POSITIONS_CHANGED" if left else (
                                        "HOLDING_ORDER" if progress.get("holding_orders") else "ORPHAN_ORDERS_CANCELLED"
                                    ), left)
            targets = [*row["targets"], dict(strategy_id=None, run_id=None, quantity=abs(initial))]
            for target in targets:
                strategy = target["strategy_id"] or ""
                step = steps.get(strategy)
                if step and await asyncio.to_thread(self.store.child, step["authority_id"]):
                    continue
                left = broker_quantity(await self._positions(kite))
                if not left:
                    early = await cancel_approved(False)
                    if early:
                        return early
                    return await finish("closed" if used else "noop", "POSITION_FLAT", 0)
                if left * initial < 0:
                    return await finish("blocked", "POSITIONS_CHANGED", left)
                cap = min(target["quantity"], abs(left), abs(initial) - used)
                if cap <= 0:
                    break
                await check_session()
                if step is None:
                    old = prior_steps.get(strategy)
                    evidence = await asyncio.to_thread(self.store.child, old["authority_id"]) if old else None
                    prior = dict(evidence, attempt=old["attempt"]) if evidence else None
                    if prior and (prior["state"] in _CHILD_PENDING or not prior["accounting_complete"]):
                        return await finish("working", "COORDINATE_WORKING", left)
                    attempt = next_reduction_attempt(prior)
                    authority_id = f"{op['operation_id']}:{key}:{strategy}:{attempt}"
                    step = dict(authority_id=authority_id, attempt=attempt, quantity=cap)
                    steps[strategy] = step
                    await save()
                reduction_target = ReductionTarget(op["account_id"], *coordinate[:2], row["instrument_token"],
                                                   coordinate[2], step["quantity"], target["strategy_id"],
                                                   target["run_id"], side, row["retained_books"].get(strategy, 0))
                authority = ReductionAuthority(authority_kind, step["authority_id"], op["operation_id"],
                                               op["actor"], op["reason"])
                result = await self.executor.reduce(reduction_target, authority)
                evidence = await asyncio.to_thread(self.store.child, step["authority_id"])
                if evidence is None or not evidence["accounting_complete"] or result.status in _CHILD_PENDING:
                    return await finish("working", "BROKER_OUTCOME_UNKNOWN" if result.status == "uncertain"
                                        else "COORDINATE_WORKING", left)
                used += evidence["filled_qty"]
                if result.status not in {"closed", "noop"}:
                    left = broker_quantity(await self._positions(kite))
                    return await finish("exhausted" if result.status == "exhausted" else "blocked", result.detail, left)
            left = broker_quantity(await self._positions(kite))
            if not left:
                early = await cancel_approved(False)
                if early:
                    return early
            return await finish("blocked" if left else "closed", "POSITIONS_CHANGED" if left else "POSITION_FLAT", left)
        except CoordinateWorking:
            return await finish("working", "COORDINATE_WORKING", left)
        except ReductionBlocked as exc:
            waiting = str(exc) in {"CANCEL_NOT_ACCOUNTED", "ORDER_FILLS_NOT_ACCOUNTED"}
            if needs_settlement and waiting:
                return "blocked"
            if progress.get("protection"):
                try:
                    left = broker_quantity(await self._positions(kite))
                except ReductionBlocked:
                    left = None
            return await finish("working" if waiting else "blocked", str(exc), left)

    async def _account_cancelled(self, local, kite, order, progress, note_protection):
        if (progress.get("cancelling") == order["order_id"] and order["status"] == "CANCELLED"
                and order.get("order_type") in PROTECTIVE_ORDER_TYPES):
            await note_protection("cancelled")
        await self.executor._observe(local, [order])
        await self.executor._sync(local, kite, [order["order_id"]])
        if not await asyncio.to_thread(self.executor.store.order_accounted, local, order["order_id"]):
            raise ReductionBlocked("ORDER_FILLS_NOT_ACCOUNTED")

    async def _settle_cancellations(self, kite, local, progress, note_protection):
        order_id = progress.get("cancelling")
        if order_id:
            history = await self.executor._history(local, kite, order_id)
            if not history or history["status"] not in TERMINAL_ORDER_STATUSES:
                raise ReductionBlocked("CANCEL_NOT_ACCOUNTED")
            await self._account_cancelled(local, kite, history, progress, note_protection)
            progress["cancelled"] = list(dict.fromkeys([*progress["cancelled"], order_id]))
            progress.pop("cancelling", None)

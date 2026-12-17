import random

import pytest

from backend.execution.reduction.ordering import attributable_quantities, next_reduction_attempt


def test_offsets_and_order_caps_for_random_books():
    rng = random.Random(619)
    for _ in range(300):
        broker = start = rng.randint(-20, 20)
        books = [{"strategy_id": str(i), "quantity": rng.randint(-20, 20)} for i in range(rng.randrange(5))]
        assigned, offset, retained = attributable_quantities(books, broker)
        assert offset == min(sum(max(0, row["quantity"]) for row in books),
                             sum(max(0, -row["quantity"]) for row in books))
        sent = []
        for book, quantity in assigned:
            assert book["quantity"] * start > 0
            assert quantity + retained[book["strategy_id"]] <= abs(book["quantity"])
            signed = quantity if start < 0 else -quantity
            assert abs(signed) <= abs(broker)
            broker += signed
            sent.append(signed)
        if broker:
            sent.append(-broker)
        assert sum(map(abs, sent)) == abs(start)
        assert start + sum(sent) == 0


@pytest.mark.parametrize("state,accounted,expected", [
    ("working", True, 2), ("uncertain", False, 2), ("uncertain", True, 2), ("blocked", False, 2),
    ("blocked", True, 3), ("exhausted", True, 3), ("closed", True, 2),
])
def test_retry_number_needs_final_accounting(state, accounted, expected):
    assert next_reduction_attempt(dict(attempt=2, state=state, accounting_complete=accounted)) == expected


def test_account_close_confirmation_is_bound_to_owner_digest_and_expiry():
    from backend.execution.reduction.account_close import confirmation, confirmed

    preview = {"positions": [{"quantity": -7}], "orders": [], "books": []}
    token = confirmation(preview, "kite:A", "owner", 100, "secret")
    assert confirmed(token, preview, "kite:A", "owner", 220, "secret")
    assert not confirmed(token, preview, "kite:A", "owner", 221, "secret")
    assert not confirmed(token, preview, "kite:A", "another", 100, "secret")
    assert confirmed(token, {**preview, "gtts": [{"id": 42}], "gtt_warning": "changed"}, "kite:A", "owner", 100, "secret")
    for field, replacement in (("positions", [{"quantity": 7}]), ("orders", [{"order_id": "1"}]),
                               ("books", [{"quantity": 3}])):
        assert not confirmed(token, {**preview, field: replacement}, "kite:A", "owner", 100, "secret")


@pytest.mark.parametrize("state,code", [
    ("mismatch", "MISMATCH"), ("sign_changed", "SIGN_CHANGED"), ("noop", "BROKER_POSITION_ABSENT"),
])
def test_settled_flatten_refusals_can_retry(state, code):
    from backend.execution.reduction.ordering import next_reduction_attempt

    previous = {"attempt": 2, "state": state, "accounting_complete": True, "last_error": {"code": code}}
    assert next_reduction_attempt(previous) == 3
    assert next_reduction_attempt({**previous, "accounting_complete": False}) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("case,expected,code", [
    ("account_changed", "blocked", "ACCOUNT_NOT_RECONCILED"),
    ("aborted", "blocked", "OPERATION_STALE"),
    ("opposite", "blocked", "POSITIONS_CHANGED"),
    ("changed_identity", "blocked", "POSITIONS_CHANGED"),
    ("became_open", "blocked", "POSITIONS_CHANGED"),
    ("unapproved", "blocked", "UNAPPROVED_ORDER"),
    ("unknown_status", "blocked", "UNKNOWN_ORDER_STATUS"),
    ("unsettled", "working", "COORDINATE_WORKING"),
    ("missing_order", "working", "COORDINATE_WORKING"),
    ("changed_order", "blocked", "UNAPPROVED_ORDER"),
    ("changed_before_cancel", "working", "COORDINATE_WORKING"),
    ("foreign_order", "working", "COORDINATE_WORKING"),
    ("sub_lot", "blocked", "SUB_LOT"),
    ("missing_side", "blocked", "POSITIONS_CHANGED"),
    ("orphan_filled", "blocked", "POSITIONS_CHANGED"),
    ("already_working", "working", "COORDINATE_WORKING"),
    ("previous_pending", "working", "COORDINATE_WORKING"),
    ("evidence_missing", "working", "COORDINATE_WORKING"),
    ("timeout", "blocked", "PHASE_TIMED_OUT"),
    ("old_cancel", "working", "CANCEL_NOT_ACCOUNTED"),
    ("cancel_unbooked", "working", "ORDER_FILLS_NOT_ACCOUNTED"),
    ("coordinate_claim", "working", "COORDINATE_WORKING"),
    ("stop_requested", "blocked", "ROW_FAILED"),
    ("stop_unverified", "blocked", "ROW_FAILED"),
    ("cap_used", "blocked", "POSITIONS_CHANGED"),
    ("settle_failed_without_retry", "blocked", "ROW_FAILED"),
    ("settle_unknown_child", "blocked", "ROW_FAILED"),
    ("settle_unknown_claim", "blocked", "ROW_FAILED"),
    ("settle_unknown_cancel", "blocked", "ROW_FAILED"),
    ("recorded_child_rejected", "blocked", "ROW_FAILED"),
    ("flat_became_open_before_cancel", "blocked", "POSITIONS_CHANGED"),
    ("flat_cnc_after_position_read", "noop", "POSITION_FLAT"),
    ("reverse_before_reduction", "blocked", "POSITIONS_CHANGED"),
    ("timed_out_before_reduction", "blocked", "PHASE_TIMED_OUT"),
])
async def test_account_close_drive_row_refusal_branches(case, expected, code):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from backend.broker_api.orders.admission import CoordinateWorking
    from backend.execution.reduction.account_close import AccountCloseService, _key, _order
    from backend.execution.reduction.executor import ReductionBlocked
    from backend.execution.reduction.models import BrokerPosition
    from backend.execution.reduction.sizing import Sizing

    now = datetime(2026, 12, 7, 6, tzinfo=timezone.utc)
    kite = object()
    account = "kite:TEST"
    coord = ("NSE", "ITC", "MIS")
    row = dict(exchange=coord[0], tradingsymbol=coord[1], product=coord[2], quantity_at_start=10,
               phase=2, orders=[], targets=[], instrument_token=101, retained_books={})
    if case in {"became_open", "missing_side", "orphan_filled", "flat_became_open_before_cancel"}:
        row.update(quantity_at_start=0, phase=0)
    op = {"account_id": account, "operation_id": "ac_test", "progress": {}, "trading_day": now.date(),
          "actor": "owner", "reason": "close"}
    child = dict(op_id="rd_previous", state="working", accounting_complete=False, filled_qty=0)
    op_store = SimpleNamespace(session_factory=Mock(), order_cancel_scope=Mock(return_value="allowed"),
                               coordinate_claimed=Mock(return_value=False), order_accounted=Mock(return_value=True), result=Mock(return_value=SimpleNamespace(detail="ROW_FAILED")))
    executor = SimpleNamespace(
        store=op_store, clock=lambda: now, _system_account=Mock(return_value=account),
        _orders=AsyncMock(return_value=[]), _observe=AsyncMock(), _sync=AsyncMock(), _history=AsyncMock(return_value=None),
        _assert_send_session=AsyncMock(), cancel_and_account=AsyncMock(), resume=AsyncMock(),
        _db=AsyncMock(return_value=SimpleNamespace(detail="ROW_FAILED")),
        reduce=AsyncMock(return_value=SimpleNamespace(status="working")), alert=Mock(),
    )
    service = AccountCloseService(executor)
    service.store = SimpleNamespace(child=Mock(return_value=None), unsettled=Mock(return_value=False),
                                    save=Mock(), session_factory=Mock())
    position = BrokerPosition("NSE", "ITC", 101, "MIS", 10, 10, 0)
    service._positions = AsyncMock(return_value={coord: position})
    service._size_before_cancel = AsyncMock(return_value=Sizing("send", 1, "SELL", ""))
    order = dict(exchange="NSE", tradingsymbol="ITC", product="MIS", order_id="X", status="OPEN",
                 transaction_type="SELL", quantity=10, filled_quantity=0, order_type="SL")
    if case in {"sub_lot", "foreign_order", "changed_before_cancel"}:
        # Protective stops are kept until the close fills; these pin the cancel guards for other working orders.
        order["order_type"] = "LIMIT"
    previous, stale = None, False
    if case == "account_changed":
        executor._system_account.return_value = "kite:OTHER"
    elif case == "aborted":
        service._stopping = True
    elif case == "opposite":
        service._positions.return_value = {coord: BrokerPosition("NSE", "ITC", 101, "MIS", -10, 0, 10)}
    elif case == "changed_identity":
        service._positions.return_value = {coord: BrokerPosition("NSE", "ITC", 102, "MIS", 10, 10, 0)}
    elif case == "unapproved":
        executor._orders.return_value = [order]
    elif case == "unknown_status":
        executor._orders.return_value = [dict(order, status="MYSTERY")]
    elif case == "unsettled":
        service.store.unsettled.side_effect = lambda *_, retired=None, **__: not retired
        executor._orders.return_value = [dict(order, status="CANCELLED")]
    elif case in {"missing_order", "changed_order", "changed_before_cancel", "foreign_order", "sub_lot",
                  "missing_side", "orphan_filled", "cancel_unbooked"}:
        if case == "missing_side":
            order["transaction_type"] = None
        row["orders"] = [_order(order)]
        if case != "missing_order":
            executor._orders.return_value = [order]
        if case == "changed_order":
            executor._orders.return_value = [dict(order, quantity=9)]
        elif case == "changed_before_cancel":
            executor._orders.side_effect = [[order], [dict(order, status="CANCELLED")]]
        elif case == "foreign_order":
            op_store.order_cancel_scope.return_value = "other_reduction"
        elif case == "sub_lot":
            service._size_before_cancel.return_value = Sizing("sub_lot", 0, None, "")
        elif case == "missing_side":
            service._positions.return_value = {}
        elif case == "orphan_filled":
            service._positions.side_effect = [{}, {}, {coord: position}]
        elif case == "cancel_unbooked":
            executor._orders.return_value = [dict(order, status="CANCELLED")]
            op_store.order_accounted.return_value = False
    elif case in {"already_working", "cap_used", "settle_failed_without_retry"}:
        op["progress"][_key(row)] = {"steps": {"": {"authority_id": "old", "attempt": 1}}}
        service.store.child.return_value = child
        if case == "cap_used":
            service.store.child.return_value = dict(child, state="closed", accounting_complete=True, filled_qty=10)
            row["targets"] = [{"strategy_id": "strategy", "run_id": "run", "quantity": 5}]
        elif case == "settle_failed_without_retry":
            op["progress"][_key(row)].update(state="blocked", needs_settlement=True, code="ROW_FAILED")
            service.store.child.return_value = dict(child, state="closed", accounting_complete=True, filled_qty=0)
    elif case == "previous_pending":
        previous = {"progress": {_key(row): {"steps": {"": {"authority_id": "old", "attempt": 1}}}}}
        service.store.child.return_value = child
    elif case == "timeout":
        op["progress"]["phase_started:2"] = (now - timedelta(seconds=121)).isoformat()
    elif case == "old_cancel":
        stale = True
        op["progress"][_key(row)] = {"cancelling": "X"}
    elif case == "coordinate_claim":
        executor.reduce.side_effect = CoordinateWorking()
    elif case in {"stop_requested", "stop_unverified"}:
        op["progress"][_key(row)] = {"protection": "requested" if case == "stop_requested" else "cancelled"}
        service._positions.side_effect = ReductionBlocked("ROW_FAILED")

    if case in {"settle_unknown_child", "settle_unknown_claim", "settle_unknown_cancel", "recorded_child_rejected"}:
        op["progress"][_key(row)] = {"state": "blocked", "code": "ROW_FAILED", "needs_settlement": True}
        if case in {"settle_unknown_child", "recorded_child_rejected"}:
            op["progress"][_key(row)]["steps"] = {"": {"authority_id": "A", "attempt": 1}}
            service.store.child.return_value = child if case == "settle_unknown_child" else dict(
                child, state="blocked", accounting_complete=True,
            )
        elif case == "settle_unknown_claim":
            service.store.unsettled.side_effect = lambda *_, retired=None, **__: not retired
        else:
            op["progress"][_key(row)]["cancelling"] = "X"
    elif case == "flat_became_open_before_cancel":
        row["orders"] = [_order(order)]
        executor._orders.return_value = [order]
        service._positions.side_effect = [{}, {coord: position}]
    elif case == "flat_cnc_after_position_read":
        row["product"] = order["product"] = "CNC"
        row["orders"] = [_order(order)]
        executor._orders.return_value = [order]
        service._positions.side_effect = [{("NSE", "ITC", "CNC"): BrokerPosition("NSE", "ITC", 101, "CNC", 10, 10, 0)}, {}, {}, {}]
    elif case == "reverse_before_reduction":
        service._positions.side_effect = [{coord: position},
                                          {coord: BrokerPosition("NSE", "ITC", 101, "MIS", -10, 0, 10)}]
    elif case == "timed_out_before_reduction":
        op["progress"]["phase_started:2"] = now.isoformat()

        async def after_reads(*_):
            nonlocal now
            now += timedelta(seconds=121)

        executor._observe.side_effect = after_reads

    state = await service._drive_row(op, row, kite, AsyncMock(), stale, "", previous)
    assert state == expected
    assert op["progress"][_key(row)]["code"] == code
    if case == "unsettled":
        executor._sync.assert_awaited_once()
        assert executor._sync.await_args.args[1:] == (kite, ["X"])
    if expected == "blocked" or case != "evidence_missing":
        assert executor.reduce.await_count == int(case == "coordinate_claim")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["kite_unavailable", "cancel_workers", "position_reopened", "protected_error",
                                  "expired_unknown", "expired_known", "expired_then_wait", "late_unknown",
                                  "unresolved_basket", "unknown_inventory"])
async def test_account_close_drive_remaining_branches(case, monkeypatch):
    import asyncio
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from backend.execution.reduction.account_close import AccountCloseService, _key
    from backend.execution.reduction.executor import ReductionBlocked
    from backend.execution.reduction.models import BrokerPosition
    from backend.options.protection import backup_stop

    inventory = Mock(return_value=[])
    monkeypatch.setattr(backup_stop, "backup_stop_exit_candidates", inventory)
    if case == "unknown_inventory":
        inventory.side_effect = OSError("inventory unavailable")
    elif case == "unresolved_basket":
        inventory.return_value = ["opt_run_basket"]
        monkeypatch.setattr(backup_stop, "cancel_backup_stops", Mock(return_value=False))
        stop = {"intent": {"name": "basket"}, "legs": [{"tradingsymbol": "HEDGE"}]}
        run = SimpleNamespace(legs=[], metadata={"backup_stops": {"structure": stop}})
        monkeypatch.setattr(backup_stop.DurableOptionRunStore, "get_run", Mock(return_value=run))

    now = datetime(2026, 12, 7, 6, tzinfo=timezone.utc)
    kite = object()
    executor = SimpleNamespace(
        store=SimpleNamespace(session_factory=Mock()), clock=lambda: now, alert=Mock(),
        _kite=AsyncMock(), _retry_reads=AsyncMock(return_value=kite), _orders=AsyncMock(return_value=[]),
    )
    service = AccountCloseService(executor)
    service.store = SimpleNamespace(session_factory=Mock(), save=Mock(), unsettled=Mock(return_value=False))
    service._positions = AsyncMock(return_value={})

    def row(symbol, phase, underlying):
        return dict(exchange="NFO", tradingsymbol=symbol, product="NRML", phase=phase, underlying=underlying,
                    quantity_at_start=1, offset=0, state="open", code="")

    first = row("FIRST", 0 if case in {"late_unknown", "expired_then_wait"} else 2,
                None if case in {"expired_unknown", "late_unknown", "expired_then_wait"} else "NIFTY")
    second = row("HEDGE", 3, "NIFTY")
    op = dict(account_id="kite:TEST", operation_id="ac_test", previous_id=None, trading_day=now.date(),
              progress={"lanes_closed": True}, manifest={"rows": [first, second], "gtts": [], "gtt_warning": ""})
    lock = SimpleNamespace(fetchval=AsyncMock())
    entered, released, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()
    held_codes = {}

    async def drive_row(op, row, kite, verify_lock, stale, held, previous):
        held_codes[row["tradingsymbol"]] = held
        if row is first:
            if case == "cancel_workers":
                entered.set()
                try:
                    await released.wait()
                finally:
                    cleaned.set()
            if case == "protected_error":
                op["progress"][_key(row)] = {"protection": "cancelled", "left": 1}
                raise RuntimeError("coordinate failure")
            if case in {"expired_known", "expired_unknown"}:
                op["progress"][_key(row)] = {"code": "PHASE_TIMED_OUT", "state": "blocked", "left": 1}
                return "blocked"
            if case in {"late_unknown", "expired_then_wait"}:
                await released.wait()
                return "working"
            if case == "position_reopened":
                op["progress"][_key(row)] = {"state": "closed", "left": 0, "protection": "cancelled"}
        if case in {"late_unknown", "expired_then_wait"}:
            released.set()
        return "working" if case == "expired_then_wait" and row is second else "closed"

    service._drive_row = drive_row
    if case == "kite_unavailable":
        executor._retry_reads.side_effect = ReductionBlocked("ACCOUNT_NOT_RECONCILED")
    elif case == "position_reopened":
        service._positions.return_value = {("NFO", "FIRST", "NRML"): BrokerPosition("NFO", "FIRST", 101, "NRML", 1, 1, 0)}
    elif case in {"late_unknown", "expired_then_wait"}:
        op["progress"]["phase_started:0"] = (now - timedelta(seconds=121)).isoformat()

    if case == "cancel_workers":
        task = asyncio.create_task(service._drive(op, lock))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned.is_set()
        return

    result = await service._drive(op, lock)
    if case == "kite_unavailable":
        assert result["state"] == "working" and "original system" in result["reason"]
    elif case == "position_reopened":
        assert result["state"] == "blocked" and result["rows"][0]["quantity_left"] == 1
        assert "open without it" in executor.alert.call_args.kwargs["message"]
    elif case == "protected_error":
        assert "Verify whether" in executor.alert.call_args.kwargs["message"]
        assert "HEDGE" in held_codes
    elif case in {"unresolved_basket", "unknown_inventory"}:
        assert held_codes["HEDGE"] == "OPTION_BACKUP_STOP_UNRESOLVED"
        assert held_codes["FIRST"] == ("OPTION_BACKUP_STOP_UNRESOLVED" if case == "unknown_inventory" else "")
    else:
        expected = "HEDGE_PROTECTS_OPEN_SHORT" if case == "expired_known" else "UNKNOWN_HEDGE"
        assert held_codes["HEDGE"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("claimed,close_status,sequence", [
    (False, "closed", ["close", "cancel"]), (False, "blocked", ["close"]),
    (True, "closed", ["cancel", "close"]), (True, "blocked", ["cancel", "close"]),
])
async def test_account_close_keeps_an_unclaimed_stop_until_flat_and_cancels_a_claimed_one_first(
    claimed, close_status, sequence,
):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from backend.execution.reduction.account_close import AccountCloseService, _key, _order
    from backend.execution.reduction.models import BrokerPosition
    from backend.execution.reduction.sizing import Sizing

    now = datetime(2026, 12, 7, 6, tzinfo=timezone.utc)
    coord = ("NSE", "ITC", "MIS")
    row = dict(exchange="NSE", tradingsymbol="ITC", product="MIS", quantity_at_start=10, phase=2, orders=[],
               targets=[], instrument_token=101, retained_books={})
    order = dict(exchange="NSE", tradingsymbol="ITC", product="MIS", order_id="STOP", status="TRIGGER PENDING",
                 transaction_type="SELL", quantity=10, filled_quantity=0, order_type="SL")
    row["orders"] = [_order(order)]
    op = {"account_id": "kite:TEST", "operation_id": "ac_test", "progress": {}, "trading_day": now.date(),
          "actor": "owner", "reason": "close"}
    events = []
    flat = False

    async def reduce(*_):
        nonlocal flat
        events.append("close")
        flat = close_status == "closed"
        return SimpleNamespace(status=close_status, detail="BROKER_REJECTED")

    async def cancel(*_):
        events.append("cancel")

    executor = SimpleNamespace(
        store=SimpleNamespace(session_factory=Mock(), order_cancel_scope=Mock(return_value="allowed"),
                              coordinate_claimed=Mock(return_value=claimed), order_accounted=Mock(return_value=True)),
        clock=lambda: now, _system_account=Mock(return_value="kite:TEST"), _orders=AsyncMock(return_value=[order]),
        _observe=AsyncMock(), _sync=AsyncMock(), _history=AsyncMock(return_value=None),
        _assert_send_session=AsyncMock(), cancel_and_account=AsyncMock(side_effect=cancel),
        _db=AsyncMock(return_value=SimpleNamespace(detail="BROKER_REJECTED")), reduce=AsyncMock(side_effect=reduce),
        alert=Mock(),
    )
    service = AccountCloseService(executor)
    service.store = SimpleNamespace(child=Mock(return_value=dict(accounting_complete=True, filled_qty=10 if flat else 0,
                                                                 state=close_status)),
                                    unsettled=Mock(return_value=False), save=Mock(), session_factory=Mock())
    service.store.child.side_effect = lambda *_: (
        dict(accounting_complete=True, filled_qty=10 if flat else 0, state=close_status) if events else None
    )
    service._positions = AsyncMock(side_effect=lambda *_: {} if flat else {
        coord: BrokerPosition("NSE", "ITC", 101, "MIS", 10, 10, 0)})
    service._size_before_cancel = AsyncMock(return_value=Sizing("send", 1, "SELL", ""))

    state = await service._drive_row(op, row, object(), AsyncMock(), False, "", None)

    assert events == sequence
    assert state == ("closed" if close_status == "closed" else "blocked")
    assert op["progress"][_key(row)]["protection_path"] == ("cancel_first" if claimed else "close_first")


def _gtt_service(gtts, holdings, delete=None):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from backend.execution.reduction.account_close import AccountCloseService
    from backend.execution.reduction.models import BrokerPosition

    now = datetime(2026, 12, 7, 6, tzinfo=timezone.utc)
    executor = SimpleNamespace(store=SimpleNamespace(session_factory=Mock()), clock=lambda: now)
    service = AccountCloseService(executor)
    service.store = SimpleNamespace(save=Mock())
    service._positions = AsyncMock(return_value={})
    kite = SimpleNamespace(get_gtts=lambda: gtts, holdings=lambda: holdings, delete_gtt=delete or Mock())
    return service, kite, dict(operation_id="op", progress={}), BrokerPosition


def _gtt(gtt_id, side, quantity=5, symbol="ITC"):
    return {"id": gtt_id, "status": "active", "type": "single",
            "condition": {"exchange": "NSE", "tradingsymbol": symbol},
            "orders": [{"exchange": "NSE", "tradingsymbol": symbol, "transaction_type": side, "quantity": quantity}]}


@pytest.mark.asyncio
async def test_stop_cancels_buy_gtt_and_gtt_without_a_holding():
    from unittest.mock import Mock

    delete = Mock()
    holdings = [{"exchange": "NSE", "tradingsymbol": "ITC", "quantity": 5, "t1_quantity": 0}]
    service, kite, op, _ = _gtt_service([_gtt(1, "BUY"), _gtt(2, "SELL", symbol="TCS")], holdings, delete)
    await service._stop_gtts(op, kite)
    assert [call.args[0] for call in delete.call_args_list] == [1, 2]
    assert [(row["id"], row["reason"]) for row in op["progress"]["gtt_cancelled"]] == [
        (1, "buy_leg"), (2, "no_holding_to_protect")]
    assert op["progress"]["gtt_kept"] == [] and op["progress"]["gtt_done"]


@pytest.mark.asyncio
async def test_stop_keeps_sell_gtt_covered_by_holdings():
    from unittest.mock import Mock

    delete = Mock()
    holdings = [{"exchange": "BSE", "tradingsymbol": "ITC", "quantity": 4, "t1_quantity": 1}]
    service, kite, op, _ = _gtt_service([_gtt(1, "SELL"), _gtt(2, "SELL")], holdings, delete)
    await service._stop_gtts(op, kite)
    assert [row["id"] for row in op["progress"]["gtt_kept"]] == [1]
    assert op["progress"]["gtt_kept"][0]["reason"] == "protective_sell_kept"
    assert [call.args[0] for call in delete.call_args_list] == [2]


@pytest.mark.asyncio
async def test_gtt_cancel_failure_blocks_completion():
    from unittest.mock import Mock

    service, kite, op, _ = _gtt_service([_gtt(1, "BUY")], [], Mock(side_effect=OSError("kite down")))
    await service._stop_gtts(op, kite)
    progress = op["progress"]
    assert progress["gtt_failed"][0]["id"] == 1 and not progress["gtt_done"]
    response = service._response({**op, "account_id": "kite:A", "state": "blocked", "manifest": {
        "rows": [], "gtts": [], "gtt_warning": ""}})
    assert response["gtts_failed"][0]["id"] == 1 and not response["complete"]

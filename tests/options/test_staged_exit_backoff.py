from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from backend.execution.reduction.models import BrokerPosition
from backend.options.execution.models import OptionRunState
from backend.options.protection.staged_exit import StagedStructureExit, _resolved_within


def _at(seconds_ago):
    return {"resolved_at": (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()}


def test_a_rejected_stage_waits_only_inside_the_backoff_window():
    assert _resolved_within(_at(5), 30)
    assert not _resolved_within(_at(45), 30)
    assert not _resolved_within(_at(5), 0)
    # A record without a readable time never blocks a retry.
    assert not _resolved_within({}, 30)


@pytest.mark.asyncio
async def test_shared_hedge_times_out_before_claiming_an_order(monkeypatch):
    import asyncio
    from backend.options.protection import shared_exit

    monkeypatch.setenv("OPTION_SHARED_HEDGE_RELEASE_ENABLED", "1")
    monkeypatch.setattr(shared_exit, "_MAX_SNAPSHOT_AGE_S", 0.05)
    blocked = asyncio.Event()
    load = AsyncMock(side_effect=blocked.wait)
    path = StagedStructureExit(session_factory=Mock(), load_broker_orders=load)
    result = await asyncio.wait_for(
        shared_exit.peer_inventory(path, Mock(), "kite:test", {}, shared_exit.monotonic()), timeout=1,
    )
    assert result is None
    load.assert_awaited_once()
    path.session_factory.assert_not_called()


@pytest.fixture
def live_exit():
    symbol = "NIFTY26D2225800CE"
    coordinate = ("NFO", symbol, "NRML")
    run = OptionRunState(
        status="entered",
        strategy_run_id="opt_run_test",
        product="NRML",
        metadata={"execution_environment": "live"},
        legs=[{
            "leg_id": "hedge", "tradingsymbol": symbol, "instrument_token": 1234,
            "transaction_type": "BUY", "exchange": "NFO", "product": "NRML", "lot_size": 5,
        }],
        trades=[{"leg_id": "hedge", "transaction_type": "BUY", "quantity": 65}],
    )
    store = Mock()
    store.get_run.return_value = store.get_run_in_session.return_value = run
    store.claim_stage.return_value = (True, None)
    store.record_orders.side_effect = lambda _, rows: run.orders.extend(rows)

    def record_trades_once(_, rows, *, dedupe_key):
        recorded = {trade.get(dedupe_key) for trade in run.trades}
        appended = [row for row in rows if row[dedupe_key] not in recorded]
        run.trades.extend(appended)
        return appended, []

    store.record_trades_once.side_effect = record_trades_once
    store.save_run_if_status.return_value = True
    session = MagicMock()
    execute = session.__enter__.return_value.execute
    claim_result = execute.return_value
    claim_rows = claim_result.mappings.return_value
    moved_result = Mock()
    moved_result.mappings.return_value.all.return_value = []
    execute.side_effect = lambda sql, _=None: moved_result if "journal_fill_reassignments" in str(sql) else claim_result
    place_orders = AsyncMock(return_value={"legs": [{"index": 0, "order_id": "close-1"}]})

    def positions(net):
        return {coordinate: BrokerPosition("NFO", symbol, 1234, "NRML", net, 130, 130 - net)}

    load_positions = AsyncMock(return_value=positions(130))
    staged = StagedStructureExit(
        session_factory=lambda: session, run_store=store, place_orders=place_orders,
        load_broker_positions=load_positions,
    )
    staged.resolve_run_for_worker_run = Mock(return_value=(run, {}))
    staged.order_fills = Mock(return_value={})
    staged.order_terminal_status = Mock(return_value={})

    async def submit(action_id=None, *, snapshot=None, now=None):
        if now is not None:
            staged._clock = lambda: now
        if snapshot is not None:
            load_positions.return_value = snapshot
        return await staged.submit(
            worker_run={"strategy_run_id": "worker-test", "account_scope": "kite:test"},
            trigger={"status": "triggered"},
            action_id=action_id,
        )

    async def previous_attempt(status, filled, *, broker_net=65):
        first = await submit()
        assert first["submitted"] and not first["complete"], first
        assert place_orders.call_args.kwargs["legs"][0]["quantity"] == 65
        ref = run.orders[-1]["legs"][0]["client_order_ref"]
        claim_rows.all.return_value = [{
            "ref": ref, "state": "working" if status == "OPEN" else "terminal",
            "broker_status": status, "filled_quantity": filled, "broker_order_id": "close-1",
            "autoslice": False,
        }]
        staged.order_terminal_status.return_value = {
            "close-1": status if status == "OPEN" else f"{status}|TERMINAL",
        }
        load_positions.return_value = positions(broker_net)
        place_orders.reset_mock()
        place_orders.return_value = {"legs": [{"index": 0, "order_id": "close-2"}]}
        store.claim_stage.reset_mock()
        return first["stage_digest"]

    def ingest_fills(*quantities, order_id="close-1", leg=None, reassigned=False):
        evidence = leg or {"transaction_type": "SELL", "tradingsymbol": symbol,
                           "instrument_token": 1234, "product": "NRML"}
        staged.order_fills.return_value = {order_id: [{
            **evidence, "trade_id": f"fill-{index}", "order_id": order_id, "quantity": quantity,
        } for index, quantity in enumerate(quantities)]}
        if reassigned:
            moved_result.mappings.return_value.all.return_value = staged.order_fills.return_value[order_id]

    return submit, previous_attempt, place_orders, store, ingest_fills, claim_rows


@pytest.mark.asyncio
@pytest.mark.parametrize("change,index,reason", [
    ("unchanged", None, None),
    ("manual", 0, "EXIT_POSITION_CHANGED"),
    ("manual", 1, "EXIT_POSITION_CHANGED"),
    ("net_shrank", 1, "EXIT_POSITION_CHANGED"),
    ("manual_partial", 1, "EXIT_POSITION_CHANGED"),
    ("round_trip", 1, "EXIT_POSITION_CHANGED"),
    ("generation", 1, "OPTION_EXIT_OWNER_CHANGED"),
    ("entry_fill", 1, "OPTION_EXIT_QUANTITY_CHANGED"),
    ("entry_working", 1, "BROKER_ORDER_WORKING"),
    ("other_product", None, None),
    ("extra_claim", 1, "EXIT_CLAIM_CHANGED"),
    ("peer", 1, "OPTION_EXIT_OWNERSHIP_UNVERIFIED"),
    ("filled", 1, "OPTION_EXIT_QUANTITY_CHANGED"),
    ("short", 1, "OPTION_EXIT_SHORT_NOT_CLOSED"),
    ("manual_short_closed", None, None),
    ("manual_short_missing", 1, "OPTION_EXIT_SHORT_NOT_CLOSED"),
    ("manual_short_stale", 1, "OPTION_EXIT_SHORT_NOT_CLOSED"),
    ("replacement", 1, "OPTION_EXIT_OWNERSHIP_UNVERIFIED"),
])
async def test_queued_protection_rechecks_each_leg(live_exit, monkeypatch, change, index, reason):
    from types import SimpleNamespace
    from backend.api.routers import worker_shared
    from backend.api.services import protection_runtime
    from backend.broker_api.orders import admission
    from backend.broker_api.orders.writer import OrderNotSent
    from backend.options.protection import shared_exit

    _, _, _, store, _, _ = live_exit
    run = store.get_run.return_value
    run.legs.append(dict(run.legs[0], leg_id="other", tradingsymbol="NIFTY26D2225900CE", instrument_token=1235))
    run.trades.append(dict(run.trades[0], leg_id="other"))
    net = [dict(exchange="NFO", product="NRML", tradingsymbol=item["tradingsymbol"],
                instrument_token=item["instrument_token"], quantity=65, day_buy_quantity=65, day_sell_quantity=0)
           for item in run.legs]
    if change == "net_shrank":
        for item in net:
            item.update(quantity=130, day_buy_quantity=130)
    if change == "short" or change.startswith("manual_short_"):
        run.legs.append(dict(run.legs[0], leg_id="short", tradingsymbol="NIFTY26D2225700CE",
                             instrument_token=1236, transaction_type="SELL"))
    if change.startswith("manual_short_"):
        run.trades.append(dict(leg_id="short", transaction_type="SELL", quantity=65))
        run.protection = {"structure_digest": "current"}
        net.append(dict(net[0], tradingsymbol="NIFTY26D2225700CE", instrument_token=1236,
                        quantity=0, day_sell_quantity=65))
        run.metadata["manual_intervention"] = dict(
            account_id="kite:test", option_run_id=run.strategy_run_id, generation="1",
            structure_digest="current", armed_at="2026-12-18T05:00:00+00:00",
            incident=dict(state="claimed", incident_id="observed", detected_at="2026-12-18T05:01:00+00:00",
                          legs=[dict(net[-1], expected=-65, remaining=0)]),
        )
    kite = Mock()
    kite.positions.return_value = {"net": net}
    kite.orders.return_value = [dict(net[1], product="MIS", status="OPEN")] if change == "other_product" else []
    monkeypatch.setattr(worker_shared, "_load_live_kite_for_account", lambda account: kite)
    monkeypatch.setattr(protection_runtime, "cancel_backup_stops", lambda *args, **kwargs: True)
    monkeypatch.setattr(protection_runtime, "autoslice_order", lambda *args: False)
    monkeypatch.setattr(StagedStructureExit, "_runs", lambda self: store)
    monkeypatch.setattr(StagedStructureExit, "resolve_run_for_worker_run", lambda self, **kw: (run, {}))
    store.claim_stage.side_effect = lambda _, claim, **kw: (True, run.orders.append(claim))
    peers = set()
    monkeypatch.setattr(shared_exit, "run_conflicts", lambda *args: peers)
    pending, sent, blocked = [], [], []
    monkeypatch.setattr(admission, "open_claims", lambda *args, **kw: (
        [] if kw["tradingsymbol"] == "NIFTY26D2225700CE" else pending
    ))

    async def basket(client, request, *args, before_send, **kwargs):
        results = []
        for i, order in enumerate(request.orders):
            ref = order.attribution["client_order_ref"]
            pending[:] = [dict(state="pending", side="SELL", client_order_ref=ref,
                               broker_order_id=None, filled_quantity=0)]
            if i == index:
                if change in ("manual", "net_shrank"):
                    position = next(item for item in net if item["tradingsymbol"] == order.tradingsymbol)
                    position.update(quantity=0 if change == "manual" else 65, day_sell_quantity=65)
                elif change == "manual_partial":
                    net[i].update(quantity=60, day_sell_quantity=5)
                elif change == "round_trip":
                    net[i].update(day_buy_quantity=130, day_sell_quantity=65)
                elif change == "generation":
                    run.metadata["structure_generation"] = 2
                elif change == "entry_fill":
                    run.trades.append(dict(leg_id="other", transaction_type="BUY", quantity=5))
                elif change == "entry_working":
                    kite.orders.return_value = [dict(net[i], status="OPEN", transaction_type="BUY")]
                elif change == "extra_claim":
                    pending.append(dict(state="unknown", client_order_ref="other"))
                elif change == "peer":
                    peers.add(("NFO", order.tradingsymbol, "NRML"))
                elif change == "short":
                    net.append(dict(net[0], tradingsymbol="NIFTY26D2225700CE", instrument_token=1236,
                                    quantity=-5, day_buy_quantity=0, day_sell_quantity=5))
                elif change == "manual_short_missing":
                    net.pop()
                elif change == "manual_short_stale":
                    run.metadata["structure_generation"] = 2
                elif change == "replacement":
                    run.metadata["manual_intervention"] = dict(incident=dict(
                        detected_at="2026-12-18T05:01:00+00:00", state="waiting",
                        legs=[dict(net[1], expected=65, remaining=0)],
                    ))
                else:
                    run.trades.append(dict(leg_id=run.orders[-1]["legs"][i]["leg_id"],
                                           transaction_type="SELL", quantity=5))
            try:
                await before_send(i, order)
            except OrderNotSent as exc:
                blocked.append((i, exc.detail))
                results.append(dict(index=i, not_sent=True))
            else:
                sent.append(i)
                results.append(dict(index=i, order_id=f"close-{i}"))
        return Mock(model_dump=Mock(return_value={"results": results}))

    state = SimpleNamespace(algo_worker_repository=SimpleNamespace(session_factory=MagicMock()),
                            algo_worker_orders_service=SimpleNamespace(place_basket=basket))
    await protection_runtime.submit_worker_protection_structure_exit(
        SimpleNamespace(app=SimpleNamespace(state=state)),
        {"strategy_run_id": "worker-test", "account_scope": "kite:test", "execution_mode": "live"},
        {"status": "triggered"},
    )
    assert blocked == ([] if index is None else [(index, reason)])
    assert sent == ([0, 1] if index is None else [1 - index])
    # Working orders and pending claims are checked before the fresh position read.
    assert kite.positions.call_count == (2 if change in {"entry_working", "extra_claim"} else 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot", ["missing_short", "explicit_zero", "empty"])
async def test_open_short_needs_closure_evidence_before_hedge_or_completion(live_exit, snapshot):
    submit, _, place, store, _, _ = live_exit
    run = store.get_run.return_value
    short = dict(run.legs[0], leg_id="short", tradingsymbol="NIFTY26D2225700CE",
                 instrument_token=1236, transaction_type="SELL")
    run.legs.append(short)
    run.trades.append(dict(short, quantity=65))
    positions = {}
    if snapshot != "empty":
        hedge = run.legs[0]["tradingsymbol"]
        positions["NFO", hedge, "NRML"] = BrokerPosition("NFO", hedge, 1234, "NRML", 65, 65, 0)
    if snapshot == "explicit_zero":
        symbol = short["tradingsymbol"]
        positions["NFO", symbol, "NRML"] = BrokerPosition("NFO", symbol, 1236, "NRML", 0, 0, 0)
    result = await submit(snapshot=positions)
    assert not result["complete"] and not result["submitted"]
    assert result["reason"] == "option_ownership_unverified"
    assert run.status == "entered"
    place.assert_not_awaited()
    store.claim_stage.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("short_open", [False, True])
async def test_manual_close_never_retargets_replacement_hedge(live_exit, short_open):
    submit, _, place, store, _, _ = live_exit
    run = store.get_run.return_value
    hedge = run.legs[0]
    run.metadata["manual_intervention"] = dict(incident=dict(
        state="claimed", needs_action="manual_leg_reopened",
        closed_legs=[dict(hedge, expected=65, remaining=0)],
        legs=[dict(hedge, expected=65, remaining=65)],
    ))
    symbol = hedge["tradingsymbol"]
    positions = {("NFO", symbol, "NRML"): BrokerPosition("NFO", symbol, 1234, "NRML", 65, 130, 65)}
    if short_open:
        short = dict(hedge, leg_id="short", tradingsymbol="NIFTY26D2225700CE",
                     instrument_token=1236, transaction_type="SELL")
        run.legs.append(short)
        run.trades.append(dict(short, quantity=65))
        symbol = short["tradingsymbol"]
        positions["NFO", symbol, "NRML"] = BrokerPosition("NFO", symbol, 1236, "NRML", -65, 0, 65)
    result = await submit(snapshot=positions)
    assert not result["complete"] and result["detail"]["reason"] == "option_ownership_unverified"
    if short_open:
        leg, = place.await_args.kwargs["legs"]
        assert (leg["leg_id"], leg["transaction_type"], leg["quantity"]) == ("short", "BUY", 65)
    else:
        place.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("case", "net", "buys", "sells"), [
    ("replacement", 65, 130, 65),
    ("replacement", 130, 195, 65),
    ("replacement", 60, 125, 65),
    ("next_day", 65, 130, 65),
    ("partial", 60, 65, 5),
])
async def test_deferred_leg_rechecks_turnover_on_replan(live_exit, case, net, buys, sells):
    from backend.strategies.market_session import IST

    submit, _, place, store, _, claim_rows = live_exit
    run = store.get_run.return_value
    symbol = run.legs[0]["tradingsymbol"]
    key = ("NFO", symbol, "NRML")
    before = BrokerPosition("NFO", symbol, 1234, "NRML", 65, 65, 0)

    async def refused(*, legs, **kwargs):
        ref = legs[0]["client_order_ref"]
        claim_rows.all.return_value = [dict(client_order_ref=ref, status="failed",
                                             error_json={"not_sent": True}, claim_state="not_sent")]
        return {"legs": [{"index": 0, "not_sent": True}]}

    place.side_effect = refused
    now = datetime(2026, 12, 17, 11, tzinfo=IST)
    assert (await submit(snapshot={key: before}, now=now))["reason"] == "stage_not_sent"
    original, = run.orders
    original_leg, = original["legs"]
    if case == "next_day":
        now += timedelta(days=1)
    place.reset_mock()
    place.side_effect = None
    after = BrokerPosition("NFO", symbol, 1234, "NRML", net, buys, sells)
    result = await submit(snapshot={key: after}, now=now)
    if case == "replacement":
        assert not result["submitted"] and result["reason"] == "option_ownership_unverified"
        place.assert_not_called()
        assert run.orders[0] == original and run.orders[-1]["state"] == "observed"
        store.claim_stage.assert_called_once()
    else:
        leg, = place.await_args.kwargs["legs"]
        assert leg["quantity"] == after.quantity
        assert leg["client_order_ref"] != original_leg["client_order_ref"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["expired", "exception", "expired_after_commit"])
async def test_shared_hedge_preclaim_refusal_is_run_scoped(live_exit, monkeypatch, failure):
    from backend.options.protection import shared_exit

    submit, _, place, store, _, _ = live_exit
    monkeypatch.setenv("OPTION_SHARED_HEDGE_RELEASE_ENABLED", "1")
    original = StagedStructureExit._plan_broker_exit

    async def stale(*args, **kwargs):
        planned = await original(*args, **kwargs)
        return (*planned[:4], ({}, [], kwargs["observed_at"] - 6))

    def claim(*args, **kwargs):
        if failure == "exception":
            raise RuntimeError("unavailable")
        if failure == "expired_after_commit":
            return True, None
        return kwargs["preclaim_check"](Mock()), None

    monkeypatch.setattr(StagedStructureExit, "_plan_broker_exit", stale)
    if failure == "expired_after_commit":
        monkeypatch.setattr(shared_exit, "monotonic", lambda: float("inf"))
    store.claim_stage.side_effect = claim
    result = await submit()
    assert result["option_run_id"] == "opt_run_test" and result["reason"] == "shared_hedge_review_required"
    assert not result["submitted"]
    place.assert_not_called()


@pytest.mark.asyncio
async def test_complete_close_waits_for_its_fill_even_with_another_broker_lot(live_exit):
    submit, previous_attempt, place_orders, store, ingest_fill, _ = live_exit
    digest = await previous_attempt("COMPLETE", 65)

    waiting = await submit()
    assert (waiting["submitted"], waiting["complete"], waiting["reason"]) == (False, False, "stage_fills_pending")
    assert waiting["stage_digest"] == digest
    assert waiting["orders"][0]["quantity"] == 65
    place_orders.assert_not_called()
    store.claim_stage.assert_not_called()

    ingest_fill(65)
    finished = await submit()
    assert finished["submitted"] and finished["complete"] and finished["orders"] == []
    assert store.save_run_if_status.call_args.args[0].status == "exited"
    place_orders.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["REJECTED", "CANCELLED"])
async def test_terminal_zero_fill_retries_same_digest(live_exit, status):
    submit, previous_attempt, place_orders, store, _, _ = live_exit
    digest = await previous_attempt(status, 0, broker_net=130)

    result = await submit()

    assert result["submitted"] and result["stage_digest"] == digest
    assert store.claim_stage.call_args.args[1]["attempt"] == 2
    assert place_orders.call_args.kwargs["legs"][0]["quantity"] == 65


@pytest.mark.asyncio
@pytest.mark.parametrize("unreadable", [False, True], ids=["open", "unreadable"])
async def test_unsettled_close_waits(live_exit, unreadable):
    submit, previous_attempt, place_orders, store, _, claim_rows = live_exit
    digest = await previous_attempt("COMPLETE" if unreadable else "OPEN", 0, broker_net=130)
    if unreadable:
        claim_rows.all.side_effect = RuntimeError("claim evidence unavailable")

    result = await submit()

    assert (result["submitted"], result["complete"], result["reason"]) == (False, False, "stage_fills_pending")
    assert result["stage_digest"] == digest
    place_orders.assert_not_called()
    store.claim_stage.assert_not_called()


@pytest.mark.asyncio
async def test_cancelled_close_retries_only_its_accounted_remainder(live_exit):
    submit, previous_attempt, place_orders, _, ingest_fill, _ = live_exit
    digest = await previous_attempt("CANCELLED", 30, broker_net=100)
    ingest_fill(20)

    waiting = await submit()
    assert waiting["reason"] == "stage_fills_pending"
    assert waiting["orders"][0]["quantity"] == 45
    place_orders.assert_not_called()

    ingest_fill(20, 10)
    result = await submit()

    assert result["submitted"] and result["stage_digest"] != digest
    assert place_orders.call_args.kwargs["legs"][0]["quantity"] == 35


@pytest.mark.asyncio
async def test_late_receipt_for_old_attempt_cannot_clear_newer_pending_fills(live_exit):
    submit, previous_attempt, place_orders, store, _, claim_rows = live_exit
    digest = await previous_attempt("CANCELLED", 0, broker_net=130)
    assert (await submit())["submitted"]
    place_orders.reset_mock()

    run = store.get_run.return_value
    first, second = run.orders
    run.orders.append(first)
    claim_rows.all.return_value.append({
        "ref": second["legs"][0]["client_order_ref"], "state": "terminal",
        "broker_status": "COMPLETE", "filled_quantity": 65, "broker_order_id": "close-2",
        "autoslice": False,
    })

    result = await submit()

    assert result["reason"] == "stage_fills_pending"
    assert result["stage_digest"] == digest
    place_orders.assert_not_called()


@pytest.mark.asyncio
async def test_owner_hedge_stage_requires_terminal_short_receipt_even_after_trade_ingestion(live_exit):
    submit, _, place_orders, store, ingest_fill, claim_rows = live_exit
    run = store.get_run.return_value
    run.status = "exiting"
    run.metadata["owner_exit_action"] = {"action_id": "owner-action"}
    short = {**run.legs[0], "leg_id": "short", "tradingsymbol": "NIFTY26D2225500CE",
             "instrument_token": 5678, "transaction_type": "SELL"}
    run.legs.append(short)
    run.trades.append({**short, "quantity": 65})
    cover = {**short, "transaction_type": "BUY", "client_order_ref": "short-ref",
             "order_id": "short-close", "quantity": 65}
    run.orders.append({"stage_digest": "short-stage", "account_id": "kite:test",
                       "action_id": "owner-action", "state": "submitted", "legs": [cover]})
    receipt = {"ref": "short-ref", "broker_order_id": "short-close", "broker_status": "OPEN",
               "state": "working", "filled_quantity": 65, "autoslice": False}
    claim_rows.all.return_value = [receipt]
    ingest_fill(65, order_id="short-close", leg=cover)

    waiting = await submit("owner-action")
    assert waiting["reason"] == "stage_fills_pending"
    assert any(trade.get("order_id") == "short-close" for trade in run.trades)
    place_orders.assert_not_called()

    receipt.update(state="terminal", broker_status="COMPLETE")
    assert (await submit("owner-action"))["submitted"]
    place_orders.assert_awaited_once()
    assert [leg["leg_id"] for leg in place_orders.call_args.kwargs["legs"]] == ["hedge"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "reassigned", "complete"), [
    ("COMPLETE", True, True), ("COMPLETE", False, False), ("OPEN", True, False),
])
async def test_flat_finalisation_requires_terminal_and_accounted_stage_fills(live_exit, status, reassigned, complete):
    submit, previous_attempt, place_orders, store, ingest_fill, _ = live_exit
    await previous_attempt(status, 65, broker_net=0)
    run = store.get_run.return_value
    # This run was already closed by another accounted receipt. The stage's own
    # broker fill is now assigned to the other run that held the shared contract.
    run.trades.append({"leg_id": "hedge", "transaction_type": "SELL", "quantity": 65, "order_id": "other-close"})
    ingest_fill(65, reassigned=reassigned)
    result = await submit()
    assert result["complete"] is complete
    assert result["reason"] == ("run_flat" if complete else "stage_fills_pending")
    if complete:
        saved = store.save_run_if_status.call_args.args[0]
        assert saved.status == "exited"
        assert saved.metadata["protection_exit_evidence"] == "broker_and_ledger_flat"
    else:
        store.save_run_if_status.assert_not_called()
    store.record_trades_once.assert_not_called()
    place_orders.assert_not_awaited()


@pytest.fixture
def restartable_exit(live_exit):
    """Recreate the sender and store over shared fake rows after each interruption."""
    from backend.broker_api.orders.writer import OrderNotSent
    from backend.options.execution.durable_store import DurableOptionRunStore
    from tests.options.test_options_execution_durable_store import _FakeSession

    _, _, _, seed_store, _, _ = live_exit
    run = seed_store.get_run.return_value
    session = _FakeSession()
    session.seed_run(run)
    symbol = run.legs[0]["tradingsymbol"]
    intents = []
    evidence = MagicMock()
    evidence.__enter__.return_value.execute.return_value.mappings.return_value.all.return_value = intents

    def restart(faults, *, on_accept=None):
        store = DurableOptionRunStore(session_factory=lambda: session)
        record = store.record_orders

        def persist(run_id, rows):
            faults.checkpoint("before_persistence")
            return record(run_id, rows)

        store.record_orders = persist

        async def place(*, legs, idempotency_key, **kwargs):
            (leg,) = legs
            try:
                order_id = faults.place(leg, idempotency_key)
            except OrderNotSent as refusal:
                # Emulate the order service's durable refusal, never infer it from timeout.
                intents.append({"client_order_ref": leg["client_order_ref"], "status": "failed",
                                "claim_state": "not_sent", "error_json": {"not_sent": True}})
                return {"legs": [{"index": 0, "error": refusal.detail}]}
            if on_accept:
                await on_accept()
            return {"legs": [{"index": 0, "order_id": order_id}]}

        staged = StagedStructureExit(
            session_factory=lambda: evidence, run_store=store, place_orders=place,
            clock=lambda: faults.now,
            load_broker_positions=AsyncMock(return_value={
                ("NFO", symbol, "NRML"): BrokerPosition("NFO", symbol, 1234, "NRML", 65, 65, 0),
            }),
        )
        staged.resolve_run_for_worker_run = lambda **_: (store.get_run(run.strategy_run_id), {})
        staged.order_fills = Mock(return_value={})
        staged.order_terminal_status = Mock(return_value={})

        async def submit(action_id=None):
            return await staged.submit(
                worker_run={"strategy_run_id": "worker-test", "account_scope": "kite:test"},
                trigger={"status": "triggered"}, action_id=action_id,
            )

        return submit, store

    return run, session, restart


@pytest.mark.asyncio
async def test_only_proven_no_send_releases_stage_for_retry(restartable_exit):
    from tests.strategies.faults import Faults

    run, _, restart = restartable_exit
    faults = Faults("before_send")
    submit, _ = restart(faults)
    refused = await submit()
    assert refused["reason"] == "stage_not_sent"
    assert refused["leg_outcomes"][0]["state"] == "not_sent"
    assert len(faults.attempts) == 1 and not faults.accepted and not faults.fills

    retry, store = restart(faults)
    assert (await retry())["submitted"]
    assert len(faults.attempts) == 2 and len(faults.accepted) == 1 and not faults.fills
    assert faults.attempts[0]["key"] != faults.attempts[1]["key"]
    assert store.get_run(run.strategy_run_id).orders[-1]["attempt"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["reply_lost", "before_persistence"])
async def test_protection_cannot_repeat_owner_send_even_past_lease(restartable_exit, fault):
    from backend.options.protection.evaluator import evaluate_option_rules
    from tests.strategies.faults import Faults, ProcessStopped

    run, session, restart = restartable_exit
    run.status = "exiting"
    run.metadata["owner_exit_action"] = {"action_id": "exit-A", "state": "active"}
    session.seed_run(run)
    faults = Faults(fault)
    token = run.legs[0]["instrument_token"]
    faults.publish(token, 120)
    protection, _ = restart(faults)
    contested = []

    async def stop_triggered():
        faults.advance(1)
        faults.publish(token, 80)
        if evaluate_option_rules(
            metrics={"combined_premium": faults.ticks[token]["last_price"]},
            rules=[{"role": "hard_stop", "metric": "combined_premium", "operator": "lte", "threshold": 90}],
            precedence=["hard_stop"],
        ):
            contested.append(await protection())

    owner, store = restart(faults, on_accept=stop_triggered)
    if fault == "reply_lost":
        assert (await owner("exit-A"))["reason"] == "stage_send_unknown"
        await stop_triggered()
    else:
        with pytest.raises(ProcessStopped, match="before_persistence"):
            await owner("exit-A")
    assert [result["reason"] for result in contested] == ["owner_exit_in_progress"]
    saved = store.get_run(run.strategy_run_id)
    assert saved.orders[-1]["state"] == ("unknown" if fault == "reply_lost" else "sending")
    assert saved.orders[0]["idempotency_key"] == faults.attempts[0]["key"]

    # A partial fill exists at the venue, invisible to this restarted app.
    faults.fill("close-1", 30)
    saved.metadata["owner_exit_action"]["state"] = "stalled"
    session.seed_run(saved)
    faults.advance(301)
    assert datetime.fromisoformat(saved.orders[0]["lease_until"]) < faults.now
    takeover, _ = restart(faults)
    result = await takeover()
    assert result["reason"] == "stage_send_unknown" and not result["complete"]
    assert result["stage_digest"] == saved.orders[0]["stage_digest"]
    assert len(faults.attempts) == len(faults.accepted) == 1
    assert faults.attempts[0]["leg"]["quantity"] == 65
    assert [fill["quantity"] for fill in faults.fills] == [30]

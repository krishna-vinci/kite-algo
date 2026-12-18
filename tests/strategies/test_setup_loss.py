from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from backend.strategies import setup_loss, setup_loss_monitor as monitor
from backend.strategies.setup_loss import StopCheck, net_day_pnl

NOW = datetime(2026, 9, 23, 6, tzinfo=timezone.utc)


def fill(trade, side, price, *, order="entry", quantity=10, at=NOW):
    return dict(instrument_token=1, product="MIS", trade_id=trade, order_id=order, side=side,
                quantity=quantity, price=price, at=at, cost={"total_charges": 25},
                charges=None, charges_status="estimated")


def test_closed_and_open_loss_at_threshold_partial_order_and_late_fees():
    rows = [fill("buy1", "BUY", 500), fill("buy2", "BUY", 500), fill("sell", "SELL", 400, order="exit")]
    positions = {(1, "MIS"): {"at": NOW, "mark": 305, "multiplier": 1}}
    net, quantities = net_day_pnl(rows, now=NOW, positions=positions)
    assert net == -3000 and quantities == {(1, "MIS"): 10}
    rows[0].update(charges_status="reconciled", charges=12)
    rows[1].update(charges_status="reconciled", charges=14)
    assert net_day_pnl(rows, now=NOW, positions=positions)[0] == -3001
    with pytest.raises(ValueError):
        net_day_pnl(rows + [rows[1]], now=NOW, positions=positions)
    rows[-1]["cost"] = None
    with pytest.raises(ValueError):
        net_day_pnl(rows, now=NOW, positions=positions)


def test_opening_quantity_adjusted_once_and_missing_or_stale_marks_refused():
    row = fill("carry", "BUY", 100, at=NOW - timedelta(days=1))
    row["product"] = "CNC"
    pos = {"at": NOW, "mark": 40, "adjusted_close": 50, "multiplier": 1}
    kwargs = dict(now=NOW, positions={(1, "CNC"): pos}, adjustments=[((1, "CNC"), 10)])
    assert net_day_pnl([row], **kwargs)[0] == -200
    pos["at"] = NOW - timedelta(minutes=3)
    with pytest.raises(ValueError):
        net_day_pnl([row], **kwargs)
    pos["at"] = NOW
    del pos["adjusted_close"]
    with pytest.raises(KeyError):
        net_day_pnl([row], **kwargs)


def test_closed_carry_has_no_current_mark_term():
    row = dict(exchange="NSE", net_quantity=0, buy_quantity=0, sell_quantity=10,
               last_updated_source="reconcile", last_reconciled_at=NOW,
               last_price=None, close_price=100, m2m=-80, buy_value=0, sell_value=920)
    aligned = SimpleNamespace(divergence_class="aligned", last_checked_at=NOW, residual_quantity=0,
                              attributed_quantity=0, manual_quantity=0, broker_quantity=0)
    opening = fill("carry", "BUY", 90, at=NOW - timedelta(days=1))
    close = fill("sale", "SELL", 92, order="sale")
    opening["product"] = close["product"] = "CNC"
    position = setup_loss._position(row, aligned, NOW)
    assert net_day_pnl([opening, close], now=NOW, positions={(1, "CNC"): position}) == (-105, {})


@pytest.mark.asyncio
async def test_unresolved_stop_still_alerts_after_hours_without_reducing(monkeypatch):
    monkeypatch.setattr(monitor, "_scopes", lambda _: {("kite:TEST", "closed-session")})
    monkeypatch.setattr(monitor, "_unresolved_stops", lambda _: [("closed-session", "pending-stop")])
    monkeypatch.setattr(monitor, "_in_session", lambda _: False)
    monkeypatch.setattr(monitor, "observe", Mock())
    page = Mock()
    monkeypatch.setattr(monitor, "alert_owner_nowait", page)
    executor = SimpleNamespace(reduce=AsyncMock())
    service = monitor.SetupLossMonitor(None, executor, {}, clock=lambda: NOW)

    await service.scan()

    executor.reduce.assert_not_called()
    monitor.observe.assert_not_called()
    assert page.call_args.kwargs["key"] == "setup-stop-outside-session:pending-stop"
    assert "positions and working orders" in page.call_args.kwargs["message"]


@pytest.mark.asyncio
async def test_timer_routes_only_verified_setup_short_to_governed_reducer(monkeypatch):
    from backend.api.services import interval_protection

    row = dict(instrument_type="EQ", exchange="NSE", tradingsymbol="TEST", instrument_token=1,
               product="MIS", net_quantity=-10)
    book = [row, {**row, "product": "CNC", "net_quantity": 20}]
    targets = monitor._verified_targets("A", "S", {1: "run"}, book, {1: -10})
    assert len(targets) == 1 and targets[0].close_side == "BUY" and targets[0].product == "MIS"
    with pytest.raises(ValueError):
        monitor._verified_targets("A", "S", {1: "run"}, [*book, {**row, "instrument_type": "PE"}], {1: -10})
    executor = SimpleNamespace(reduce=AsyncMock())
    monkeypatch.setattr(monitor, "_scopes", lambda _: {("A", "S")})
    monkeypatch.setattr(monitor, "_in_session", lambda _: True)
    monkeypatch.setattr(monitor, "observe", lambda *a, **kw: StopCheck(True, "latched", "stable", "grant"))
    monkeypatch.setattr(monitor, "_targets", lambda *a: targets)
    monkeypatch.setattr(monitor, "alert_owner", AsyncMock(return_value=False))
    monkeypatch.setattr(monitor, "alert_owner_nowait", Mock())
    pending = Mock(side_effect=[True, False])
    monkeypatch.setattr(interval_protection, "_orders_pending", pending)
    service = monitor.SetupLossMonitor(None, executor, {}, clock=lambda: NOW)
    await service.scan()
    executor.reduce.assert_not_called()
    service.wake(1, {})
    assert service.wakeup.is_set()
    await service.scan()
    target, authority = executor.reduce.await_args.args
    assert target == targets[0] and authority.operation_id == "stable"
    assert authority.kind == "setup_loss_stop" and target.strategy_id == "S"

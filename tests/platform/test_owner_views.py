"""Read-only owner screens: ownership split, result honesty and the shared Kite read."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.test_support import install_dependency_stubs  # noqa: E402

install_dependency_stubs()

from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.platform import owner_views  # noqa: E402
from backend.strategies.attribution_models import StrategyPositionProjection  # noqa: E402
from backend.strategies.daily_loss import FillFact  # noqa: E402
from backend.strategies.models import (  # noqa: E402
    HostedStrategy,
    StrategyJob,
    StrategyJobLog,
)
from backend.workflows.repository import Base  # noqa: E402

ACCOUNT = "kite:XJJ1"
OWNER = "app:admin"
NOW = datetime(2026, 12, 8, 7, 0, tzinfo=timezone.utc)
BEES = 2707457
CANONICAL = "81b6db4c-574b-4a79-b675-ab685f053b45"


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def _attach(connection, _record):
        cursor = connection.cursor()
        cursor.execute("ATTACH DATABASE ':memory:' AS public")
        for table in ("worker_live_execution_links", "live_order_intents"):
            cursor.execute(
                f"CREATE TABLE public.{table} (account_id TEXT, broker_order_id TEXT, strategy_run_id TEXT)"
            )

    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def _strategy(session, strategy_id="hs_1", name="Trend", mode="live"):
    session.add(
        HostedStrategy(
            id=strategy_id, owner_id=OWNER, name=name, template_id=f"hosted:{strategy_id}",
            default_execution_mode=mode, default_job_kind="finite", default_account_scope=ACCOUNT,
            max_duration_s=900, progress_deadline_s=300, stale_exit_policy="none", status="active",
            created_at=NOW, updated_at=NOW,
        )
    )


def _book(session, quantity, strategy_id="hs_1", exchange="NSE"):
    session.add(
        StrategyPositionProjection(
            account_id=ACCOUNT, strategy_id=strategy_id, execution_environment="live",
            identity_kind="canonical", identity_key=CANONICAL, canonical_instrument_id=CANONICAL, product="CNC",
            instrument_token=BEES,
            exchange=exchange, tradingsymbol="NIFTYBEES", net_quantity=quantity,
            projection_version=1, updated_at=NOW,
        )
    )


class FakeKite:
    def __init__(self, holdings, net):
        self._holdings, self._net = holdings, net

    def margins(self):
        return {"equity": {"available": {"live_balance": 1000.5, "cash": -5}, "utilised": {"debits": 10}}}

    def holdings(self):
        return self._holdings

    def positions(self):
        return {"net": self._net, "day": []}

    def mf_holdings(self):
        return [{"tradingsymbol": "INF1", "fund": "Index Fund", "quantity": 10.5, "average_price": 100,
                 "last_price": 110, "pnl": 0}]

    def mf_sips(self):
        return [{"sip_id": "S1", "instalment_amount": 1000, "status": "ACTIVE"}]

    def mf_orders(self):
        return []

    def profile(self):
        return {"meta": {"demat_consent": "ddpi"}}

    def orders(self):
        return [
            {"order_id": "1", "order_timestamp": datetime(2026, 12, 8, 9, 30), "tradingsymbol": "NIFTYBEES",
             "transaction_type": "SELL", "quantity": 1, "filled_quantity": 0, "status": "OPEN"}
        ]


def _holding(quantity, t1=0, exchange="BSE"):
    return {"exchange": exchange, "tradingsymbol": "NIFTYBEES", "instrument_token": 9, "product": "CNC",
            "quantity": quantity, "t1_quantity": t1, "last_price": 300.0, "close_price": 290.0,
            "average_price": 250.0, "pnl": 550.0}


def _position(quantity):
    return {"exchange": "NSE", "tradingsymbol": "NIFTYBEES", "instrument_token": BEES, "product": "CNC",
            "quantity": quantity, "last_price": 300.0, "average_price": 299.0, "pnl": 1.0, "m2m": 0.5}


def test_bought_today_belongs_to_the_strategy_and_the_old_holding_to_the_owner(session_factory):
    with session_factory() as session:
        _strategy(session)
        _book(session, 1)
        session.commit()
    view = owner_views.build_portfolio(
        FakeKite([_holding(10)], [_position(1)]), account_id=ACCOUNT, session_factory=session_factory
    )
    assert view["positions"][0]["strategies"] == [{"strategy_id": "hs_1", "name": "Trend", "quantity": 1}]
    assert view["holdings"][0]["strategies"] == []
    assert (view["positions"][0]["pnl"], view["positions"][0]["day_pnl"]) == (1.0, 0.5)
    # Spendable cash is Kite's live balance, never the opening "cash" figure.
    assert view["funds"]["available"] == 1000.5
    fund = view["mutual_funds"]["holdings"][0]
    assert (fund["value"], fund["pnl"]) == (1155.0, 105.0)


def test_next_day_the_share_is_found_in_the_holding_even_when_kite_calls_it_bse(session_factory):
    with session_factory() as session:
        _strategy(session)
        _book(session, 1)
        session.commit()
    view = owner_views.build_portfolio(
        FakeKite([_holding(10, t1=1)], []), account_id=ACCOUNT, session_factory=session_factory
    )
    row = view["holdings"][0]
    assert (row["quantity"], row["unsettled_quantity"], row["day_change"]) == (11, 1, 110.0)
    assert [item["quantity"] for item in row["strategies"]] == [1]
    assert view["orders"][0]["placed_at"] == "2026-12-08T09:30:00+05:30"
    assert view["orders"][0]["strategy"] is None


def test_one_kite_read_is_shared_and_a_failure_keeps_the_last_answer_marked_old(monkeypatch):
    moment = [100.0]
    monkeypatch.setattr(owner_views.clock, "monotonic", lambda: moment[0])
    cache, calls = owner_views.PortfolioCache(ttl_seconds=10), []

    def build(fail=False):
        calls.append(1)
        if fail:
            raise RuntimeError("kite is down")
        return {"as_of": "t", "stale": False}

    assert cache.read("a", lambda: build(fail=True)) is None
    moment[0] += 11
    assert cache.read("a", build)["stale"] is False
    cache.read("a", build)
    assert len(calls) == 2
    moment[0] += 11
    assert cache.read("a", lambda: build(fail=True)) == {"as_of": "t", "stale": True}
    # Another account never sees this one's figures.
    moment[0] += 11
    assert cache.read("b", lambda: build(fail=True)) is None


def _fill(signed, price, minutes):
    return FillFact(order_id=str(minutes), instrument_token=BEES, product="CNC", signed_quantity=signed,
                    price=price, effective_at=NOW + timedelta(minutes=minutes))


def test_trade_results_average_cost_including_a_flip():
    result = owner_views.trade_results([_fill(2, 100, 1), _fill(2, 110, 2), _fill(-5, 120, 3)])
    assert result["realized_pnl"] == 60.0  # four sold at 120 against an average of 105
    assert result["open"] == {(BEES, "CNC"): (-1, 120)}


def test_overview_reports_one_row_per_strategy(session_factory, monkeypatch):
    with session_factory() as session:
        _strategy(session)
        _strategy(session, "hs_2", "Never ran", "paper")
        _book(session, 1)
        for number, status in ((1, "stopped"), (2, "recovery_required")):
            session.add(
                StrategyJob(
                    id=f"job{number}", strategy_id="hs_1", version_id="v", owner_id=OWNER, account_scope=ACCOUNT,
                    job_kind="finite", execution_mode="live", status=status, attempt=1,
                    occurrence_key=f"manual:hs_1:{number}" if number == 1 else "sched:2026-12-08",
                    max_duration_s=900, progress_deadline_s=300,
                    recovery_required_at=NOW if number == 2 else None,
                    created_at=NOW + timedelta(minutes=number), updated_at=NOW,
                )
            )
            session.flush()
            session.add(StrategyJobLog(job_id=f"job{number}", attempt=1, seq=1, content=f"first\nrun {number}\n\n"))
        session.commit()
    monkeypatch.setattr(owner_views, "strategy_fills", lambda _factory, _row: [_fill(1, 297.33, 1)])
    view = owner_views.strategies_overview(OWNER, session_factory=session_factory, next_run=lambda _s: None)
    rows = {row["strategy_id"]: row for row in view["strategies"]}
    live = rows["hs_1"]
    assert live["last_run"]["job_id"] == "job2"
    assert live["last_run"]["last_line"] == "run 2"
    assert (live["last_run"]["scheduled"], live["last_run"]["replacement_blocked"]) == (True, True)
    assert live["holding"][0]["average_price"] == 297.33
    assert live["realized_pnl"] == 0.0
    assert rows["hs_2"]["last_run"] is None and rows["hs_2"]["fills"] is None
    assert [run["job_id"] for run in view["recent_runs"]] == ["job2", "job1"]
    assert view["recent_runs"][1]["scheduled"] is False
    assert owner_views.strategies_overview("app:other", session_factory=session_factory, next_run=lambda _s: None) == {
        "strategies": [], "recent_runs": [],
    }

    # The broker squared off one unit outside the app: the fills no longer match the
    # book, so no result is claimed.
    monkeypatch.setattr(
        owner_views, "strategy_fills", lambda _factory, _row: [_fill(1, 264, 1), _fill(1, 297, 2)]
    )
    view = owner_views.strategies_overview(OWNER, session_factory=session_factory, next_run=lambda _s: None)
    live = next(row for row in view["strategies"] if row["strategy_id"] == "hs_1")
    assert (live["fills"], live["realized_pnl"], live["holding"][0]["average_price"]) == (2, None, None)

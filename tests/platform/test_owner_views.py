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


def test_peek_holdings_is_account_bound_and_leaves_the_cache_untouched():
    cache = owner_views.PortfolioCache()
    assert cache.peek_holdings("a") is None
    holding = {"exchange": "NSE", "symbol": "INFY", "quantity": 1}
    snapshot = {"as_of": "t", "stale": False, "orders": [], "holdings": [{**holding, "pnl": 10}]}
    cache.read("a", lambda: snapshot)
    assert cache.peek_holdings("b") is None
    result = cache.peek_holdings("a")
    assert result == {"as_of": "t", "stale": False, "holdings": [holding]}
    result["holdings"][0]["quantity"] = 20
    assert cache.read("a", lambda: None)["holdings"][0]["quantity"] == 1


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


def test_practice_fill_pending_never_claims_flat_or_zero_pnl(session_factory):
    from backend.platform import strategy_overview
    from backend.strategies.attribution_models import StrategyProjectionState

    with session_factory.begin() as db:
        _strategy(db, mode="paper")
        db.add(StrategyProjectionState(account_id=ACCOUNT, strategy_id="hs_1", execution_environment="paper"))
    view = owner_views.strategies_overview(OWNER, session_factory=session_factory, next_run=lambda _: None)
    row = view["strategies"][0]
    assert row["holdings_updating"] and row["realized_pnl"] is None
    summary = strategy_overview.overview(session_factory, OWNER, next_run=lambda _: None, ticks={}, now=NOW)
    row = summary["strategies"][0]
    assert row["holds_text"] == "Updating holdings" and row["pnl"]["total"] is None
    with session_factory.begin() as db:
        db.query(StrategyProjectionState).one().last_rebuild_at = NOW
    view = owner_views.strategies_overview(OWNER, session_factory=session_factory, next_run=lambda _: None)
    assert not view["strategies"][0]["holdings_updating"]


def test_v2_pnl_uses_average_cost_and_last_close_for_a_carried_book(session_factory, monkeypatch):
    from backend.platform import strategy_pnl

    with session_factory.begin() as session:
        _strategy(session)
        _book(session, 1)

    def journal_unavailable(*args, **kwargs):
        raise RuntimeError("Journal unavailable")

    monkeypatch.setattr(strategy_pnl, "strategy_pnl", journal_unavailable)
    # Two bought yesterday at 100. One sold today at 112 and one remains at 115.
    monkeypatch.setattr(
        strategy_pnl, "strategy_fills",
        lambda *_args, **_kwargs: [_fill(2, 100, -1440), _fill(-1, 112, 1)],
    )
    context = strategy_pnl.StrategyPnlContext(
        session_factory, {BEES: {"last_price": 115, "ohlc": {"close": 110}}}, NOW,
    )
    token = strategy_pnl.pnl_context.set(context)
    try:
        assert strategy_pnl.get_strategy_pnl("hs_1", "live") == {
            "today": 7, "total": 27, "realized": 12, "unrealized": 15, "as_of": NOW,
        }
    finally:
        strategy_pnl.pnl_context.reset(token)


def test_v2_pnl_preserves_unknown_journal_values(monkeypatch):
    from backend.platform import strategy_pnl

    expected = {
        "today": None, "total": None, "realized": 25, "unrealized": None, "as_of": None,
    }
    monkeypatch.setattr(strategy_pnl, "strategy_pnl", lambda *args, **kwargs: {**expected, "net": None})
    assert strategy_pnl.get_strategy_pnl("hs_1", "live") == expected


def test_protection_check_is_scoped_to_one_held_structure():
    from types import SimpleNamespace
    from backend.platform.strategy_overview import _protection_check

    run = SimpleNamespace(strategy_run_id="run", metadata={
        "protection_metric_observations": {"index": {"checked_at": NOW.isoformat()}},
        "protection_metric_errors": {"index": "unavailable"},
        "manual_intervention": {"incident": {"state": "waiting", "deadline": NOW.isoformat()}},
    })
    assert _protection_check(run, {"run"}) == dict(
        checked_at=NOW, incomplete=True, intervention="waiting", deadline=NOW,
    )
    assert _protection_check(run, {"other", "run"}) is None
    assert _protection_check(run, set()) is None


def test_v2_option_overview_does_not_report_flat_run_legs():
    from types import SimpleNamespace

    from backend.options.execution.models import OptionRunState
    from backend.platform.strategy_overview import _next_text, _option_holdings

    coordinate = ("NFO", "NIFTY_TEST", "NRML")
    run = OptionRunState(
        strategy_run_id="opt_run_test", product="NRML", status="entered",
        protection={"expiry": "2026-12-22"},
        legs=[{"leg_id": "hedge", "exchange": "NFO", "tradingsymbol": "NIFTY_TEST", "quantity": 65}],
        completed_legs=["hedge"],
        trades=[
            {"leg_id": "hedge", "transaction_type": "BUY", "quantity": 65},
            {"leg_id": "hedge", "transaction_type": "SELL", "quantity": 65},
        ],
    )
    link = SimpleNamespace(option_run_id=run.strategy_run_id, execution_environment="live")
    holdings, covered = _option_holdings([(link, run)], {}, {coordinate})
    assert holdings == [] and covered == {coordinate}
    assert _next_text({}, run, None, lambda _: None, True) == "Managed until 22 Dec expiry. Closes by its rules."


def test_v2_overview_marks_only_a_failure_with_an_open_position(session_factory, monkeypatch):
    from backend.platform import strategy_overview, strategy_pnl

    with session_factory.begin() as session:
        _strategy(session, "hs_hold", "Holding", "live")
        _strategy(session, "hs_flat", "Flat", "live")
        _book(session, 1, strategy_id="hs_hold")
        for strategy_id in ("hs_hold", "hs_flat"):
            session.add(
                StrategyJob(
                    id=f"job-{strategy_id}", strategy_id=strategy_id, version_id="v", owner_id=OWNER,
                    account_scope=ACCOUNT, job_kind="finite", execution_mode="live", status="failed",
                    attempt=1, occurrence_key=f"manual:{strategy_id}:1", max_duration_s=900,
                    progress_deadline_s=300, last_error="HOSTED_ATTEMPT_STOPPED",
                    created_at=NOW, updated_at=NOW,
                )
            )
    monkeypatch.setattr(
        strategy_pnl, "strategy_fills",
        lambda _factory, strategy, environment=None: [_fill(1, 100, 1)] if strategy.id == "hs_hold" else [],
    )
    rows = {
        row["strategy_id"]: row
        for row in strategy_overview.overview(
            session_factory, OWNER, next_run=lambda _s: None,
            ticks={BEES: {"last_price": 110, "ohlc": {"close": 105}}}, now=NOW,
        )["strategies"]
    }

    holding = rows["hs_hold"]
    assert (holding["type"], holding["template_key"]) == ("code", None)
    assert (holding["tab"], holding["state"]) == ("active", "error")
    assert holding["needs_action"] == {
        "code": "FAILED_WITH_OPEN_POSITION",
        "text": "The run failed while the strategy still holds positions.",
    }
    assert holding["holds_text"] == "1 NIFTYBEES"
    assert (holding["pnl"]["today"], holding["pnl"]["total"]) == (10.0, 10.0)
    assert holding["last_event_text"] == "The strategy run stopped before it could finish."
    assert holding["raw_error"] == "HOSTED_ATTEMPT_STOPPED"

    flat = rows["hs_flat"]
    assert (flat["tab"], flat["state"]) == ("done", "done")
    assert flat["needs_action"] is None
    assert flat["holds_text"] == "" and flat["holdings"] == []
    assert flat["outcome_text"] == "The strategy run stopped before it could finish."


def test_v2_done_outcome_text_names_the_trigger_and_rounded_rupee_result():
    from types import SimpleNamespace

    from backend.platform.strategy_overview import _close_text

    run = SimpleNamespace(metadata={"paper_protection_exit": "trailing_stop"})
    assert _close_text({}, run, {"total": 578.0}) == "Trailing stop +₹578"
    assert _close_text({}, run, {"total": -185.0}) == "Trailing stop −₹185"
    assert _close_text(
        {"backend_protection_state": {"triggered_rule": "option:index_lower_boundary"}},
        None, {"total": 100.0},
    ) == "Range break +₹100"


# --- Strategies overview truth rules (closed / flat option runs) -------------------------------------

LEGS = [
    {"leg_id": "buy", "exchange": "NFO", "tradingsymbol": "NIFTY26D2225750CE", "quantity": 65, "lot_size": 65,
     "strike": 25750, "option_type": "CE"},
    {"leg_id": "sell", "exchange": "NFO", "tradingsymbol": "NIFTY26D2225850CE", "quantity": 65, "lot_size": 65,
     "strike": 25850, "option_type": "CE"},
]
OPEN = [
    {"leg_id": "buy", "transaction_type": "BUY", "quantity": 65, "price": 190},
    {"leg_id": "sell", "transaction_type": "SELL", "quantity": 65, "price": 120},
]
CLOSED = OPEN + [
    {"leg_id": "buy", "transaction_type": "SELL", "quantity": 65, "price": 200},
    {"leg_id": "sell", "transaction_type": "BUY", "quantity": 65, "price": 110},
]
TIME_EXIT = {"expiry": "2026-12-22", "rules": [
    {"key": "time_exit", "metric": "nse_minutes", "operator": "gte", "threshold": 11 * 60},
]}


def _option_row(session_factory, monkeypatch, *, status, trades, broker_open=(), fresh=True, last_error=None,
                one_off=True, env="live", increment=0, extra=None):
    from types import SimpleNamespace

    from backend.options.execution.models import OptionRunState
    from backend.platform import strategy_overview as module

    with session_factory.begin() as session:
        _strategy(session, "hs_o", "NIFTY bull call spread 25750/25850", env)
        session.add(StrategyJob(
            id="job-o", strategy_id="hs_o", version_id="v", owner_id=OWNER, account_scope=ACCOUNT,
            job_kind="finite", execution_mode=env, status="stopped", attempt=1, occurrence_key="manual:o:1",
            max_duration_s=900, progress_deadline_s=300, last_error=last_error, created_at=NOW, updated_at=NOW,
            params_snapshot={"structure": "bull_call_spread", "underlying": "NIFTY", "legs": LEGS if one_off else None},
        ))
    run = OptionRunState(
        strategy_run_id="opt_run_o", product="NRML", status=status, legs=[dict(leg) for leg in LEGS],
        protection=TIME_EXIT, trades=[dict(trade) for trade in trades], **(extra or {}),
    )
    link = SimpleNamespace(option_run_id="opt_run_o", execution_environment=env)
    monkeypatch.setattr(module, "linked_runs", lambda *a, **k: {"hs_o": [(link, run)]})
    view = module.BrokerView(fresh, broker_open)
    monkeypatch.setattr(module, "broker_exposure", lambda *a, **k: {ACCOUNT: view})
    monkeypatch.setattr(module, "broker_flat_coordinates", lambda *a, **k: {})
    late = NOW + timedelta(hours=increment)
    return module.overview(session_factory, OWNER, next_run=lambda _s: None, ticks={}, now=late)["strategies"][0]


def test_closed_run_with_ledger_residue_and_flat_broker_is_done_with_an_incident(session_factory, monkeypatch):
    # The bug: a closed spread whose ledger kept one leg open showed Error + "cannot account" + Exit now.
    residue = OPEN + [{"leg_id": "sell", "transaction_type": "BUY", "quantity": 65, "price": 110}]
    row = _option_row(session_factory, monkeypatch, status="exited", trades=residue)
    assert (row["tab"], row["state"]) == ("done", "done")
    assert row["needs_action"] is None and row["holdings"] == [] and row["holds_text"] == ""
    assert row["nearest_exit"] is None
    assert row["incident"]["code"] == "LEDGER_RESIDUE" and "NIFTY26D2225750CE" in row["incident"]["text"]


def test_residue_on_a_live_run_is_flat_when_a_fresh_broker_shows_nothing_open(session_factory, monkeypatch):
    row = _option_row(session_factory, monkeypatch, status="entered", trades=OPEN)
    assert (row["tab"], row["state"], row["holdings"], row["needs_action"]) == ("done", "done", [], None)
    assert row["incident"] is not None


def test_stale_broker_view_keeps_the_ledger_holding_without_an_error(session_factory, monkeypatch):
    row = _option_row(session_factory, monkeypatch, status="entered", trades=OPEN, fresh=False)
    assert (row["tab"], row["state"]) == ("active", "holding")
    assert len(row["holdings"]) == 2 and row["needs_action"] is None and row["incident"] is None


def test_broker_exposure_the_run_cannot_account_for_needs_action(session_factory, monkeypatch):
    row = _option_row(
        session_factory, monkeypatch, status="exited", trades=OPEN,
        broker_open={("NFO", "NIFTY26D2225750CE", "NRML")},
    )
    assert row["state"] == "error" and row["needs_action"]["code"] == "POSITION_UNACCOUNTED"
    assert [item["symbol"] for item in row["holdings"]] == ["NIFTY26D2225750CE"]


def test_flat_run_stored_as_exiting_shows_done(session_factory, monkeypatch):
    row = _option_row(session_factory, monkeypatch, status="exiting", trades=CLOSED)
    assert (row["tab"], row["state"], row["needs_action"], row["holdings"]) == ("done", "done", None, [])
    assert row["outcome_text"]


def test_holding_run_is_exiting_and_still_shows_its_holdings(session_factory, monkeypatch):
    row = _option_row(session_factory, monkeypatch, status="exiting", trades=OPEN, fresh=False)
    assert (row["tab"], row["state"]) == ("active", "exiting") and len(row["holdings"]) == 2


def test_missed_scheduled_run_of_a_one_off_trade_is_not_shown(session_factory, monkeypatch):
    row = _option_row(session_factory, monkeypatch, status="exited", trades=CLOSED, last_error="MISFIRE")
    assert row["raw_error"] is None
    assert "missed" not in (row["last_event_text"] or "").lower()
    assert "missed" not in (row["outcome_text"] or "").lower()


def test_overdue_clock_exit_is_not_the_nearest_exit(session_factory, monkeypatch):
    # 11:00 IST exit, "now" is 12:30 IST.
    held = _option_row(session_factory, monkeypatch, status="entered", trades=OPEN, fresh=False)
    assert len(held["holdings"]) == 2 and held["nearest_exit"] is None


def test_upcoming_exit_shows_while_holding(session_factory, monkeypatch):
    ahead = _option_row(session_factory, monkeypatch, status="entered", trades=OPEN, fresh=False, increment=-3)
    assert ahead["nearest_exit"]["rule"] == "time_exit" and ahead["nearest_exit"]["distance"] > 0


def test_flat_run_has_no_nearest_exit(session_factory, monkeypatch):
    flat = _option_row(session_factory, monkeypatch, status="exited", trades=CLOSED, increment=-3)
    assert flat["holdings"] == [] and flat["nearest_exit"] is None


def test_setup_risk_only_counts_its_pending_book_and_fresh_margin(session_factory):
    from backend.platform.strategy_overview import overview
    from backend.strategies.models import HostedExecutionRequest

    with session_factory.begin() as db:
        _strategy(db)
        _book(db, 7)
        for index, (mode, status, amount) in enumerate([
            ("live", "active", 120), ("live", "action_required", 40), ("paper", "active", 500),
            ("live", "consumed", 500), ("live", "released", 500),
        ]):
            db.add(HostedExecutionRequest(
                request_id=f"request-{index}", owner_id=OWNER, strategy_id="hs_1", canonical_strategy_id="hs_1",
                account_id=ACCOUNT, execution_environment=mode, strategy_run_id="r", version_id="v",
                source_sha256="s", policy_hash="p", plan_id=f"plan-{index}", plan_hash="p",
                authorization_mode="approval_based", hold_status=status, hold_notional_inr=amount,
                hold_margin_evidence={"usable": 3000 + index}, hold_margin_as_of=NOW - timedelta(seconds=index),
                idempotency_key=f"key-{index}", request_hash="h",
                hold_created_at=NOW, hold_valid_until=NOW + timedelta(days=1),
            ))

    def read(at):
        return overview(session_factory, OWNER, next_run=lambda _s: None, ticks={}, now=at)["strategies"][0]["risk"]

    risk = read(NOW)
    assert risk["pending_inr"] == 160 and risk["available_margin_inr"] == 3000
    assert risk["concentration"] == [
        {"underlying": "NIFTYBEES", "exchange": "NSE", "product": "CNC", "unit": "shares",
         "long_qty": 7, "short_qty": 0},
    ]
    assert read(NOW + timedelta(hours=1))["available_margin_inr"] is None


def test_setup_risk_keeps_hedges_products_and_unidentified_contracts_separate():
    from backend.platform.strategy_overview import _setup_risk

    call = {"exchange": "NFO", "product": "NRML", "run_id": "r", "option_type": "CE",
            "underlying": "NIFTY", "quantity": 65}
    risk = _setup_risk([
        call, {**call, "quantity": -65}, {**call, "option_type": "PE"}, {**call, "product": "MIS"},
        {**call, "underlying": None}, {**call, "underlying": "BANKNIFTY", "quantity": 30},
    ], [], NOW)
    assert (risk["covered"], risk["total"]) == (5, 6)
    assert [(g["underlying"], g["product"], g["unit"], g["long_qty"], g["short_qty"])
            for g in risk["concentration"]] == [
        ("BANKNIFTY", "NRML", "call units", 30, 0), ("NIFTY", "MIS", "call units", 65, 0),
        ("NIFTY", "NRML", "call units", 65, 65), ("NIFTY", "NRML", "put units", 65, 0),
    ]


def test_portfolio_reason_uses_the_saved_decision_only_for_matching_nifty_book():
    from types import SimpleNamespace

    # The immutable v3 publication remains identifiable even when the example changes.
    published = "660f7038497d035ebac351039781c95314e7cc64777e3582b74d4e28efb002f5"
    key = "NSE:TEST"
    target = dict(day="2026-12-21", month="2026-12", momentum={key: 2}, tokens={key: 100},
                  pullback={}, ranking=["NSE:EXPENSIVE", key], exposure=1, breadth=239 / 493)
    decision = SimpleNamespace(source_sha256=published, day=target["day"],
                               next_state={"target": target, "before": {}})
    assert owner_views._portfolio_reason(decision, {key: 2}) == dict(
        day=target["day"], breadth=239 / 493, momentum_fraction=1, trend_sessions=150,
        ranks={key: 2}, pullbacks=[],
    )
    assert owner_views._portfolio_reason(decision, {key: 1}) is None
    decision.source_sha256 = "unrelated"
    assert owner_views._portfolio_reason(decision, {key: 2}) is None

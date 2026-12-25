"""Journal v3 replay on scratch PostgreSQL. Run with ATTRIBUTION_PG_URL set."""

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json

import pytest
from sqlalchemy import text

from tests.integration.test_durable_strategy_attribution_postgres import (
    _exec, _rows, _scalar, disposable_db, seed_binding, seed_fill, seed_generation, seed_intent,
    seed_paper_account, seed_paper_order, seed_paper_trade, seed_run, seed_strategy, seed_token,
)
from backend.journaling.fill_reassignment import ReassignmentConflict, reassign_live_fill
from backend.journaling.live_projector import LiveJournalProjector
from backend.journaling.repository import JournalRepository
from backend.journaling.repositories.strategy_trades import POSITION_OBSERVATIONS
from backend.journaling.strategy_journal import StrategyJournal, load_trades
from backend.journaling.strategy_pnl import strategy_pnl, strategy_pnl_by_setup
from backend.options.execution.plan_binding import option_run_ledger_consistent
from backend.strategies.attribution import SqlAttributionStore, StrategyAttributionService


DAY = date(2026, 12, 16)
NOW = datetime(2026, 12, 16, 10, 5, tzinfo=timezone.utc)
OWNER = "app:o"
SYMBOL = "NIFTY26DEC25800CE"


def _seed_strategy(sf, name, *, account="kite:A", mode="live"):
    seed_strategy(sf, sid=name, account=account)
    seed_token(sf, token_id=f"t-{name}", account_scope=account)
    seed_run(sf, run_id=f"r-{name}", token_id=f"t-{name}", account=account, mode=mode)
    seed_binding(sf, run_id=f"r-{name}", sid=name, account=account, env=mode)


def _option(sf, sid, generation, lot=65):
    resolved_legs = [
        {"broker_symbol": SYMBOL, "side": "BUY", "option_type": "CE", "strike": 25800, "quantity": lot, "reference_price": 100},
        {"broker_symbol": "NIFTY26DEC25900CE", "side": "SELL", "option_type": "CE", "strike": 25900, "quantity": lot},
    ]
    plan = _scalar(sf, "SELECT gen_random_uuid()")
    _exec(sf, """
        INSERT INTO public.strategy_plans (
            plan_id, proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind, strategy_run_id, target_kind,
            payload, payload_sha256, proposal_status, plan_kind, plan_hash, logical_plan, resolved_plan,
            pinned_catalog_generation
        ) VALUES (
            :plan, gen_random_uuid(), :sid, 'kite:A', :sid, 'run_now', :worker, 'option_structure', '{}', 'test',
            'validated', 'option_structure', 'test', '{}', CAST(:resolved AS jsonb), :generation
        )
    """, {"plan": plan, "sid": sid, "worker": f"r-{sid}", "generation": generation,
          "resolved": json.dumps({"underlying": "NIFTY", "legs": resolved_legs})})
    legs = [{
        "leg_id": "hedge", "tradingsymbol": SYMBOL, "transaction_type": "BUY", "exchange": "NFO",
        "instrument_token": 25800, "quantity": lot,
    }]
    _exec(sf, """
        INSERT INTO public.option_run_states (strategy_run_id, strategy_name, product, status, legs)
        VALUES (:run, :sid, 'NRML', 'entered', CAST(:legs AS jsonb))
    """, {"run": f"opt-{sid}", "sid": sid, "legs": json.dumps(legs)})
    _exec(sf, """
        INSERT INTO public.strategy_plan_option_runs (
            plan_id, option_run_id, worker_run_id, strategy_id, account_id, execution_environment, phase
        ) VALUES (:plan, :run, :worker, :sid, 'kite:A', 'live', 'entry')
    """, {"plan": plan, "run": f"opt-{sid}", "worker": f"r-{sid}", "sid": sid})
    return plan


def _option_fill(sf, sid, number, side, *, minute, price, order=None, token=25800, leg="hedge", qty=65):
    order_id = order or number
    symbol = SYMBOL if token == 25800 else "NIFTY26DEC25900CE"
    at = datetime(2026, 12, 16, 4, minute, tzinfo=timezone.utc).isoformat()
    seed_intent(sf, order_id=order_id, run_id=f"r-{sid}")
    seed_fill(sf, order_id=order_id, trade_id=number, exchange="NFO", symbol=symbol,
              token=token, product="NRML", side=side, qty=qty, at=at)
    _exec(sf, "UPDATE public.order_trade_fills SET price = :price WHERE trade_id = :trade",
          {"price": price, "trade": number})
    _exec(sf, """
        UPDATE public.option_run_states SET trades = trades || CAST(:trade AS jsonb) WHERE strategy_run_id = :run
    """, {"run": f"opt-{sid}", "trade": json.dumps([{
        "order_id": order_id, "trade_id": number, "tradingsymbol": symbol, "quantity": qty,
        "price": price, "transaction_type": side, "leg_id": leg, "recorded_at": at,
    }])})


def _publish_live_book(sf, sid):
    service = StrategyAttributionService(SqlAttributionStore(session_factory=sf))
    return asyncio.run(service.publish(account_id="kite:A", strategy_id=sid, execution_environment="live"))


def _open_positions(sf, sid):
    service = StrategyAttributionService(SqlAttributionStore(session_factory=sf))
    return asyncio.run(service.open_positions(account_id="kite:A", strategy_id=sid, execution_environment="live"))


def _v2_fact_owner(sf, trade_id):
    rows = _rows(sf, """
        SELECT f.run_id::text AS fact_run_id, c.external_run_id
        FROM public.journal_execution_facts f
        JOIN public.journal_episodes ep ON ep.id = f.episode_id
        JOIN public.journal_execution_contexts c ON c.id = ep.execution_context_id
        WHERE f.source_fact_key = :source_key
    """, {"source_key": f"kite:A:{trade_id}"})
    assert len(rows) == 1
    return {"fact_run_id": rows[0][0], "external_run_id": rows[0][1]}


def test_dec16_reassignment_corrects_both_books_and_keeps_provenance(disposable_db):
    sf = disposable_db
    for sid in ("B", "C"):
        _seed_strategy(sf, sid)
    gen = seed_generation(sf, published_at="2026-12-16T03:00:00Z")
    _option(sf, "B", gen)
    _option(sf, "C", gen)
    _option_fill(sf, "B", "b-buy", "BUY", minute=0, price=100)
    _option_fill(sf, "C", "c-buy", "BUY", minute=1, price=170.75)
    _option_fill(sf, "B", "b-sell", "SELL", minute=2, price=110)
    _option_fill(sf, "B", "1325330", "SELL", minute=3, price=170.30, order="261216150351646")
    duplicate = _scalar(sf, "SELECT trades -> -1 FROM public.option_run_states WHERE strategy_run_id = 'opt-B'")
    # Before the audited correction the attribution books disagree with the broker.
    _publish_live_book(sf, "B")
    _publish_live_book(sf, "C")
    assert [row["net_quantity"] for row in _open_positions(sf, "B")] == [-65]
    assert [row["net_quantity"] for row in _open_positions(sf, "C")] == [65]
    repo = JournalRepository(sf)
    projector = LiveJournalProjector(repository=repo)
    projector.project()
    c_fact_run = _v2_fact_owner(sf, "c-buy")["fact_run_id"]
    b_fact_run = _v2_fact_owner(sf, "1325330")["fact_run_id"]
    assert b_fact_run != c_fact_run
    assert _v2_fact_owner(sf, "1325330")["external_run_id"] == "r-B"
    journal = StrategyJournal(sf, clock=lambda: NOW)
    with sf() as db, db.begin():
        journal.refresh_review(db, owner=OWNER, environment="live", day=DAY, now=NOW)
    before = journal.day(owner=OWNER, environment="live", day=DAY)
    initial_ids = {trade["strategy_id"]: trade["id"] for trade in before["trades"]}
    assert before["summary"]["closed"] == 0
    _exec(sf, "UPDATE public.journal_episodes SET notes = 'Owner note' WHERE id = :episode",
          {"episode": initial_ids["C"]})
    params = {
        "trade_id": "1325330", "order_id": "261216150351646",
        "from_option_run_id": "opt-B", "to_option_run_id": "opt-C", "to_leg_id": "hedge",
        "actor": OWNER, "reason": "Duplicate close consumed C's hedge",
    }
    with pytest.raises(LookupError):
        reassign_live_fill(sf, **{**params, "actor": "app:foreign"}, dry_run=False)
    assert reassign_live_fill(sf, **params)["dry_run"]
    assert _scalar(sf, "SELECT count(*) FROM public.journal_fill_reassignments") == 0
    audit = reassign_live_fill(sf, **params, dry_run=False)
    assert reassign_live_fill(sf, **params, dry_run=False) == audit
    with pytest.raises(ReassignmentConflict):
        reassign_live_fill(sf, **{**params, "reason": "a different correction"}, dry_run=False)
    _exec(sf, """
        UPDATE public.option_run_states SET trades = trades || CAST(:trade AS JSONB)
        WHERE strategy_run_id = 'opt-B'
    """, {"trade": json.dumps([duplicate])})
    assert _scalar(sf, "SELECT jsonb_array_length(trades) FROM public.option_run_states WHERE strategy_run_id = 'opt-B'") == 2
    assert _scalar(sf, "SELECT jsonb_array_length(trades) FROM public.option_run_states WHERE strategy_run_id = 'opt-C'") == 2
    assert _open_positions(sf, "B") == [] and _open_positions(sf, "C") == []
    assert _scalar(sf, """
        SELECT strategy_run_id FROM public.live_order_intents WHERE broker_order_id = '261216150351646'
    """) == "r-B"
    corrected_fact = _v2_fact_owner(sf, "1325330")
    assert corrected_fact["external_run_id"] == "r-C"
    assert corrected_fact["fact_run_id"] == c_fact_run
    projector.project()
    projector.project()
    after = journal.day(owner=OWNER, environment="live", day=DAY)
    trades = {trade["strategy_id"]: trade for trade in after["trades"]}
    assert {sid: trade["id"] for sid, trade in trades.items()} == initial_ids
    assert trades["C"]["notes"][0]["text"] == "Owner note"
    c_fill = trades["C"]["legs"][0]["fills"][-1]
    assert c_fill["order_id"] == "261216150351646" and c_fill["reassignment_id"] == audit["reassignment_id"]
    assert trades["C"]["pnl"]["gross"] == Decimal("-29.25")
    assert trades["B"]["pnl"]["gross"] == Decimal("650")
    assert after["summary"]["win_rate"] == 0.5
    assert after["incidents"][0]["kind"] == "repair"
    assert strategy_pnl("C", "live", session_factory=sf, now=NOW)["today"] == Decimal("-29.25")
    comparison = journal.performance(owner=OWNER, environment="live", start=DAY, end=DAY, group="template")
    assert len(comparison["rows"]) == 1
    assert comparison["rows"][0]["metrics"]["trades"] == 2
    assert comparison["account_total"]["net"] == Decimal("620.75")
    assert comparison["account_total"]["max_drawdown"] == Decimal("29.25")


def test_code_replay_crossing_fill_practice_and_late_review(disposable_db):
    sf = disposable_db
    _seed_strategy(sf, "code", account="kite:paper-a", mode="paper")
    seed_paper_account(sf)
    seed_run(sf, run_id="r-code-next", token_id="t-code", account="kite:paper-a", mode="paper")
    seed_binding(sf, run_id="r-code-next", sid="code", account="kite:paper-a", env="paper")
    for trade_id, side, qty, run, price, minute in (
        ("first", "buy", 2, "r-code", 100, 0),
        ("cross", "sell", 3, "r-code-next", 110, 1),
    ):
        seed_paper_order(sf, order_id=trade_id, run_id=run)
        seed_paper_trade(sf, order_id=trade_id, trade_id=trade_id, side=side, qty=qty,
                         at=f"2026-12-16T04:0{minute}:00+00:00")
        _exec(sf, "UPDATE public.paper_trades SET price = :price WHERE trade_id = :trade", {"trade": trade_id, "price": price})
    _exec(sf, """
        INSERT INTO public.paper_positions (account_scope, instrument_token, product, net_quantity, average_price, updated_at)
        VALUES ('kite:paper-a', 738561, 'CNC', -1, 110, '2026-12-16T04:02:00Z')
    """)
    service = StrategyJournal(sf, clock=lambda: NOW)
    with sf() as db, db.begin():
        service.refresh_review(db, owner=OWNER, environment="paper", day=DAY, now=NOW)
    day = service.day(owner=OWNER, environment="paper", day=DAY)
    assert day["review"]["status"] == "final"
    assert day["summary"]["closed"] == 1 and day["summary"]["open"] == 1
    assert day["trades"][0]["legs"][0]["fills"][-1]["quantity"] == 2
    assert day["trades"][1]["legs"][0]["fills"][0]["quantity"] == 1
    first_ids = [trade["id"] for trade in day["trades"]]
    seed_paper_order(sf, order_id="cover", run_id="r-code-next")
    seed_paper_trade(sf, order_id="cover", trade_id="cover", side="buy", qty=1, at="2026-12-16T04:03:00Z")
    with sf() as db, db.begin():
        service.refresh_review(db, owner=OWNER, environment="paper", day=DAY, now=NOW + timedelta(minutes=1))
    day = service.day(owner=OWNER, environment="paper", day=DAY)
    assert [trade["id"] for trade in day["trades"]] == first_ids
    assert day["summary"]["closed"] == 2 and day["summary"]["net"] == Decimal(30)
    assert "Closed trades 2" in day["review"]["text"]
    assert service.performance(owner=OWNER, strategy_id="code", environment="live", start=DAY, end=DAY)["metrics"]["trades"] == 0


def _protection_metric_snapshot(sf, option_run_id, observed_at, mtm, index):
    metadata = {
        "protection_metrics": {"strategy_mtm": mtm, "index_ltp": index},
        "protection_metric_observations": {
            "strategy_mtm": {"available": True, "observed_at": observed_at},
            "index_ltp": {"available": True, "observed_at": observed_at},
        },
    }
    _exec(sf, """
        UPDATE public.option_run_states SET metadata = metadata || CAST(:metadata AS jsonb)
        WHERE strategy_run_id = :run
    """, {"metadata": json.dumps(metadata), "run": option_run_id})


def test_latest_mark_per_product_at_cutoff_is_account_and_mode_scoped(request):
    sf = request.getfixturevalue("disposable_db")
    _exec(sf, """
        INSERT INTO public.journal_v3_position_observations VALUES
            ('paper','A',10,'CNC','2026-12-15',1,90),
            ('paper','A',10,'CNC','2026-12-16',2,95),
            ('paper','A',10,'CNC','2026-12-17',3,100),
            ('paper','A',10,'MIS','2026-12-15',0,NULL),
            ('paper','A',20,'CNC','2026-12-17',4,110),
            ('paper','A',30,'CNC','2026-12-15',5,120),
            ('live','A',10,'MIS','2026-12-16',6,130),
            ('paper','B',10,'MIS','2026-12-16',7,140)
    """)
    args = dict(environment="paper", account="A", cutoff="2026-12-16")
    rows = _rows(sf, POSITION_OBSERVATIONS, args)
    assert [(r.instrument_token, r.product, r.quantity, r.mark) for r in rows] == [
        (10, "CNC", 2, 95), (10, "MIS", 0, None), (30, "CNC", 5, 120)
    ]
    assert not _rows(sf, POSITION_OBSERVATIONS, dict(args, cutoff="2026-12-14"))


def test_practice_minute_marks_keep_current_ticks_and_position_changes(disposable_db):
    sf = disposable_db
    seed_paper_account(sf)
    _exec(sf, """
        INSERT INTO public.paper_positions
            (account_scope, instrument_token, net_quantity, average_price, updated_at)
        VALUES ('kite:paper-a', 101, -2, 100, '2026-12-16T04:00:01Z')
    """)

    def update(at, qty, pnl):
        _exec(sf, """
            UPDATE public.paper_positions SET updated_at = :at, net_quantity = :qty, unrealized_pnl = :pnl
            WHERE account_scope = 'kite:paper-a' AND instrument_token = 101
        """, {"at": f"2026-12-16T04:{at}Z", "qty": qty, "pnl": pnl})

    def history():
        return [tuple(row) for row in _rows(sf, """
            SELECT to_char(observed_at AT TIME ZONE 'UTC', 'MI:SS'), quantity, mark
            FROM public.journal_v3_position_observations
            WHERE environment = 'paper' AND account_id = 'kite:paper-a' AND instrument_token = 101
            ORDER BY observed_at
        """)]

    update("00:04", -2, 4)
    update("00:55", -2, 10)
    assert _scalar(sf, "SELECT unrealized_pnl FROM public.paper_positions WHERE instrument_token = 101") == 10
    assert history() == [("00:01", -2, 100)]
    update("01:03", -2, 6)
    update("01:20", -2, 8)
    update("01:44", -1, 4)
    update("01:53", 0, 0)
    assert history() == [
        ("00:01", -2, 100), ("00:55", -2, 95), ("01:20", -2, 96),
        ("01:44", -1, 96), ("01:53", 0, None),
    ]
    update("01:57", 1, 0)
    update("03:12", 1, 7)
    _exec(sf, "DELETE FROM public.paper_positions WHERE instrument_token = 101")
    assert history()[-2:] == [("01:57", 1, 100), ("03:12", 1, 107)]


def test_option_protection_retains_both_ticks_in_one_minute(disposable_db):
    sf = disposable_db
    _seed_strategy(sf, "opt")
    _option(sf, "opt", seed_generation(sf, published_at="2026-12-16T03:00:00Z"))
    _protection_metric_snapshot(sf, "opt-opt", "2026-12-16T04:01:00+00:00", 20, 25712)
    _protection_metric_snapshot(sf, "opt-opt", "2026-12-16T04:01:01+00:00", -46, 25730)
    assert _scalar(sf, """SELECT array_agg(mtm ORDER BY observed_at)
        FROM public.journal_v3_protection_observations WHERE option_run_id = 'opt-opt'""") == [20, -46]


def test_overnight_code_pnl_today_is_the_change_since_prior_close(disposable_db):
    sf = disposable_db
    _seed_strategy(sf, "code", account="kite:paper-a", mode="paper")
    seed_paper_account(sf)
    seed_paper_order(sf, scope="kite:paper-a", order_id="buy-y", run_id="r-code")
    seed_paper_trade(sf, scope="kite:paper-a", order_id="buy-y", trade_id="buy-y", side="buy", qty=2,
                     at="2026-12-15T04:00:00+00:00")
    _exec(sf, "UPDATE public.paper_trades SET price = 90 WHERE trade_id = 'buy-y'")
    _exec(sf, """
        INSERT INTO public.paper_positions
            (account_scope, instrument_token, product, net_quantity, average_price, unrealized_pnl, updated_at)
        VALUES ('kite:paper-a', 738561, 'CNC', 2, 90, 40, '2026-12-16T05:00:00Z')
    """)
    _exec(sf, """
        INSERT INTO public.journal_v3_position_observations
            (environment, account_id, instrument_token, product, observed_at, quantity, mark)
        VALUES ('paper', 'kite:paper-a', 738561, 'CNC', '2026-12-15T10:00:00Z', 2, 100)
    """)
    pnl = strategy_pnl("code", "paper", session_factory=sf, now=NOW)
    assert pnl["total"] == Decimal("40")
    assert pnl["today"] == Decimal("20")
    assert pnl["realized"] == Decimal("0")
    assert pnl["unrealized"] == Decimal("40")
    assert pnl["as_of"] == datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc)
    from backend.platform.strategy_pnl import StrategyPnlContext, get_strategy_pnl, pnl_context

    context = StrategyPnlContext(sf, {}, NOW)
    token = pnl_context.set(context)
    try:
        assert get_strategy_pnl("code", "paper") == {
            key: pnl[key] for key in ("today", "total", "realized", "unrealized", "as_of")
        }
        assert context.averages[("code", "paper")] == {(738561, "CNC"): 90}
    finally:
        pnl_context.reset(token)


def test_overview_batches_by_mode_without_blending_cost_basis(disposable_db, monkeypatch):
    from backend.platform import strategy_pnl as view

    sf = disposable_db
    seed_paper_account(sf)
    for sid, price in (("first", 90), ("second", 105)):
        _seed_strategy(sf, sid, account="kite:paper-a", mode="paper")
        seed_paper_order(sf, scope="kite:paper-a", order_id=sid, run_id=f"r-{sid}")
        seed_paper_trade(sf, scope="kite:paper-a", order_id=sid, trade_id=sid, side="buy", qty=1,
                         at="2026-12-16T04:00:00+00:00")
        _exec(sf, "UPDATE public.paper_trades SET price = :price WHERE trade_id = :sid", {"price": price, "sid": sid})
    _exec(sf, """
        INSERT INTO public.paper_positions
            (account_scope, instrument_token, product, net_quantity, average_price, unrealized_pnl, updated_at)
        VALUES ('kite:paper-a', 738561, 'CNC', 2, 97.5, 25, '2026-12-16T05:00:00Z')
    """)
    context = view.StrategyPnlContext(sf, {}, NOW)
    context.preload(OWNER, {"paper", "live"})
    monkeypatch.setattr(view, "strategy_pnl", lambda *a, **kw: pytest.fail("unexpected per-row read"))
    token = view.pnl_context.set(context)
    try:
        for sid, price in (("first", 90), ("second", 105)):
            assert view.get_strategy_pnl(sid, "paper")["total"] == 110 - price
            assert context.averages[sid, "paper"] == {(738561, "CNC"): price}
            assert view.get_strategy_pnl(sid, "live")["total"] == 0
            assert not context.averages[sid, "live"]
    finally:
        view.pnl_context.reset(token)


def test_summary_keeps_nested_order_links_and_exit_reason_without_failed_history(disposable_db):
    from backend.journaling.fill_reassignment import option_order_ids
    from backend.journaling.repositories.strategy_trades import load_strategy_evidence
    from backend.journaling.strategy_journal import load_trades

    sf = disposable_db
    _seed_strategy(sf, "opt")
    _option(sf, "opt", seed_generation(sf, published_at="2026-12-16T03:00:00Z"))
    _option_fill(sf, "opt", "entry", "BUY", minute=0, price=100)
    _option_fill(sf, "opt", "exit", "SELL", minute=2, price=102)
    failed = {"stage_digest": "refused", "state": "rejected", "legs": [{"order_id": None}]}
    stages = [
        {"order_id": "entry"}, {"legs": [{"order_id": 123}]},
        {"legs": [{"children": [{"order_id": "child"}]}]},
        {"legs": [{"order_id": "exit"}], "reason": "max_loss"},
        {"legs": [{"physical_orders": [{"order_id": "exit"}]}], "reason": "target"},
    ]
    history = [failed] * 100 + stages + [failed]
    _exec(sf, "UPDATE public.option_run_states SET orders=CAST(:data AS jsonb) WHERE strategy_run_id='opt-opt'", {"data": json.dumps(history)})
    args = dict(owner=OWNER, environment="live", cutoff=NOW)
    def read(compact):
        with sf() as db:
            return next(load_strategy_evidence(db, pnl_summary=compact, **args))[2]["opt-opt"]

    assert read(True)["orders"] == history  # An open run always retains its full history.
    _exec(sf, "UPDATE public.option_run_states SET status='exited' WHERE strategy_run_id='opt-opt'")
    full, summary = read(False), read(True)
    assert full["orders"] == history and summary["orders"] == stages
    assert option_order_ids(summary) == option_order_ids(full) == {"entry", "exit", "123", "child"}
    with sf() as db:
        trades, _ = load_trades(db, observations="latest", **args)
        assert trades == load_trades(db, **args)[0]
        assert trades[0]["exit"]["reason"] == "target"


def test_summary_pnl_uses_latest_priced_mark_at_cutoff(request):
    sf = request.getfixturevalue("disposable_db")
    _seed_strategy(sf, "opt")
    _option(sf, "opt", seed_generation(sf, published_at="2026-12-16T03:00:00Z"))
    _option_fill(sf, "opt", "entry", "BUY", minute=0, price=100)
    _exec(sf, """
        INSERT INTO public.journal_v3_protection_observations VALUES
            ('opt-opt','2026-12-16T03:59Z',1000,25000),
            ('opt-opt','2026-12-16T04:01Z',20,25001),
            ('opt-opt','2026-12-16T04:02Z',-46,25002),
            ('opt-opt','2026-12-16T04:03Z',NULL,25003),
            ('opt-opt','2026-12-16T04:09Z',300,25004)
    """)
    for minute, expected in [(0, None), (1, 20), (3, -46), (8, -46), (9, 300)]:
        cutoff = NOW.replace(hour=4, minute=minute)
        with sf() as db:
            full, _ = load_trades(db, environment="live", strategy_id="opt", cutoff=cutoff)
        summary = strategy_pnl("opt", "live", session_factory=sf, now=cutoff)
        assert summary["total"] == full[0]["pnl"]["gross"] == expected
        assert summary["as_of"] == full[0]["pnl"]["as_of"]
        with sf() as db:
            setups = strategy_pnl_by_setup(db, owner=OWNER, environment="live", now=cutoff, summary_only=True)
            assert setups["opt"][0] == summary
    assert full[0]["max_drawdown"] == 66


def test_trigger_evidence_metrics_and_incidents(disposable_db):
    sf = disposable_db
    _seed_strategy(sf, "opt")
    gen = seed_generation(sf, published_at="2026-12-16T03:00:00Z")
    plan = _option(sf, "opt", gen)
    _option_fill(sf, "opt", "entry", "BUY", minute=0, price=100.4)
    _exec(sf, """
        INSERT INTO public.strategy_plan_execution_events
            (plan_id, step_no, event, broker_order_id, filled_quantity, actor_id, detail)
        VALUES (:plan, 1, 'filled', 'entry', 65, 'test', '{}'::jsonb)
    """, {"plan": plan})
    _protection_metric_snapshot(sf, "opt-opt", "2026-12-16T04:01:00+00:00", 20, 25712)
    _protection_metric_snapshot(sf, "opt-opt", "2026-12-16T04:02:00+00:00", -46, 25730)
    _protection_metric_snapshot(sf, "opt-opt", "2026-12-16T04:04:00+00:00", 300, 25746)
    state = {
        "status": "triggered",
        "triggered_rule": "option:premium_target",
        "exit_claim_id": "claim-1",
        "exit_claimed_at": "2026-12-16T04:04:00+00:00",
        "details": {
            "option_rule": {
                "key": "premium_target", "label": "Premium target", "metric": "premium_change_pct",
                "role": "profit_target", "operator": "gte", "threshold": 5.0,
            },
            "option_metrics": {"premium_change_pct": 6.53},
            "option_run_id": "opt-opt",
        },
    }
    _exec(sf, """
        UPDATE public.algo_worker_runs SET runtime_state_json = CAST(:state AS jsonb)
        WHERE strategy_run_id = 'r-opt'
    """, {"state": json.dumps({"backend_protection": {"rules": []}, "backend_protection_state": state})})
    orders = [
        {"stage_digest": "stage-1", "attempt": 1, "state": "rejected", "reason": "price_outside_band",
         "resolved_at": "2026-12-16T04:03:30+00:00"},
        {"stage_digest": "stage-1", "attempt": 2, "state": "rejected", "reason": "price_outside_band",
         "resolved_at": "2026-12-16T04:03:40+00:00"},
    ]
    _exec(sf, """
        UPDATE public.option_run_states SET orders = CAST(:orders AS jsonb), status = 'exited'
        WHERE strategy_run_id = 'opt-opt'
    """, {"orders": json.dumps(orders)})
    _option_fill(sf, "opt", "exit", "SELL", minute=5, price=105.0)

    day = StrategyJournal(sf, clock=lambda: NOW).day(owner=OWNER, environment="live", day=DAY)
    assert len(day["trades"]) == 1
    trade = day["trades"][0]
    assert trade["status"] == "closed"
    assert trade["exit"] == {
        "reason": "target", "rule": "premium_target", "level": 5.0, "value": 6.53,
        "unit": "percent", "triggered_at": datetime(2026, 12, 16, 4, 4, tzinfo=timezone.utc),
    }
    assert trade["max_gain"] == Decimal("300")
    assert trade["max_drawdown"] == Decimal("66")
    assert trade["index"] == {
        "symbol": "NIFTY", "entry": Decimal("25712"), "exit": Decimal("25746"), "move": Decimal("34"),
    }
    assert trade["slippage"] == Decimal("-26")
    groups = {(incident["kind"], incident["reason"]): incident["count"] for incident in day["incidents"]}
    assert groups[("stage_refusal", "price_outside_band")] == 2
    assert groups[("retry", "option_exit_stage")] == 1
    assert {incident["kind"] for incident in trade["incidents"]} == {"stage_refusal", "retry"}


def _seed_paper_round_trip(sf, prefix, *, side_at, sell_at, qty=2, buy_price=100, sell_price=110):
    seed_paper_order(sf, scope="kite:paper-a", order_id=f"{prefix}-buy", run_id="r-review")
    seed_paper_order(sf, scope="kite:paper-a", order_id=f"{prefix}-sell", run_id="r-review")
    seed_paper_trade(sf, scope="kite:paper-a", order_id=f"{prefix}-buy", trade_id=f"{prefix}-buy",
                     side="buy", qty=qty, at=side_at)
    seed_paper_trade(sf, scope="kite:paper-a", order_id=f"{prefix}-sell", trade_id=f"{prefix}-sell",
                     side="sell", qty=qty, at=sell_at)
    _exec(sf, "UPDATE public.paper_trades SET price = :price WHERE trade_id = :trade",
          {"price": buy_price, "trade": f"{prefix}-buy"})
    _exec(sf, "UPDATE public.paper_trades SET price = :price WHERE trade_id = :trade",
          {"price": sell_price, "trade": f"{prefix}-sell"})


def test_daily_review_after_close_late_fill_refresh_and_archive(disposable_db):
    sf = disposable_db
    _seed_strategy(sf, "review", account="kite:paper-a", mode="paper")
    seed_paper_account(sf)
    _seed_paper_round_trip(
        sf, "prior", side_at="2026-12-15T04:00:00+00:00", sell_at="2026-12-15T04:10:00+00:00",
        qty=1, buy_price=100, sell_price=110,
    )
    _seed_paper_round_trip(
        sf, "one", side_at="2026-12-16T04:00:00+00:00", sell_at="2026-12-16T04:10:00+00:00",
    )
    _exec(sf, """
        INSERT INTO public.exchange_calendar_source_documents
            (source_document_id, exchange, segment, official_source_reference,
             official_source_document_sha256, canonical_csv_sha256, parser_version,
             calendar_version, actor, reason)
        VALUES (1, 'NSE', 'CM', 'ref', repeat('a', 64), repeat('b', 64), 'test', 1, 'test', 'test')
    """)
    _exec(sf, """
        INSERT INTO public.exchange_calendar_sessions
            (exchange, segment, session_date, calendar_version, session_type, verified, source_document_id)
        VALUES ('NSE', 'CM', DATE '2026-12-16', 1, 'REGULAR', TRUE, 1)
    """)
    service = StrategyJournal(sf, clock=lambda: datetime(2026, 12, 16, 10, 5, tzinfo=timezone.utc))
    service.maintain(now=service.clock(), previous=datetime(2026, 12, 16, 9, 50, tzinfo=timezone.utc))
    day = service.day(owner=OWNER, environment="paper", day=DAY)
    assert day["review"]["status"] == "final"
    assert "Closed trades 1" in day["review"]["text"]

    _seed_paper_round_trip(
        sf, "two", side_at="2026-12-16T04:20:00+00:00", sell_at="2026-12-16T04:30:00+00:00",
        qty=1, buy_price=100, sell_price=105,
    )
    later = datetime(2026, 12, 16, 10, 7, tzinfo=timezone.utc)
    service = StrategyJournal(sf, clock=lambda: later)
    service.maintain(now=later, previous=datetime(2026, 12, 16, 10, 5, tzinfo=timezone.utc))
    day = service.day(owner=OWNER, environment="paper", day=DAY)
    assert "Closed trades 2" in day["review"]["text"]

    prior_day = date(2026, 12, 15)
    prior = service.day(owner=OWNER, environment="paper", day=prior_day)
    assert len(prior["trades"]) == 1
    archived_id = prior["trades"][0]["id"]
    assert service.archive(
        owner=OWNER, environment="paper", trade_id=archived_id, reason="September test run",
    ) == {"trade_id": archived_id, "status": "archived"}
    assert service.day(owner=OWNER, environment="paper", day=prior_day)["trades"] == []


def test_reassignment_keeps_source_and_target_option_ledgers_consistent(disposable_db):
    sf = disposable_db
    for sid in ("B", "C"):
        _seed_strategy(sf, sid)
    gen = seed_generation(sf, published_at="2026-12-16T03:00:00Z")
    plan_b = _option(sf, "B", gen)
    plan_c = _option(sf, "C", gen)
    _option_fill(sf, "C", "c-buy", "BUY", minute=1, price=100)
    _option_fill(sf, "B", "1325330", "SELL", minute=3, price=110, order="261216150351646")
    _exec(sf, """
        UPDATE public.option_run_states
        SET trades = jsonb_set(trades, '{0}', (trades -> 0) || CAST(:extra AS jsonb))
        WHERE strategy_run_id = 'opt-B'
    """, {"extra": json.dumps({"plan_id": str(plan_b), "step_no": 1})})
    _exec(sf, """
        INSERT INTO public.order_request_steps
            (submission_id, plan_id, step_no, step_ref, strategy_id, account_id,
             execution_environment, state, broker_order_ids)
        VALUES ('sub-B', :plan, 1, 'step-1', 'B', 'kite:A', 'live', 'filled',
                CAST('["261216150351646"]' AS jsonb))
    """, {"plan": plan_b})
    for plan, side, order_id in ((plan_b, "SELL", "261216150351646"), (plan_c, "BUY", "c-buy")):
        _exec(sf, """
            INSERT INTO public.strategy_plan_execution_events
                (plan_id, step_no, event, filled_quantity, actor_id, detail)
            VALUES (:plan, 1, 'submitted', NULL, 'test', CAST(:detail AS jsonb))
        """, {"plan": plan, "detail": json.dumps({"side": side})})
        _exec(sf, """
            INSERT INTO public.strategy_plan_execution_events
                (plan_id, step_no, event, broker_order_id, filled_quantity, actor_id, detail)
            VALUES (:plan, 1, 'filled', :order_id, 65, 'test', CAST(:detail AS jsonb))
        """, {"plan": plan, "order_id": order_id, "detail": json.dumps({"tradingsymbol": SYMBOL})})

    def consistent(run_id, plan_id):
        with sf() as db:
            run = db.execute(
                text("SELECT * FROM public.option_run_states WHERE strategy_run_id = :run"), {"run": run_id}
            ).mappings().one()
            return option_run_ledger_consistent(run, [plan_id], session=db)

    assert consistent("opt-B", plan_b) is True
    assert consistent("opt-C", plan_c) is True
    reassign_live_fill(sf, **{
        "trade_id": "1325330", "order_id": "261216150351646",
        "from_option_run_id": "opt-B", "to_option_run_id": "opt-C", "to_leg_id": "hedge",
        "actor": OWNER, "reason": "Duplicate close consumed C's hedge", "dry_run": False,
    })
    with sf() as db:
        trades_b = db.execute(text(
            "SELECT trades FROM public.option_run_states WHERE strategy_run_id = 'opt-B'"
        )).scalar()
        trades_c = db.execute(text(
            "SELECT trades FROM public.option_run_states WHERE strategy_run_id = 'opt-C'"
        )).scalar()
    assert trades_b == []
    assert [trade["order_id"] for trade in trades_c] == ["c-buy", "261216150351646"]
    assert consistent("opt-B", plan_b) is True
    assert consistent("opt-C", plan_c) is True


def test_open_requires_broker_reconciled_nonzero_position(disposable_db):
    sf = disposable_db
    _seed_strategy(sf, "code", account="kite:paper-a", mode="paper")
    seed_paper_account(sf)
    seed_paper_order(sf, scope="kite:paper-a", order_id="open-buy", run_id="r-code")
    seed_paper_trade(sf, scope="kite:paper-a", order_id="open-buy", trade_id="open-buy", side="buy",
                     qty=2, at="2026-12-16T04:00:00+00:00")
    journal = StrategyJournal(sf, clock=lambda: NOW)

    def trade_view():
        return journal.day(owner=OWNER, environment="paper", day=DAY)["trades"][0]

    trade = trade_view()
    assert trade["status"] == "unreconciled"
    assert trade["reconciliation_reason"] == "missing_position_evidence"

    _exec(sf, """
        INSERT INTO public.paper_positions
            (account_scope, instrument_token, product, net_quantity, average_price, unrealized_pnl, updated_at)
        VALUES ('kite:paper-a', 738561, 'CNC', 0, 0, 0, '2026-12-16T04:30:00Z')
    """)
    trade = trade_view()
    assert trade["status"] == "cancelled"
    assert trade["reconciliation_reason"] == "broker_flat_missing_exit_fill"
    assert trade["closed_at"] == datetime(2026, 12, 16, 4, 30, tzinfo=timezone.utc)

    _exec(sf, """
        UPDATE public.paper_positions
        SET net_quantity = 2, average_price = 100, unrealized_pnl = 20, updated_at = '2026-12-16T04:40:00Z'
        WHERE account_scope = 'kite:paper-a' AND instrument_token = 738561 AND product = 'CNC'
    """)
    trade = trade_view()
    assert trade["status"] == "open"
    assert trade["reconciliation_reason"] == "reconciled_position"
    assert trade["pnl"]["unrealized"] == Decimal("20")

    # An unclosed intraday bucket from an earlier day is cancelled, never open.
    seed_paper_order(sf, scope="kite:paper-a", order_id="mis-buy", product="MIS", run_id="r-code")
    seed_paper_trade(sf, scope="kite:paper-a", order_id="mis-buy", trade_id="mis-buy", side="buy",
                     qty=1, at="2026-12-15T10:00:00+00:00")
    _exec(sf, "UPDATE public.paper_trades SET price = 100 WHERE trade_id = 'mis-buy'")
    with sf() as db:
        trades, _ = load_trades(db, environment="paper", strategy_id="code", cutoff=NOW)
    stale = next(item for item in trades if any(leg["product"] == "MIS" for leg in item["legs"]))
    assert stale["status"] == "cancelled"
    assert stale["reconciliation_reason"] == "stale_intraday"


def test_idea_rollup_preserves_trade_identity_and_pnl(disposable_db):
    from backend.api.services.strategy_ideas import read_ideas
    from backend.strategies.attribution_models import StrategyIdea

    sf = disposable_db
    for sid in ("first-setup", "second-setup"):
        _seed_strategy(sf, sid)
        for side, price, at in (
            ("BUY", 100, "2026-12-16T04:00:00Z"),
            ("SELL", 110, "2026-12-16T04:10:00Z"),
        ):
            name = f"{sid}-{side}"
            seed_intent(sf, run_id=f"r-{sid}", order_id=name)
            seed_fill(sf, order_id=name, trade_id=name, side=side, at=at)
            _exec(sf, "UPDATE public.order_trade_fills SET price = :price WHERE trade_id = :id",
                  {"id": name, "price": price})
    journal = StrategyJournal(sf, clock=lambda: NOW)
    ids = {trade["id"] for trade in journal.day(owner=OWNER, environment="live", day=DAY)["trades"]}
    _exec(sf, "INSERT INTO public.strategy_ideas (id, owner_id, name, kind) VALUES ('si_test', :owner, 'Trend', 'code')",
          {"owner": OWNER})
    _exec(sf, "UPDATE public.strategies SET idea_id = 'si_test' WHERE owner_id = :owner", {"owner": OWNER})

    trades = journal.day(owner=OWNER, environment="live", day=DAY)["trades"]
    assert {trade["id"] for trade in trades} == ids
    assert {(trade["idea_id"], trade["idea_name"], trade["setup_label"]) for trade in trades} == {
        ("si_test", "Trend", "Strategy first-setup"), ("si_test", "Trend", "Strategy second-setup"),
    }
    params = {"owner": OWNER, "environment": "live", "start": DAY, "end": DAY}
    metrics = journal.performance(strategy_id="si_test", **params)["metrics"]
    comparison = journal.performance(group="idea", **params)["rows"]
    assert comparison[0]["key"] == "si_test" and comparison[0]["metrics"] == metrics
    assert metrics["trades"] == 2
    with sf() as db:
        detail = read_ideas(db, OWNER, [db.get(StrategyIdea, "si_test")], detail=True, now=NOW)[0]
    assert detail["performance"] == metrics
    assert detail["idea"]["pnl_total"] == sum(strategy_pnl(sid, "live", session_factory=sf, now=NOW)["total"]
                                                for sid in ("first-setup", "second-setup"))
    assert len(detail["compare"]) == 2
    assert all(len(row["equity_curve"]["per_trade"]) == 1 for row in detail["compare"])

    _seed_strategy(sf, "sim", account="kite:paper-a", mode="paper")
    seed_paper_account(sf)
    seed_paper_order(sf, run_id="r-sim")
    seed_paper_trade(sf, qty=2, at="2026-12-16T04:01:00Z")
    _exec(sf, "UPDATE public.strategies SET idea_id = 'si_test' WHERE id = 'sim'")
    _exec(sf, """
        INSERT INTO public.paper_positions
            (account_scope, instrument_token, product, net_quantity, average_price, unrealized_pnl, updated_at)
        VALUES ('kite:paper-a', 738561, 'CNC', 2, 100, -42, :at)
    """, {"at": NOW})
    with sf() as db:
        ideas = [db.get(StrategyIdea, "si_test")]
        listing = read_ideas(db, OWNER, ideas, now=NOW)[0]
        mixed = read_ideas(db, OWNER, ideas, detail=True, now=NOW)[0]
    assert listing == mixed["idea"]
    assert listing["sole_setup_id"] is None
    assert listing["pnl_today"] is listing["pnl_total"] is listing["win_rate"] is None
    assert mixed["performance"] is None
    real, practice = listing["books"]
    assert real == detail["idea"]["books"][0]
    assert real["sole_setup_id"] is None
    assert real["mode"] == "live" and real["pnl_total"] == detail["idea"]["pnl_total"]
    assert {key: value for key, value in practice.items() if key != "authorization_mode"} == {
        "mode": "paper", "state": "open", "setup_count": 1, "open_run_count": 1,
        "sole_setup_id": "sim",
        "approvals_waiting": 0, "needs_attention": 0,
        "pnl_today": -42, "pnl_total": -42, "pnl_at_start": 0, "as_of": NOW,
    }
    setup = next(row for row in mixed["setups"] if row["mode"] == "paper")
    assert setup["pnl_today"] == setup["pnl_total"] == -42


def test_strategy_idea_routes_merge_and_archive_with_owner_scope(disposable_db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.api.routers import strategy_ideas
    from backend.api.routers.strategies import _strategies_db, require_strategy_owner

    sf = disposable_db
    app = FastAPI()
    app.include_router(strategy_ideas.router, prefix="/api")
    app.dependency_overrides[_strategies_db] = lambda: sf
    app.dependency_overrides[require_strategy_owner] = lambda: OWNER
    client = TestClient(app)
    path = "/api/strategy-ideas"

    def create(name):
        response = client.post(path, json={"name": name, "kind": "code"})
        assert response.status_code == 201, response.text
        return response.json()["id"]

    one, two = create("One"), create("Two")
    assert client.post(path, json={"name": "One", "kind": "code"}).status_code == 409
    seed_strategy(sf, sid="identity", account="kite:A")
    _exec(sf, "UPDATE public.strategies SET idea_id = :idea WHERE id = 'identity'", {"idea": two})
    by_id = {row["id"]: row for row in client.get(path).json()["items"]}
    assert by_id[one]["sole_setup_id"] is None
    assert by_id[two]["sole_setup_id"] == "identity"
    merged = client.post(f"{path}/{one}/merge", json={"source_idea_id": two})
    assert merged.status_code == 200 and merged.json()["setup_count"] == 1
    assert client.get(f"{path}/{two}").json()["idea"]["status"] == "archived"
    assert client.get(f"{path}/{one}").json()["setups"][0]["id"] == "identity"
    assert client.patch(f"{path}/{one}", json={"name": "Renamed", "status": "archived"}).json()["name"] == "Renamed"
    assert client.get(path).json()["items"] == []
    assert len(client.get(f"{path}?status=archived").json()["items"]) == 2

    app.dependency_overrides[require_strategy_owner] = lambda: "app:other"
    assert client.get(f"{path}/{one}").status_code == 404
    assert client.patch(f"{path}/{one}", json={"name": "Forbidden"}).status_code == 404


def test_backfill_preview_and_apply_preserve_setups_and_bindings(disposable_db):
    from backend.cli.backfill_strategy_ideas import backfill_strategy_ideas

    sf = disposable_db
    _seed_strategy(sf, "existing")
    with sf() as db, db.begin():
        before = backfill_strategy_ideas(db)
        assert len(before) == 1 and before[0]["setup_ids"] == ["existing"]
        assert db.scalar(text("SELECT count(*) FROM public.strategy_ideas")) == 0
        assert backfill_strategy_ideas(db, apply=True) == before
    with sf() as db, db.begin():
        assert backfill_strategy_ideas(db, apply=True) == []
        assert db.execute(text("SELECT id, name, idea_id FROM public.strategies")).one() == (
            "existing", "Strategy existing", before[0]["id"],
        )
        assert db.scalar(text("SELECT strategy_id FROM public.strategy_run_bindings")) == "existing"


def test_strategy_idea_builder_matches_configuration_across_trade_contracts(disposable_db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.api.routers import strategy_ideas
    from backend.api.routers.strategies import _strategies_db, require_strategy_owner
    from backend.strategies.repository import SqlAlchemyStrategyRepository

    sf = disposable_db
    repo = SqlAlchemyStrategyRepository(sf)
    setup = repo.create_strategy(
        owner_id=OWNER, name="Original label", description=None, execution_mode="paper", job_kind="finite",
        account_scope="kite:paper", max_duration_s=900, progress_deadline_s=300, stale_exit_policy="none",
    )
    version = repo.create_version(
        strategy_id=setup.id, source="# [options-ready-made]\ndef live_refusal(params): pass",
        source_sha256="builder", parameters_schema={"type": "object", "additionalProperties": True},
        capabilities_snapshot={}, created_by=OWNER,
    )
    params = {
        "structure": "bull_call_spread", "underlying": "NIFTY", "lots": 1, "expiry": "2026-12-22",
        "legs": [{"option_type": "CE", "side": "BUY", "strike": 25000, "expiry": "2026-12-22"}],
        "exits": {"time_exit": "15:10"}, "tag": "plan",
    }
    repo.save_schedule(
        strategy_id=setup.id, version_id=version.id, owner_id=OWNER, job_kind="finite", execution_mode="paper",
        at_time="10:00", params=params,
    )
    _exec(sf, """
        INSERT INTO public.strategy_ideas (id, owner_id, name, kind, structure)
        VALUES ('si_builder', :owner, 'Spread', 'options', 'bull_call_spread')
    """, {"owner": OWNER})
    _exec(sf, "UPDATE public.strategies SET idea_id = 'si_builder' WHERE id = :id", {"id": setup.id})

    app = FastAPI()
    app.include_router(strategy_ideas.router, prefix="/api")
    app.dependency_overrides[_strategies_db] = lambda: sf
    app.dependency_overrides[require_strategy_owner] = lambda: OWNER
    monkeypatch.setattr(strategy_ideas, "authorize_account_scope", lambda scope: scope)
    client = TestClient(app)
    path = "/api/strategy-ideas/si_builder/setup-match"
    params["expiry"] = "2026-12-29"
    params["legs"][0].update(strike=25100, expiry=params["expiry"])
    params["tag"] = "intuition"
    payload = {
        "execution_mode": "paper", "account_scope": "kite:paper",
        "entry": {"kind": "one_off"}, "params": params,
    }
    match = client.post(path, json=payload)
    assert match.status_code == 200, match.text
    assert match.json()["setup"] == {"id": setup.id, "label": setup.name}
    params["exits"]["time_exit"] = "14:30"
    response = client.post(path, json=payload)
    assert response.status_code == 200
    assert response.json() == {"setup": None, "suggested_label": "NIFTY · time exit 14:30"}


def _builder_launch_client(sf, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.api.routers import strategy_ideas
    from backend.api.routers.strategies import _strategies_db, require_strategy_owner
    from backend.options.api import market_router

    async def preview(request, params):
        return {"risk_policy": {
            "allowed_structure_families": ["vertical_spread"], "expiry_policy": ["exit_before_cutoff"],
            "naked_permitted": False,
        }}

    monkeypatch.setattr(market_router, "ready_made_preview", preview)
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:paper,kite:A")
    app = FastAPI()
    app.include_router(strategy_ideas.router, prefix="/api")
    app.dependency_overrides[_strategies_db] = lambda: sf
    app.dependency_overrides[require_strategy_owner] = lambda: OWNER
    return TestClient(app)


def _builder_payload(**overrides):
    return {
        "new_idea_name": "Directional Spread", "idempotency_key": "launch-first", "allocation_inr": 15000,
        "execution_mode": "paper", "account_scope": "kite:paper", "entry": {"kind": "one_off"},
        "params": {
            "structure": "bull_call_spread", "underlying": "NIFTY", "expiry": "2026-12-29",
            "lots": 1, "exits": {"time_exit": "15:10"}, "tag": "plan",
        }, **overrides,
    }


def test_builder_launch_reuses_flat_setup_and_never_creates_a_schedule(disposable_db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    sf = disposable_db
    client = _builder_launch_client(sf, monkeypatch)
    path = "/api/strategy-ideas/launch"
    payload = _builder_payload()
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(path, json=payload), range(2)))
    assert [response.status_code for response in responses] == [201, 201], [response.text for response in responses]
    first, replay = sorted((response.json() for response in responses), key=lambda row: row["idempotent"])
    assert replay == {**first, "idempotent": True}
    assert first["setup_label"] == "NIFTY · time exit 15:10"
    assert first["next_run_at"] is None
    assert _scalar(sf, "SELECT count(*) FROM public.hosted_strategy_schedules") == 0
    assert client.post(path, json={**payload, "allocation_inr": 16000}).status_code == 409

    reuse = {
        **payload, "idempotency_key": "launch-second", "idea_id": first["idea_id"], "setup_id": first["setup_id"],
        "params": {**payload["params"], "expiry": "2027-01-05", "tag": "intuition"},
    }
    reuse.pop("new_idea_name")
    assert client.post(path, json=reuse).status_code == 409
    _exec(sf, "UPDATE public.strategy_jobs SET status = 'stopped' WHERE id = :job", {"job": first["job_id"]})
    changed = {**reuse, "params": {**reuse["params"], "exits": {"time_exit": "14:30"}}}
    assert client.post(path, json=changed).status_code == 409
    second = client.post(path, json=reuse)
    assert second.status_code == 201, second.text
    assert second.json()["setup_id"] == first["setup_id"]
    assert second.json()["job_id"] != first["job_id"]
    assert _scalar(sf, "SELECT count(*) FROM public.hosted_strategies") == 1
    assert _scalar(sf, "SELECT count(*) FROM public.hosted_strategy_versions") == 1
    assert _scalar(sf, "SELECT count(*) FROM public.hosted_strategy_schedules") == 0
    assert _scalar(sf, "SELECT count(*) FROM public.strategy_jobs WHERE params_snapshot ->> 'builder_entry_style' = 'one_off'") == 2


def test_time_builder_launch_pins_daily_schedule_and_live_approval(disposable_db, monkeypatch):
    from backend.api.services import strategy_idea_launch

    sf = disposable_db
    client = _builder_launch_client(sf, monkeypatch)
    monkeypatch.setenv("HOSTED_LIVE_ENABLED", "true")
    monkeypatch.setattr(strategy_idea_launch, "next_run_at", lambda schedule, now: NOW)
    payload = _builder_payload(execution_mode="live", account_scope="kite:A", entry={"kind": "time", "at": "10:00"})
    response = client.post("/api/strategy-ideas/launch", json=payload)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["job_id"] is None and result["next_run_at"] == NOW.isoformat()
    assert _scalar(sf, "SELECT count(*) FROM public.strategy_jobs") == 0
    assert _scalar(sf, "SELECT count(*) FROM public.hosted_execution_grants") == 0
    assert _scalar(sf, "SELECT authorization_mode FROM public.hosted_strategies") == "approval_based"
    assert _scalar(sf, "SELECT schedule_kind FROM public.hosted_strategy_schedules") == "daily"
    assert _scalar(sf, "SELECT at_time FROM public.hosted_strategy_schedules") == "10:00"
    match_payload = {key: payload[key] for key in ("execution_mode", "account_scope", "entry", "params")}
    matched = client.post(f"/api/strategy-ideas/{result['idea_id']}/setup-match", json=match_payload)
    assert matched.json()["setup"]["id"] == result["setup_id"]


def test_builder_reuse_disables_legacy_management_schedule_and_fences_stale_occurrence(disposable_db, monkeypatch):
    from backend.strategies.repository import SqlAlchemyStrategyRepository, StrategyScheduleChanged

    sf = disposable_db
    repo = SqlAlchemyStrategyRepository(sf)
    client = _builder_launch_client(sf, monkeypatch)
    payload = _builder_payload()
    setup = repo.create_strategy(
        owner_id=OWNER, name="Original setup", description=None, execution_mode="paper", job_kind="finite",
        account_scope="kite:paper", max_duration_s=900, progress_deadline_s=300, stale_exit_policy="none",
    )
    old = repo.create_version(
        strategy_id=setup.id, source="# [options-ready-made]\ndef live_refusal(params): pass",
        source_sha256="f5dbb5b711e506b027d63a295fbd4e50147fe9520321f297ee8d59cb81716275",
        parameters_schema={}, capabilities_snapshot={}, created_by=OWNER,
    )
    params = {
        **payload["params"], "legs": [
            {"option_type": "CE", "strike": 25900, "side": "BUY", "expiry": "2026-12-29"},
            {"option_type": "CE", "strike": 26000, "side": "SELL", "expiry": "2026-12-29"},
        ],
    }
    schedule = repo.save_schedule(
        strategy_id=setup.id, version_id=old.id, owner_id=OWNER, job_kind="finite", execution_mode="paper",
        at_time="10:00", params=params,
    )
    _exec(sf, """
        INSERT INTO public.strategy_ideas (id, owner_id, name, kind, structure)
        VALUES ('si_legacy', :owner, 'Legacy Spread', 'options', 'bull_call_spread')
    """, {"owner": OWNER})
    _exec(sf, "UPDATE public.strategies SET idea_id = 'si_legacy' WHERE id = :id", {"id": setup.id})
    payload.update(idea_id="si_legacy", setup_id=setup.id, params=params)
    payload.pop("new_idea_name")
    response = client.post("/api/strategy-ideas/launch", json=payload)
    assert response.status_code == 201, response.text
    job_id = response.json()["job_id"]
    assert response.json()["setup_id"] == setup.id
    assert _scalar(sf, "SELECT id FROM public.hosted_strategy_schedules") == schedule.id
    assert _scalar(sf, "SELECT enabled FROM public.hosted_strategy_schedules") is False
    assert _scalar(sf, "SELECT count(*) FROM public.hosted_strategy_versions") == 2
    _exec(sf, "UPDATE public.strategy_jobs SET status = 'stopped' WHERE id = :id", {"id": job_id})
    with pytest.raises(StrategyScheduleChanged):
        repo.create_job(
            strategy_id=setup.id, version_id=old.id, owner_id=OWNER, job_kind="finite", execution_mode="paper",
            params=params, occurrence_key="stale-occurrence",
            identity={"source": "schedule_occurrence", "schedule_id": schedule.id},
        )
    match_payload = {key: payload[key] for key in ("execution_mode", "account_scope", "entry", "params")}
    matched = client.post("/api/strategy-ideas/si_legacy/setup-match", json=match_payload)
    assert matched.json()["setup"]["id"] == setup.id

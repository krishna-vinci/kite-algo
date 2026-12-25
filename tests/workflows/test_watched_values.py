"""Alerts on calculated numbers: combined premium, moving strike, positions."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.alerts.explain import explain_evidence
from backend.alerts.predicates import Observation
from backend.api.services.alert_watchables import list_positions, option_chain
from backend.notifications.repository import Base as _notifications  # noqa: F401 - creates its tables
from backend.workflows.compiler import WorkflowValidationError, compile_document
from backend.workflows.expiry import end_finished_alerts
from backend.workflows.parser import WorkflowParseError, parse_workflow_dict
from backend.workflows.repository import (
    AlertSubscription, Base, SignalEvent, SqlAlchemyWorkflowRepository,
)
from backend.workflows.runtime import EmbeddedTickFanout, EmbeddedTickSource, EvaluationWorker
from backend.workflows.service import EvaluationService
from backend.workflows.trading_time import weekend
from backend.workflows.watch import needed_keys, parse_watch, watch_instrument
from backend.workflows.watch_sources import (
    OptionChains, PositionBook, RunSource, formula_for, watched_source,
)

IST = timezone(timedelta(hours=5, minutes=30))
CE, PE = "NFO:NIFTY26DEC24000CE", "NFO:NIFTY26DEC24000PE"
STRADDLE = {"kind": "legs", "label": "NIFTY 24000 straddle",
            "legs": [{"instrument": CE, "weight": 1}, {"instrument": PE, "weight": 1}]}
SHARE = {"kind": "position", "book": "paper", "account": "p", "instrument": "NSE:INFY", "product": "CNC"}
RUN = {"kind": "run", "run_id": "r1"}


def at(hour, minute, second=0, day=24):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=IST).astimezone(timezone.utc)


class Clock:
    now = at(10, 0)

    def __call__(self):
        return self.now


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for statement in (
            "CREATE TABLE instrument_catalog_records (public_key TEXT, underlying TEXT, strike REAL, option_type TEXT, expiry TEXT, lifecycle_status TEXT)",
            "CREATE TABLE paper_positions (account_scope TEXT, exchange TEXT, tradingsymbol TEXT, product TEXT, net_quantity INT, average_price REAL, realized_pnl REAL, instrument_token INT)",
            "CREATE TABLE account_positions (account_id TEXT, exchange TEXT, tradingsymbol TEXT, product TEXT, net_quantity INT, average_price REAL, realized_pnl REAL, instrument_token INT)",
            "CREATE TABLE option_run_states (strategy_run_id TEXT, status TEXT, protection TEXT, metadata TEXT, legs TEXT, updated_at TEXT)",
            "CREATE TABLE algo_worker_runs (account_scope TEXT, status TEXT, runtime_state_json TEXT)",
        ):
            conn.execute(text(statement))
        for day in ("2026-12-24", "2026-12-29"):
            for strike in range(23700, 24350, 50):
                for side in ("CE", "PE"):
                    conn.execute(text("INSERT INTO instrument_catalog_records VALUES (:k,'NIFTY',:s,:t,:e,'active')"),
                                 {"k": f"NFO:N{day[-2:]}{strike}{side}", "s": strike, "t": side, "e": day})
    return sessionmaker(bind=engine, expire_on_commit=False)


def execute(db, statement, **values):
    with db() as session:
        session.execute(text(statement), values)
        session.commit()


def hold(db, quantity, average=1000, realized=0):
    execute(db, "DELETE FROM paper_positions")
    execute(db, "INSERT INTO paper_positions VALUES ('p','NSE','INFY','CNC',:q,:a,:r,408065)",
            q=quantity, a=average, r=realized)


def save_run(db, *, value=-900, threshold=-1500, status="entered", observed=None, rules=None):
    execute(db, "DELETE FROM option_run_states")
    execute(db, "INSERT INTO option_run_states VALUES ('r1',:s,:p,:m,'[]','2026')", s=status, p=json.dumps({
        "underlying": "NIFTY", "structure_id": "iron_condor", "protection_policy": {"rules": rules if rules is not None else [
            {"key": "stop_loss", "label": "Stop loss (₹)", "metric": "strategy_mtm", "operator": "lte", "threshold": threshold},
            {"key": "time_exit", "metric": "nse_minutes", "operator": "gte", "threshold": 910},
        ]}}), m=json.dumps({"execution_environment": "paper", "protection_metrics": {"strategy_mtm": value},
                            "protection_metric_observations": {"strategy_mtm": {
                                "available": True, "observed_at": (observed or at(10, 0)).isoformat()}}}))


class Feed:
    """One watched number fed by raw ticks."""

    tokens = {}

    def __init__(self, db, spec, tokens=None):
        self.clock = Clock()
        self.formula = formula_for(parse_watch(spec), OptionChains(db, self.clock), PositionBook(db))
        self.source = watched_source(EmbeddedTickSource)(object(), self.formula, clock=self.clock)
        self.names = tokens or {}
        self.source._tokens = {token: key for key, token in self.names.items()}

    def tick(self, key, price, close=None, seconds=2):
        """Move the clock, send one tick and return the number it produced."""
        self.clock.now += timedelta(seconds=seconds)
        return self.source._observation_from_payload({
            "instrument_token": self.names[key], "last_price": price,
            "exchange_timestamp": self.clock.now.isoformat(), "received_at": self.clock.now.isoformat(),
            **({"ohlc": {"close": close}} if close else {}),
        })


# -- combined premium ---------------------------------------------------------


def test_combined_premium_needs_every_leg_fresh(db):
    feed = Feed(db, STRADDLE, {CE: 1, PE: 2})
    assert feed.tick(CE, 120, close=100) is None
    both = feed.tick(PE, 80, close=60)
    assert (both.ltp, both.prev_close) == (200, 160)
    # The call goes quiet: its last price is not reused.
    assert feed.tick(PE, 90, seconds=16) is None
    assert feed.tick(CE, 130, seconds=1).ltp == 220


def test_a_spread_subtracts_and_has_no_percentage_of_a_credit(db):
    spread = {"kind": "legs", "legs": [{"instrument": CE, "weight": 1}, {"instrument": PE, "weight": -2}]}
    feed = Feed(db, spread, {CE: 1, PE: 2})
    feed.tick(CE, 120, close=100)
    seen = feed.tick(PE, 80, close=60)
    assert (seen.ltp, seen.prev_close) == (-40, None)


def test_many_ticks_in_a_second_are_one_check(db):
    feed = Feed(db, STRADDLE, {CE: 1, PE: 2})
    feed.tick(CE, 120), feed.tick(PE, 80)
    assert feed.tick(CE, 121, seconds=0.3) is None
    assert feed.tick(CE, 125, seconds=1).ltp == 205


# -- moving strike ------------------------------------------------------------

ATM = {"kind": "atm", "underlying": "NIFTY", "shape": "straddle"}


def atm_feed(db, spec=ATM, day="24"):
    names = {"NSE:NIFTY 50": 1}
    names |= {f"NFO:N{day}{strike}{side}": strike * 10 + (side == "PE")
              for strike in range(23700, 24350, 50) for side in ("CE", "PE")}
    return Feed(db, spec, names)


def test_the_strike_follows_spot_and_starts_a_new_comparison(db):
    feed = atm_feed(db)
    feed.tick("NSE:NIFTY 50", 24010)
    feed.tick("NFO:N2424000CE", 100)
    first = feed.tick("NFO:N2424000PE", 90)
    assert (first.ltp, first.series) == (190, "2026-12-24:24000")
    # Between two strikes it stays where it was.
    feed.tick("NFO:N2424050CE", 70), feed.tick("NFO:N2424050PE", 110)
    assert feed.tick("NSE:NIFTY 50", 24028).series == "2026-12-24:24000"
    moved = feed.tick("NSE:NIFTY 50", 24040)
    assert (moved.ltp, moved.series) == (180, "2026-12-24:24050")
    assert moved.epoch_id != first.epoch_id


def test_strangle_strikes_and_prices_kept_ready(db):
    feed = atm_feed(db, {**ATM, "shape": "strangle", "width": 2})
    assert feed.formula.wanted() == ["NSE:NIFTY 50"]
    feed.tick("NSE:NIFTY 50", 24010)
    feed.tick("NFO:N2424100CE", 60)
    assert feed.tick("NFO:N2423900PE", 50).ltp == 110
    wanted = feed.formula.wanted()
    assert {"NSE:NIFTY 50", "NFO:N2424100CE", "NFO:N2424250CE", "NFO:N2423750PE"} <= set(wanted)
    assert len(wanted) == 15


def test_nearest_expiry_moves_on_after_the_close(db):
    chains = OptionChains(db, clock := Clock())
    spec = parse_watch(ATM)
    assert chains.chain(spec)[0] == date(2026, 12, 24)
    clock.now = at(15, 31)
    assert chains.chain(spec)[0] == date(2026, 12, 29)


# -- positions ----------------------------------------------------------------


def test_profit_follows_partial_exits_and_added_quantity(db):
    hold(db, 100, 1000)
    feed = Feed(db, {**SHARE, "measure": "pnl"}, {"NSE:INFY": 1})
    feed.formula.HOLD_S = 0
    assert feed.tick("NSE:INFY", 1010).ltp == 1000
    hold(db, 50, 1000, realized=500)
    assert feed.tick("NSE:INFY", 1010).ltp == 1000
    hold(db, 0, 0, realized=1000)
    assert feed.tick("NSE:INFY", 1010) is None


@pytest.mark.parametrize("quantity,measure,price,expected", [
    (10, "stop", 970, 20), (10, "target", 970, -20), (-10, "stop", 930, 20), (-10, "target", 930, -20),
])
def test_distance_to_a_typed_exit(db, quantity, measure, price, expected):
    hold(db, quantity)
    feed = Feed(db, {**SHARE, "measure": measure, "level": 950}, {"NSE:INFY": 1})
    assert feed.tick("NSE:INFY", price).ltp == expected


def test_distance_in_rupees_and_percent(db):
    hold(db, -10)
    for unit, expected in (("points", 20), ("rupees", 200), ("percent", 2.1505)):
        feed = Feed(db, {**SHARE, "measure": "stop", "level": 950, "unit": unit}, {"NSE:INFY": 1})
        assert feed.tick("NSE:INFY", 930).ltp == expected


def test_distance_uses_the_running_strategy_stop(db):
    hold(db, 10)
    feed = Feed(db, {**SHARE, "measure": "stop"}, {"NSE:INFY": 1})
    feed.formula.HOLD_S = 0
    assert feed.tick("NSE:INFY", 990) is None  # no stop anywhere
    protection = {"backend_protection": {"positions": [
        {"instrument_token": 408065, "product": "CNC", "quantity": 10, "entry_price": 1000, "stoploss_pct": 2}]}}
    execute(db, "INSERT INTO algo_worker_runs VALUES ('p','open',:s)", s=json.dumps(protection))
    assert feed.tick("NSE:INFY", 990).ltp == 10
    # The strategy moves its stop: the distance follows.
    protection["backend_protection"]["positions"][0]["stoploss_pct"] = 1.5
    execute(db, "UPDATE algo_worker_runs SET runtime_state_json=:s", s=json.dumps(protection))
    assert feed.tick("NSE:INFY", 990).ltp == 5
    # A run left over from another position size is not this position's stop.
    hold(db, 25)
    assert feed.tick("NSE:INFY", 990) is None


def test_option_strategy_numbers_come_from_its_own_protection(db):
    clock = Clock()
    clock.now = at(10, 0, 5)
    source = lambda **spec: RunSource(parse_watch({**RUN, **spec}), PositionBook(db), clock, "e")  # noqa: E731
    save_run(db)
    assert source(measure="pnl").read().ltp == -900
    stop = source(measure="rule", rule="stop_loss", unit="rupees")
    assert stop.read().ltp == 600
    assert stop.read() is None  # the same measurement is not checked twice
    save_run(db, threshold=-1000, observed=at(10, 0, 5))
    assert stop.read().ltp == 100
    clock.now = at(10, 1)
    assert source(measure="pnl").read() is None  # too old
    save_run(db, status="exited", observed=at(10, 1))
    assert source(measure="pnl").read() is None


# -- in the engine ------------------------------------------------------------


def alert(db, spec, left="ltp", op="crosses_above", value=200, **extra):
    repo = SqlAlchemyWorkflowRepository(db)
    document = {
        "version": 1, "name": "rule", "session": "nse_equity", "watch": spec,
        "stages": [{"id": "s", "type": "signal", "clock": "ltp", "timeframe": "day",
                    "conditions": {"all": [{"left": {"field": left}, "op": op, "right": value}]}}],
        "alerts": [{"id": "a", "source": "s", "trigger": "on_transition", **extra}],
    }
    compiled = compile_document(parse_workflow_dict(document))
    stored = compiled.document.to_document_dict()
    # What is stored reads back as the same alert.
    assert compile_document(parse_workflow_dict(stored)).canonical_hash == compiled.canonical_hash
    workflow, revision = repo.create_workflow("owner", "rule", stored, compiled.canonical_hash)
    service = EvaluationService(repo, db, owner_id="w", closed_on=weekend)
    service.ensure_subscriptions(repo.activate_revision(workflow.id, revision.id))
    with db() as session:
        for row in session.query(AlertSubscription):
            row.created_at = datetime(2026, 12, 20, tzinfo=timezone.utc)
        session.commit()
    return repo, service


def see(repo, service, value, minute, epoch="e", series=None):
    [sub] = repo.list_active_subscriptions()
    moment = at(10, minute)
    return service.handle_observation(sub, Observation(
        ts=moment, epoch_id=epoch, ltp=value, received_at=moment, series=series)).emitted


def reasons(db):
    with db() as session:
        event = session.query(SignalEvent).order_by(SignalEvent.fired_at.desc()).first()
        return explain_evidence(event.evidence)


def test_combined_premium_alert_says_what_it_measured(db):
    repo, service = alert(db, STRADDLE)
    [sub] = repo.list_active_subscriptions()
    assert sub.instrument_key.startswith("COMBO:NIFTY 24000 straddle #")
    assert needed_keys(sub) == [CE, PE]
    assert not see(repo, service, 190, 0)
    assert see(repo, service, 205, 1)
    assert reasons(db)["reasons"] == [
        "Combined premium crossed above 200 points: it was 190 points, then 205 points"]


def test_near_the_stop_in_rupees(db):
    repo, service = alert(db, {**RUN, "measure": "rule", "rule": "stop_loss", "unit": "rupees"},
                          op="crosses_below", value=500)
    assert not see(repo, service, 900, 0)
    assert see(repo, service, 450, 1)
    assert reasons(db)["reasons"] == [
        "Within ₹500 of the stop loss: it was ₹900 away, then ₹450"]


def test_profit_given_back_survives_a_restart(db):
    repo, service = alert(db, {**SHARE, "measure": "pnl"}, left="fall_from_high", value=1000)
    assert not see(repo, service, 500, 0)
    assert not see(repo, service, 3000, 1)
    assert not see(repo, service, 2500, 2, epoch="restarted")
    assert see(repo, service, 1900, 3, epoch="restarted")
    assert reasons(db)["reasons"] == ["P&L fell ₹1,100 from its high of ₹3,000: your limit was ₹1,000"]


def test_a_new_strike_starts_a_new_high_and_never_fires_by_itself(db):
    repo, service = alert(db, ATM, left="fall_from_high_pct", value=10)
    assert not see(repo, service, 200, 0, "a:1", "24000")
    assert not see(repo, service, 150, 1, "a:2", "24050")
    assert not see(repo, service, 140, 2, "a:2", "24050")
    assert see(repo, service, 130, 3, "a:2", "24050")
    assert reasons(db)["reasons"] == [
        "Combined premium fell 13.33% from its high of 150: your limit was 10%"]


@pytest.mark.parametrize("change,where", [
    ({"legs": [{"instrument": CE}]}, "legs"),
    ({"legs": [{"instrument": CE}, {"instrument": CE}]}, "legs"),
    ({"legs": [{"instrument": CE}, {"instrument": "MCX:GOLD"}]}, "instrument"),
    ({"surprise": 1}, "surprise"),
])
def test_a_block_that_makes_no_sense_is_refused(change, where):
    with pytest.raises(WorkflowParseError, match=f"document.watch.{where}"):
        parse_workflow_dict({"version": 1, "name": "x", "watch": {**STRADDLE, **change}, "stages": [], "alerts": []})


def test_rules_a_calculated_number_cannot_answer_are_refused(db):
    for spec, left in ((STRADDLE, "volume"), (ATM, "change_pct"), ({**SHARE, "measure": "pnl"}, "change_pct")):
        with pytest.raises(WorkflowValidationError):
            alert(db, spec, left=left)


# -- ending -------------------------------------------------------------------


def end(db, repo, now, book=None):
    expiries = {CE: date(2026, 12, 29), PE: date(2026, 12, 29)}
    return end_finished_alerts(
        repo, db, lambda _o, names: [], lambda keys: {k: expiries[k] for k in keys if k in expiries},
        now=now, position_open=(book or PositionBook(db)).is_open)


def test_a_combination_ends_with_its_first_contract(db):
    repo, _service = alert(db, STRADDLE)
    assert end(db, repo, at(15, 0, day=29)) == 0
    assert end(db, repo, at(15, 31, day=29)) == 1
    assert reasons(db)["reasons"] == ["The contract expired on 29 Dec 2026, so this alert has ended"]


def test_a_rolling_straddle_does_not_end_with_an_expiry(db):
    repo, _service = alert(db, ATM)
    assert end(db, repo, at(15, 31, day=29)) == 0


def test_an_alert_ends_when_the_position_is_closed(db):
    repo, _service = alert(db, {**SHARE, "measure": "pnl"})
    assert end(db, repo, at(10, 0)) == 0  # not known is not closed
    hold(db, 5)
    assert end(db, repo, at(10, 0)) == 0
    hold(db, 0)
    assert end(db, repo, at(10, 1)) == 1
    assert reasons(db)["reasons"] == ["The position was closed, so this alert has ended"]


# -- the running worker -------------------------------------------------------


def test_worker_streams_every_leg_and_follows_the_strike(db):
    """Real worker, real feed: spot first, then the contracts around it."""
    repo, service = alert(db, ATM, value=190)
    clock = Clock()

    class Bus:
        def __init__(self):
            self.queue = asyncio.Queue()

        def subscribe_ticks(self, **_kwargs):
            bus = self

            class Subscription:
                async def get(self):
                    return await bus.queue.get()

                def close(self):
                    pass
            return Subscription()

        def send(self, token, price):
            clock.now += timedelta(seconds=2)
            self.queue.put_nowait({
                "instrument_token": token, "last_price": price,
                "exchange_timestamp": clock.now.isoformat(), "received_at": clock.now.isoformat()})

    def token(key):
        return 1 if key == "NSE:NIFTY 50" else int(key[7:12]) * 10 + key.endswith("PE")

    async def go():
        bus = Bus()
        fanout = EmbeddedTickFanout(bus)
        source_class, chains = watched_source(EmbeddedTickSource), OptionChains(db, clock)
        worker = EvaluationWorker(
            repo, db, lambda _o, _n: {}, lambda key: None, lambda *_: None, None,
            instrument_resolver=lambda keys: ({key: token(key) for key in keys}, {}),
            watch_source_factory=lambda _key, spec: source_class(
                fanout, formula_for(spec, chains, PositionBook(db)), clock=clock),
        )
        worker.service = service

        async def deliver(*ticks):
            for item in ticks:
                bus.send(*item)
                await worker.poll_once()

        await worker.start()
        await deliver((1, 24010))
        await worker.refresh_subscriptions()
        [sub] = repo.list_active_subscriptions()
        assert "NFO:N2424000CE" in needed_keys(sub) and len(needed_keys(sub)) == 15
        await deliver((240000, 100), (240001, 80), (240000, 115))
        await worker.stop()

    asyncio.run(asyncio.wait_for(go(), 20))
    assert reasons(db) == {
        "reasons": ["Combined premium crossed above 190 points: it was 180 points, then 195 points"],
        "others": [], "basis": "Checked on the live price, at the 24,000 strike"}


# -- what the form offers -----------------------------------------------------


def test_the_form_lists_strategies_positions_and_strikes(db):
    hold(db, 10)
    save_run(db)
    strategy, share = list_positions(db)
    assert strategy["label"] == "NIFTY iron condor"
    assert strategy["rules"] == [
        {"key": "stop_loss", "label": "Stop loss", "unit": "rupees", "level": -1500, "distance": 600}]
    assert (share["label"], share["quantity"], share["stop"]) == ("INFY", 10, None)
    save_run(db, status="exited")
    assert [item["label"] for item in list_positions(db)] == ["INFY"]
    chain = option_chain(db, "nifty", Clock())
    assert chain["spot"] == "NSE:NIFTY 50"
    assert chain["expiries"][0]["strikes"][0] == {
        "strike": 23700, "CE": "NFO:N2423700CE", "PE": "NFO:N2423700PE"}


def test_the_list_shows_the_last_number_and_plain_words(db):
    from types import SimpleNamespace

    from backend.api.routers.alerts_operator import _enrich_workflow
    from backend.workflows.repository import Workflow

    repo, service = alert(db, {**SHARE, "measure": "stop", "level": 950, "unit": "rupees"},
                          op="crosses_below", value=500)
    see(repo, service, 900, 0)
    with db() as session:
        row = _enrich_workflow(session, session.query(Workflow).one(), SimpleNamespace())
    assert row["instrument_summary"] == "INFY"
    assert row["rule_text"] == "Within ₹500 of the stop"
    assert (row["watch"]["value"], row["watch"]["unit"], row["watch"]["value_at"]) == (900, "rupees", at(10, 0).isoformat())


def test_names_keep_different_blocks_apart():
    one = watch_instrument(parse_watch(STRADDLE))
    other = watch_instrument(parse_watch({**STRADDLE, "legs": [{"instrument": CE}, {"instrument": PE, "weight": -1}]}))
    assert one != other and one[1].split(" #")[0] == other[1].split(" #")[0]

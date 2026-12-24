"""Offline portfolio decisions and a paper-session boundary with synthetic data."""
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.strategies.compiler.target_weights import TargetWeightsCompiler
from backend.strategies.financing import weight_target_quantity
from backend.strategies.live_sequence import LaneContext, RULE_STAGED_FUNDING_GATE, build_portfolio_steps
from examples.hosted_platform import nifty500_dual_engine as dual
from kite_algo_worker.client import AlgoWorkerConfig
from kite_algo_worker.reports import validate_report


def signal(pullback=False):
    closes = [110] * 248 + ([163, 160, 157, 155, 150] if pullback else [100] * 5)
    return dual.stock_signal(closes, [1_000_000] * 253)


def test_connors_weak_breadth_is_available_only_above_index_200():
    stocks = {str(n): signal(n < 6) for n in range(20)}
    days = ["2026-10-30", "2026-11-02"]
    index = [100] * 199 + [101]
    choice = dual.select({}, days, index, stocks)
    assert choice["breadth"] == 0.30 and choice["exposure"] == 0
    assert list(choice["entries"]) == list("01234")
    assert not dual.select({}, days, [100] * 200, stocks)["entries"]
    assert dual.stock_signal([110] * 248 + [163, 160, 157, 155, 150], [100] * 253)["score"] is None
    assert dual.stock_signal([110] * 250 + [160, 150, 163], [1_000_000] * 253)["exit"]


def test_two_held_slots_net_overlap_and_release_cash_to_momentum():
    names = [str(n) for n in range(15)]
    prices = dict.fromkeys(names + ["MR"], 100)
    choice = dict(day="2026-12-01", names=names, exposure=0.5, resize=True,
                  entries={"0": None, "MR": None})
    start = dual.allocate({}, choice, prices, 150000)
    assert start["momentum"]["0"] == 50 and start["pullback"]["0"] == 150
    assert dual.combined(start)["0"] == 200
    assert sum(dual.combined(start).values()) == 1050
    prices["0"] = 101
    reduced = dual.allocate(start, dict(choice, day="2026-12-02", resize=False, entries={}), prices, 150000)
    assert dual.combined(reduced)["0"] == 50
    assert reduced["momentum_gross_inr"] == 50
    assert reduced["pullback_gross_inr"] == 150
    full = dual.allocate(start, dict(choice, day="2026-12-02", exposure=1, entries={}), prices, 150000)
    assert not full["pullback"] and "MR" not in dual.combined(full)
    assert sum(n * prices[k] for k, n in dual.combined(full).items()) <= 150000


def test_seventh_completed_session_and_eight_percent_exit_even_if_oversold():
    stocks = {str(n): signal(n == 0) for n in range(20)}
    index = [100] * 199 + [110]
    dates = [f"2026-12-{d:02}" for d in (1, 2, 3, 4, 7, 8, 9, 10)]
    entry = dict(day=dates[0], price=150)
    state = {"entries": {"0": entry}}
    assert dual.select(state, dates[:-1], index, stocks)["entries"] == {"0": entry}
    assert not dual.select(state, dates, index, stocks)["entries"]
    entry["price"] = 165
    assert not dual.select(state, dates[:2], index, stocks)["entries"]


def test_unfilled_or_partial_does_not_become_a_holding():
    ctx = Mock()
    work = dict(option_runs=[], positions=[])
    ctx.ready_book.return_value = work
    saved = dict(before={}, target=dict(momentum={"NSE:A": 3}, tokens={"NSE:A": 11}))
    assert dual.settled(ctx, saved) == {}
    work["positions"] = [dict(identity_kind="canonical", exchange="NSE", tradingsymbol="A",
                              product="CNC", net_quantity=2, instrument_token=11)]
    with pytest.raises(ValueError, match="Reconcile"):
        dual.settled(ctx, saved)
    work["positions"][0]["net_quantity"] = 3
    assert dual.settled(ctx, saved) == saved["target"]
    work["positions"][0]["instrument_token"] = 12
    with pytest.raises(ValueError, match="Reconcile"):
        dual.settled(ctx, saved)
    ctx.ready_book.return_value = None
    with pytest.raises(ValueError, match="pending"):
        dual.settled(ctx, saved)


def test_removed_holding_is_reduced_before_new_entries():
    choice = dict(day="2026-12-17", names=[], exposure=0, resize=True, entries={"NSE:OLD": None})
    old = dual.allocate({}, choice, {"NSE:OLD": 100}, 100000)
    old["tokens"] = {"NSE:OLD": 123}
    result = dual.plan(dict(day="2026-12-18", before=old, prices={"NSE:OLD": 99}, removed="NSE:OLD"))
    assert result["proposal"]["target_kind"] == "single_instrument"
    assert result["proposal"]["payload"]["target_quantity"] == 0
    assert not dual.combined(result["next_state"]["target"])
    # A denied removal keeps the old, still-owned position on the next replay.
    ctx = Mock()
    ctx.ready_book.return_value = dict(option_runs=[], positions=[dict(
        identity_kind="canonical", exchange="NSE", tradingsymbol="OLD",
        product="CNC", net_quantity=200, instrument_token=123)])
    assert dual.settled(ctx, result["next_state"]) == old


def test_rounding_survives_platform_whole_lot_floor():
    weight = dual.weights_for({"NSE:A": 113}, {"NSE:A": 20.02}, 100000)["NSE:A"]
    assert weight_target_quantity(weight=weight, capital=100000, price=20.02, lot=1) == 113


def test_ceiling_follows_momentum_capital_and_reserves_use_monthly_rank():
    prices = {"too_high": 50000, "full_only": 5000.01, "boundary": 5000, "one": 4000,
              **{f"S{i}": 200 for i in range(15)}}
    choice = dict(day="2026-12-01", names=list(prices)[:15], ranking=list(prices), exposure=1,
                  entries={}, resize=True)
    full = dual.allocate({}, choice, prices, 100000)
    assert len(full["momentum"]) == 15 and "too_high" not in full["momentum"]
    assert "full_only" in full["momentum"] and "S12" not in full["momentum"]
    half = dual.allocate(full, dict(choice, exposure=0.5, entries={"S0": None}), prices, 100000)
    m = half["momentum"]
    assert len(m) == 15 and m["boundary"] == m["one"] == 1
    assert "S12" in m and "full_only" not in m
    amounts = [prices[k] * n for k, n in m.items()]
    assert max(amounts) <= 5000 and sum(amounts) <= 50000
    assert half["pullback"]["S0"] == 50
    prices["boundary"] = 5050
    drift = dual.allocate(half, dict(choice, exposure=0.5, resize=False), prices, 100000)
    assert "boundary" not in drift["momentum"] and "S13" in drift["momentum"]


def test_expensive_minimums_cannot_starve_affordable_names_or_inflate_positions():
    prices = {**{str(i): 5000 for i in range(15)}, **{f"S{i}": 100 for i in range(8)}}
    units = dual.momentum_units(list(prices), prices, Decimal("50000"))
    assert len(units) == 15 and "0" in units
    assert sum(prices[k] * n for k, n in units.items()) <= 50000
    assert dual.momentum_units(["S0"], prices, Decimal("1500")) == {"S0": 1}
    assert dual.momentum_units(list(prices), prices, Decimal("999")) == {}


def test_calendar_alignment_ignores_extra_bar_but_never_bridges_a_verified_gap():
    client = Mock()
    client.get_historical_candles.return_value = dict(
        instrument_token=11, last_candle_final=True, candles=[
            dict(ts=f"2026-11-{n:02}T00:00:00+05:30", close=n, volume=10) for n in (6, 8, 9)])
    assert dual.daily_series(client, 11, ["2026-11-06", "2026-11-09"])[0] == [6, 9]
    with pytest.raises(ValueError, match="missing"):
        dual.daily_series(client, 11, ["2026-11-06", "2026-11-07", "2026-11-09"])


def test_stale_or_corrupt_data_cannot_commit_a_trade():
    client = Mock()
    client.get_historical_candles.return_value = dict(
        last_candle_final=True, instrument_token=11,
        candles=[dict(ts="2026-12-17T00:00:00+05:30", close=100)])
    with pytest.raises(ValueError, match="Stale"):
        dual.daily_series(client, 11, ["2026-12-17", "2026-12-18"])
    client.get_index_constituents.return_value = dict(
        source_list="Nifty500", members=[], complete=True, checksum="x", source_as_of="2026-12-17T04:00:00Z")
    with pytest.raises(ValueError, match="incomplete"):
        dual.roster(client, "2026-12-18")
    data = dict(revision_before=12, stamp="2026-12-18T04:01:00Z", sizing_quote_age_s=180,
                decision={"proposal": "ignored"})
    assert dual.decide(dict(revision=12, snapshot=data, state={},
                            decision_time="2026-12-18T04:04:00Z")) == data["decision"]
    result = dual.decide(dict(revision=12, snapshot=data, state={"old": True},
                              decision_time="2026-12-18T04:04:01Z"))
    assert result == {"next_state": {"old": True}, "proposal": None}


def test_sizing_retries_whole_batch_and_never_overrides_stale_feed(monkeypatch):
    monkeypatch.setattr(dual.time, "sleep", lambda _: None)
    now = datetime(2026, 12, 21, 11, tzinfo=dual.IST)
    monkeypatch.setattr(dual, "datetime", Mock(now=lambda _: now, fromisoformat=datetime.fromisoformat))
    ctx = Mock(params={})
    tokens = {"NSE:A": 1}

    def batch(age, stale=False):
        return dict(missing=[], quotes=[dict(
            symbol="NSE:A", exchange="NSE", tradingsymbol="A", instrument_type="EQ",
            instrument_token=1, last_price=101, received_at=now.isoformat(),
            exchange_timestamp=(now - timedelta(seconds=age)).isoformat(), is_stale=stale)])

    ctx.quotes.side_effect = [batch(181), dict(missing=["NSE:A"], quotes=[]), batch(180)]
    assert dual.marks(ctx, tokens)[0] == {"NSE:A": 101}
    assert ctx.quotes.call_count == 3
    ctx.params["sizing_quote_age_s"] = 30
    ctx.quotes.side_effect = [batch(31), batch(1, stale=True), batch(-1)]
    with pytest.raises(ValueError, match="NSE:A"):
        dual.marks(ctx, tokens)
    ctx.params["sizing_quote_age_s"] = 181
    with pytest.raises(ValueError, match="sizing_quote_age_s"):
        dual.marks(ctx, tokens)


def test_frozen_quantities_recheck_budget_and_cap_only_for_buys(monkeypatch):
    ctx = Mock(params={})
    target = dict(tokens={"NSE:A": 1}, momentum={"NSE:A": 5}, pullback={}, exposure=0.5)
    quote = Mock(return_value=({"NSE:A": 101}, None))
    monkeypatch.setattr(dual, "marks", quote)
    dual.check_buys(ctx, {"momentum": {"NSE:A": 6}}, target, 10000)
    quote.assert_not_called()
    with pytest.raises(ValueError, match="momentum cap"):
        dual.check_buys(ctx, {}, target, 10000)
    quote.assert_called_once_with(ctx, target["tokens"], max_age=15)
    with pytest.raises(ValueError, match="exceeds allocation"):
        dual.check_buys(ctx, {}, dict(target, pullback={"NSE:A": 95}), 10000)


def test_paper_session_to_real_compiler_and_repeat_guard(monkeypatch):
    # The SDK owns checkpoint and decision transport. Only its HTTP peer is fake.
    today = date(2026, 12, 21)
    days = [(today - timedelta(days=i)).isoformat() for i in reversed(range(254))]
    members = [dict(instrument_token=i, tradingsymbol=f"S{i}", exchange="NSE") for i in range(1, 501)]
    keys = ["NSE:" + r["tradingsymbol"] for r in members]
    now = datetime.now(dual.IST)
    ctx = Mock(run_id="paper-run", execution_mode="paper")
    ctx.session.date = days[-1]
    ctx.session.market_open.return_value = True
    ctx.params = {"budget_inr": 150000, "universe": "stocks"}
    client = ctx.client
    config = client.config = AlgoWorkerConfig(base_url="http://example.invalid", token="synthetic")
    ctx.ready_book.return_value = {"positions": [], "option_runs": []}
    client.decision_checkpoint.return_value = dict(revision=0, state={})
    client.get_index_constituents.return_value = dict(
        members=members, source_list="Nifty500", complete=True,
        checksum="ok", source_as_of=days[-1] + "T08:40:00+05:30")
    client.get_market_calendar.return_value = dict(
        sessions=[dict(session_date=d, session_type="REGULAR", verified=True) for d in days])
    client.resolve_ticker.return_value = dict(instrument_token=9999)
    bars = [dict(ts=d + "T00:00:00+05:30", close=100 + i, volume=1000000)
            for i, d in enumerate(days[:-1])]

    def history(token, **kwargs):
        assert kwargs["to_date"].startswith(days[-2]) and not kwargs["ingest"]
        return dict(instrument_token=token, last_candle_final=True, candles=bars)

    client.get_historical_candles.side_effect = history
    client.resolve_universe.return_value = dict(kind="index", rejected=[], universe_id="u", revision=2, members=keys)
    client.universe_revisions.return_value = dict(universe_id="u", revisions=[
        dict(revision=2, revision_id="rev2", members=keys)])
    ctx.quotes.side_effect = lambda symbols: dict(missing=[], quotes=[
        dict(symbol=k, exchange="NSE", instrument_token=int(k[5:]), tradingsymbol=k[4:],
             last_price=100, received_at=now.isoformat(), exchange_timestamp=now.isoformat(),
             instrument_type="EQ", is_stale=False) for k in symbols])
    client.begin_decision.side_effect = lambda body, **kw: dict(
        body, status="claimed", evaluation_id="session:s:2026-12-21:0", state={}, revision=0,
        lease_epoch=1, decision_time=now.isoformat())
    def commit(body, **kwargs):
        assert client.config.timeout == 45
        return {"status": "delivered", "evaluation_id": body["evaluation_id"],
                "proposal_result": {"status": "validated"}}

    client.commit_decision.side_effect = commit
    ctx.report_execution.return_value = 0
    ctx.report.side_effect = TimeoutError("Display service unavailable")
    assert dual.main(ctx) == 0
    assert client.config is config
    assert ctx.quotes.call_count == 2
    body = client.commit_decision.call_args.args[0]
    assert [call[0] for call in ctx.mock_calls if call[0] in
            ("request_decision_execution", "report", "report_execution")] == [
                "request_decision_execution", "report", "report_execution"]
    panel = ctx.report.call_args.kwargs
    validate_report(dict(title=ctx.report.call_args.args[0], series={}, **panel))
    assert panel["decision_id"] == body["evaluation_id"]
    assert {r["Stock"]: r["Target"] for r in panel["rows"]} == dual.combined(body["next_state"]["target"])
    assert panel["metrics"]["Est. unused allocation (INR)"] == 0
    assert body["proposal"]["target_kind"] == "target_weights"
    compiler = TargetWeightsCompiler()
    monkeypatch.setattr(compiler, "_load_revision", lambda *_: dict(universe_revision_id="rev2", members=keys))
    pinned = SimpleNamespace(session_factory=None, pin=lambda: "catalog", resolve_symbols=lambda coords: {(ex, sym): dict(
        lifecycle_status="active", instrument_id=sym, exchange=ex, tradingsymbol=sym,
        broker_exchange=ex, broker_symbol=sym, broker_token=int(sym[1:])) for ex, sym in coords})
    frozen = compiler.compile(body["proposal"]["payload"], pinned).resolved
    assert len(frozen["legs"]) == 500
    assert sum(leg["target_weight"] > 0 for leg in frozen["legs"]) == 15
    assert sum(leg["target_weight"] for leg in frozen["legs"]) == pytest.approx(1)
    # Feed the compiled target to the step builder only. A previous pullback
    # holds 150 of one selected name and 40 of an exiting name.
    old = {"S1": 150, "S500": 40}

    def size(leg):
        n = old.get(leg["tradingsymbol"], 0)
        qty = weight_target_quantity(weight=leg["target_weight"], capital=150000,
                                     price=leg["reference_price"], lot=1)
        return dict(current=n, quantity=abs(qty - n), delta=qty - n, increases_exposure=qty > n,
                    side="BUY" if qty > n else "SELL")

    steps = build_portfolio_steps(LaneContext(
        plan={"plan_id": "synthetic", "resolved_plan": frozen}, binding={}, authority={},
        execution_id="test", size_leg=size, staged_financing=True))
    assert {s.tradingsymbol: s.quantity for s in steps[:2]} == {"S1": 50, "S500": 40}
    assert all(s.side == "SELL" for s in steps[:2])
    assert len(steps[2:]) == 14
    assert all(s.release_rule == RULE_STAGED_FUNDING_GATE and
               s.depends_on == (steps[0].step_no, steps[1].step_no) for s in steps[2:])
    client.decision_checkpoint.return_value = dict(revision=1, state=body["next_state"])
    assert dual.main(ctx) == 0
    client.commit_decision.assert_called_once()
    ctx.request_decision_execution.assert_called_once()


def test_report_handles_breadth_boundary_replacement_and_no_report_sdk():
    day = "2026-12-01"
    stocks = {f"NSE:S{n}": dict(signal(), momentum=20-n, trend=n < 8) for n in range(20)}
    choice = dual.select({}, [day], [100]*199 + [101], stocks)
    assert choice["breadth"] == .40 and choice["exposure"] == 1
    names = choice["ranking"]
    prices = dict.fromkeys(names, 100)
    prices[names[0]] = 10001
    data = dict(day=day, stamp=day + "T09:45:00+05:30", selection=choice,
                prices=prices, budget=100000, tokens=dict(zip(names, range(20))), revision="r", before={})
    output = dual.plan(data)
    target = output["next_state"]["target"]
    ctx = Mock()
    decision = dict(evaluation_id="e")
    dual.report_target(ctx, decision, data, {}, target)
    rows = {r["Stock"]: r for r in ctx.report.call_args.kwargs["rows"]}
    assert rows[names[0]]["Skip reason"] == "Above 10% cap"
    assert rows[names[15]]["Change"] == target["momentum"][names[15]] > 0
    dual.report_target(SimpleNamespace(), decision, data, {}, target)
    assert output == dual.plan(data)
    dual.report_target(ctx, decision, data, {}, target, "Held after a late quote", held=True)
    assert "rows" not in ctx.report.call_args.kwargs
    stocks[names[0]]["trend"] = False
    assert dual.select({}, [day], [100]*199 + [101], stocks)["exposure"] == 0


def test_appreciation_above_budget_holds_shares_until_monthly_review():
    names = [f"NSE:S{i}" for i in range(15)]
    prices = dict.fromkeys(names, 100)
    pick = dict(day="2026-12-01", names=names, exposure=1, resize=True, entries={})
    start = dual.allocate({}, pick, prices, 150000)
    prices[names[0]] = 110
    hold = dual.plan(dict(before=start, selection=dict(pick, day="2026-12-02", resize=False),
                          prices=prices, tokens=dict(zip(names, range(1, 16))),
                          budget=150000, day="2026-12-02"))
    assert hold["proposal"] is None
    assert hold["next_state"]["target"]["momentum_gross_inr"] == 1000
    reviewed = dual.allocate(start, dict(pick, day="2027-01-01"), prices, 150000)
    assert reviewed["momentum"][names[0]] < start["momentum"][names[0]]


def test_retained_pullbacks_drift_without_spending_gains_on_new_entries():
    prices = dict.fromkeys("ABCDE", 100)
    pick = dict(day="2026-12-01", names=[], exposure=0, resize=True, entries=dict.fromkeys("ABCD"))
    start = dual.allocate({}, pick, prices, 100000)
    prices["A"] = 190
    tomorrow = dict(pick, day="2026-12-02", resize=False, entries={"E": None, **start["entries"]})
    target = dual.allocate(start, tomorrow, prices, 100000)
    assert target["pullback"] == {**start["pullback"], "E": 20}
    prices["A"] = 220
    assert dual.allocate(start, tomorrow, prices, 100000)["pullback"] == start["pullback"]

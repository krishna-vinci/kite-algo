"""Authoring helper and paper templates with fake reads. No network or execution."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kite_algo_worker import authoring
from kite_algo_worker.cadence import _readonly
from kite_algo_worker.hosted import load_strategy_main
from kite_algo_worker.templates import etf, portfolio, spread


def inputs(closes, holdings=None, cash=100000, params=None, **extra):
    data = dict(closes=closes, holdings=holdings or {}, cash=cash, params=params or {}, **extra)
    return _readonly({"snapshot": {"input": data}})


def test_etf_enters_holds_exits_and_builds_the_same_target():
    symbol, = etf.SYMBOLS
    up, down = [100] * 49 + [110], [100] * 49 + [90]
    assert etf.targets(inputs({symbol: up})) == {symbol: 863}
    assert etf.targets(inputs({symbol: up}, {symbol: 5})) is None
    assert etf.targets(inputs({symbol: down}, {symbol: 5})) == {symbol: 0}
    assert etf.targets(inputs({symbol: up[1:]})) is None
    assert etf.decide(inputs({symbol: up}))["proposal"] is None
    proposal = etf.decide(inputs({symbol: up}, instruments={symbol: 9}))["proposal"]
    assert proposal["target_kind"] == "single_instrument"
    assert proposal["payload"]["target_quantity"] == 863
    assert proposal["payload"]["reference_price"] == 110


def test_portfolio_weights_floor_to_targets_and_unchanged_names_hold():
    closes = {s: [100] * 63 + [101 + i * 3.3] for i, s in enumerate(portfolio.SYMBOLS)}
    params = {"budget_inr": 100000}
    data = inputs(closes, params=params, universe_revision_id="rev")
    wanted = portfolio.targets(data)
    assert {s for s, n in wanted.items() if n} == set(portfolio.SYMBOLS[-2:])
    payload = portfolio.decide(data)["proposal"]["payload"]
    for symbol, weight in payload["target_weights"].items():
        assert int(weight * 100000 / payload["reference_prices"][symbol]) == wanted[symbol]
    assert portfolio.targets(inputs(closes, wanted, params=params)) is None
    falling = {s: [100] * 63 + [90] for s in portfolio.SYMBOLS}
    assert set(portfolio.targets(inputs(falling, wanted)).values()) == {0}


def test_read_closes_uses_confirmed_bar_shared_calendar_and_names_gaps():
    now = datetime(2026, 12, 17, 4, 32, tzinfo=timezone.utc)  # 10:02 IST
    last = datetime(2026, 12, 17, 4, 25, tzinfo=timezone.utc)

    def candles(symbol, **_):
        rows = [dict(ts=last.isoformat(), close=12, is_complete=True),
                dict(ts=(last + timedelta(minutes=5)).isoformat(), close=99, is_complete=False)]
        return dict(symbol=symbol, interval="5minute", candles=rows if symbol == "NSE:A" else [])

    def calendar(first, end, **source):
        assert first == end == date(2026, 12, 17).isoformat()
        return dict(source, sessions=[dict(session_date=first, verified=True, session_type="REGULAR",
                                           opens_at="09:15", closes_at="15:30")])

    client = SimpleNamespace(
        get_candles=candles, get_market_calendar=Mock(side_effect=calendar),
        get_historical_candles=Mock(return_value=dict(
            symbol="NSE:B", interval="5minute", timeframe="5minute", source="historical_db", candles=[])),
    )
    result = authoring.read_closes(SimpleNamespace(client=client), ["NSE:A", "NSE:B"],
                                   count=1, interval="5minute", now=now)
    assert result["closes"] == {"NSE:A": [12.0]}
    assert result["missing"] == {"NSE:B": "missing_history"}
    assert result["as_of"] == last.isoformat()
    assert result["requests"] == 4
    client.get_market_calendar.assert_called_once()


@pytest.mark.parametrize("module", [etf, portfolio, spread])
def test_templates_load_and_refuse_live(module):
    main = load_strategy_main(module.__file__)
    with pytest.raises(ValueError, match="paper"):
        main(SimpleNamespace(execution_mode="live"))


def test_params_are_checked():
    assert authoring.check_params({"budget_inr": 1}, etf.DEFAULTS)["window"] == 50
    for bad in ({}, {"budget_inr": 1, "window": 1.5}, {"budget_inr": 1, "allocation": 2}):
        with pytest.raises(ValueError):
            authoring.check_params(bad, etf.DEFAULTS)


@pytest.mark.parametrize(("status", "proposal_status", "code", "requests"), [
    ("delivered", "validated", 0, 1), ("delivered", "refused", 1, 0), ("noop", None, 0, 0),
])
def test_run_paper_requests_only_a_validated_plan(status, proposal_status, code, requests):
    decision = {"status": status, "proposal_result": {"status": proposal_status}}
    ctx = SimpleNamespace(
        execution_mode="paper", session=object(), report=Mock(return_value=False),
        cadence=lambda _: SimpleNamespace(run_clock=lambda *a, **k: iter([decision])),
        request_decision_execution=Mock(return_value={"request_id": "r"}), report_execution=Mock(return_value=0),
    )
    assert authoring.run_paper(ctx, None, decide=None, targets=None, read=None) == code
    assert ctx.request_decision_execution.call_count == requests


@pytest.mark.parametrize("broken", [False, True])
def test_report_cannot_interrupt_delivery_or_resend(broken):
    symbol, = etf.SYMBOLS
    data = dict(closes={symbol: [100] * 49 + [110]}, params={}, holdings={symbol: 0},
                cash=100000, as_of="2026-12-21", bar_age_seconds=500, requests=2)
    def clock(callback, data_reader):
        data_reader(None)
        yield {"status": "delivered", "proposal_result": {"status": "validated"}}

    ctx = SimpleNamespace(execution_mode="paper", session=object(), cadence=lambda _: SimpleNamespace(run_clock=clock),
                          request_decision_execution=Mock(return_value={"request_id": "r"}),
                          report=Mock(side_effect=ValueError() if broken else None),
                          report_execution=Mock(return_value=0))
    assert authoring.run_paper(ctx, None, decide=etf.decide, targets=etf.targets, read=lambda: data) == 0
    assert ctx.report.call_args.kwargs["rows"][0]["Target"] == 863
    ctx.request_decision_execution.assert_called_once()
    ctx.report_execution.assert_called_once_with({"request_id": "r"})

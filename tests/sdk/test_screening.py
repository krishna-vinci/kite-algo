from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kite_algo_worker.screening import read_scan
from sdk.python.examples.ranked_scan import breakouts, liquid_options, main, sector_ranking


NOW = datetime(2026, 12, 17, 4, tzinfo=timezone.utc)
CLOSE = "2026-12-15T10:00:00+00:00"


@pytest.fixture
def ctx():
    # Dec 16 is a fixture holiday, Dec 17 is still forming.
    days = [NOW.date() - timedelta(days=i) for i in reversed(range(21))]
    sessions = [SimpleNamespace(session_date=d.isoformat(), verified=True, closes_at="15:30:00",
                session_type="HOLIDAY" if d.day == 16 else "REGULAR") for d in days]
    client = Mock()
    client.get_market_calendar_snapshot.return_value = SimpleNamespace(complete=True, sessions=sessions)
    source = dict(source_run_id="r", source_workflow_id="w", as_of=CLOSE, completed_at=CLOSE,
                  source_run_universe_revision=3, coverage=dict(complete=True, expected=2, qualifying=2),
                  candle_dates=["2026-12-15"], ranked=["A", "B"])
    client.get_universe.return_value = dict(enabled=True, kind="screener", latest_members=["A", "B"],
                                           latest_coverage=dict(rejected=0, source_freshness=source))
    return SimpleNamespace(client=client, execution_mode="paper", params=dict(universe="u"))


def test_same_scan_separate_decisions(ctx):
    scan = read_scan(ctx, "u", now=NOW)
    assert scan.as_of == CLOSE and scan.universe_revision == 3
    assert scan.ranked == ("A", "B")
    assert sector_ranking(scan, {"A": "IT", "B": "Auto"}) == [("IT", 1), ("Auto", 2)]
    quotes = [dict(symbol="A", last_price=11, is_stale=False), dict(symbol="B", last_price=12, is_stale=True)]
    assert breakouts(scan, quotes, {"A": 10, "B": 10}) == ["A"]
    quotes += [dict(symbol=symbol, is_stale=False, depth_available=True, depth={
        "buy": [dict(price=1, quantity=100)], "sell": [dict(price=price, quantity=qty)]})
        for symbol, price, qty in [("ok", 1.5, 100), ("thin", 1.5, 99), ("wide", 2, 100)]]
    assert liquid_options(scan, {"A": ["ok", "thin", "wide"]}, quotes, max_spread=.5, min_units=100) == [
        {"symbol": "ok", "iv_history": None}]
    ctx.client.get_universe.assert_called_once_with("u")
    ctx.client.screener_run.assert_not_called()


def test_verified_empty_scan_requires_explicit_members_and_workflow(ctx):
    saved = ctx.client.get_universe.return_value
    source = saved["latest_coverage"]["source_freshness"]
    source["ranked"] = []
    source["coverage"]["qualifying"] = 0
    saved["latest_members"] = []
    # The calendar route returns verified daily rows without a summary flag.
    ctx.client.get_market_calendar_snapshot.return_value.complete = None
    assert read_scan(ctx, "u", now=NOW).ranked == ()
    saved["latest_members"] = None
    assert read_scan(ctx, "u", now=NOW).ranked is None
    saved["latest_members"] = []
    del source["source_workflow_id"]
    assert read_scan(ctx, "u", now=NOW).ranked is None


def test_partial_scan_never_implies_removal(ctx):
    ctx.client.get_universe.return_value["latest_coverage"]["rejected"] = 1
    scan = read_scan(ctx, "u", now=NOW)
    assert scan.ranked is None and scan.reasons["coverage"] == "incomplete"
    source = Mock()
    assert scan.notify(source, Mock(), {}) == {"status": "unavailable"}
    source.screener.assert_not_called()
    main(ctx)


def test_late_candles_and_membership_changes(ctx):
    source = ctx.client.get_universe.return_value["latest_coverage"]["source_freshness"]
    source["candle_dates"] = ["2026-12-14", "2026-12-15"]
    assert read_scan(ctx, "u", now=NOW).reasons == {"session": "late_or_forming_candle"}
    source["candle_dates"] = ["2026-12-15"]
    ctx.client.get_universe.return_value["latest_members"] = ["A", "C"]
    assert read_scan(ctx, "u", now=NOW).ranked is None

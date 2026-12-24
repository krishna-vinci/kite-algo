from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.assistant import attention
from backend.platform import owner_views

NOW = datetime(2026, 1, 6, 6, tzinfo=timezone.utc)


def position(ident, name=None, **extra):
    row = dict(
        strategy_id=ident,
        name=name or f"Setup {ident}",
        symbol="INFY",
        product="NRML",
        updated_at=NOW - timedelta(hours=1),
    )
    row.update(extra)
    return SimpleNamespace(**row)


def cache(**extra):
    value = dict(
        as_of=(NOW - timedelta(minutes=5)).isoformat(),
        stale=False,
        holdings=[
            dict(exchange="NSE", symbol="INFY", quantity=3),
            dict(exchange="BSE", symbol="INFY", quantity=1),
            dict(exchange="NSE", symbol="TCS", quantity=2),
        ],
    )
    value.update(extra)
    return value


@pytest.fixture
def sources(monkeypatch):
    state = SimpleNamespace(cached=cache(), positions=[], calls=[])

    def positions(factory, owner, account, now, symbol=None):
        state.calls.append((owner, account, symbol))
        return state.positions

    monkeypatch.setattr(attention.specialists, "_account", lambda *a: "kite:AB1234")
    monkeypatch.setattr(attention.specialists, "_positions", positions)
    monkeypatch.setattr(
        owner_views.portfolio_cache, "peek_holdings", lambda account: state.cached
    )
    return state


def refs(found):
    return [link["ref"] for link in found]


def test_one_article_links_each_affected_strategy_and_holding_once(sources):
    sources.positions = [
        position("a"),
        position("a"),  # A second leg of the same setup.
        position("b"),
        position("c/?x", "Line\nbreak"),
        position("d"),
        position("e", symbol="TCS"),
        position("f", symbol=None),
        position(".."),
    ]
    found = attention.links(None, "app:me", "INFY", NOW)
    assert refs(found) == [
        "holding:INFY",
        "strategy:a",
        "strategy:b",
        "strategy:c/?x",
        "strategy:d",
    ]
    assert found[0] == dict(
        ref="holding:INFY", label="INFY holding", href="/portfolio"
    )
    assert found[3] == dict(
        ref="strategy:c/?x", label="Line break", href="/strategies/c%2F%3Fx"
    )
    assert sources.calls == [("app:me", "kite:AB1234", "INFY")]


@pytest.mark.parametrize(
    "cached",
    [
        None,
        cache(stale=True),
        cache(as_of=(NOW - timedelta(days=2)).isoformat()),
        cache(as_of=(NOW + timedelta(minutes=1)).isoformat()),
        cache(as_of="not a time"),
        cache(holdings=[dict(exchange="NSE", symbol="INFY", quantity=0)]),
    ],
)
def test_unconfirmed_holdings_do_not_hide_setups(sources, cached):
    sources.cached = cached
    sources.positions = [position("a")]
    assert refs(attention.links(None, "app:me", "INFY", NOW)) == ["strategy:a"]


def test_earlier_day_intraday_positions_are_ignored(sources):
    old = NOW - timedelta(days=1)
    sources.cached = None
    sources.positions = [
        position("old-mis", product="MIS", updated_at=old),
        position("today-mis", product="MIS"),
        position("carried", updated_at=old),
    ]
    assert refs(attention.links(None, "app:me", "INFY", NOW)) == [
        "strategy:today-mis",
        "strategy:carried",
    ]


def test_failed_positions_keep_the_holding_and_links_are_bounded(sources, monkeypatch):
    sources.positions = [position(str(i)) for i in range(40)]
    assert len(attention.links(None, "app:me", "INFY", NOW)) == attention.MAX_LINKS

    def fail(*args, **kwargs):
        raise RuntimeError("private details")

    monkeypatch.setattr(attention.specialists, "_positions", fail)
    assert refs(attention.links(None, "app:me", "INFY", NOW)) == ["holding:INFY"]
    monkeypatch.setattr(attention.specialists, "_account", fail)
    assert attention.links(None, "app:me", "INFY", NOW) == []


@pytest.mark.parametrize("symbol", ["NIFTY", "BANKNIFTY", "infy", "IN FY", "", None])
def test_only_one_public_share_symbol_is_looked_up(sources, symbol):
    assert attention.links(None, "app:me", symbol, NOW) == []
    assert not sources.calls


def test_another_owner_gets_nothing(monkeypatch):
    monkeypatch.setattr(attention.specialists, "get_configured_app_username", lambda: "me")

    def untouched():
        raise AssertionError("No private read before owner verification")

    assert attention.links(untouched, "app:other", "INFY", NOW) == []


def test_position_query_is_scoped_and_filtered_by_symbol():
    seen = []

    class Db:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            seen.append((str(query), params))
            return SimpleNamespace(all=lambda: [])

    attention.specialists._positions(Db, "app:me", "kite:AB1234", NOW, symbol="INFY")
    [(query, params)] = seen
    assert "s.id AS strategy_id" in query and "= :symbol" in query
    assert params == dict(owner="app:me", account="kite:AB1234", now=NOW, symbol="INFY")

"""Synthetic feeds on the disposable test server. All writes are temporary and rolled back."""

import os
from unittest.mock import Mock

import psycopg2
import pytest

from backend.broker_api.instruments import index_ingestion as indices


@pytest.fixture
def feed(monkeypatch):
    if os.getenv("ASSISTANT_TEST_PG") != "1":
        pytest.skip("Disposable server only")
    db = psycopg2.connect("postgresql://postgres:testonly@127.0.0.1:15433/kite_test")
    with db.cursor() as cur:
        cur.execute("""
            CREATE TEMP TABLE kite_ticker_tickers (LIKE public.kite_ticker_tickers INCLUDING ALL);
            CREATE TEMP TABLE index_refresh_state (LIKE public.index_refresh_state INCLUDING ALL);
            CREATE TEMP TABLE assistant_nifty_history (LIKE public.assistant_nifty_history INCLUDING ALL);
            SET LOCAL search_path = pg_temp;
        """)

    class FixtureConnection:
        def cursor(self, **kwargs):
            cur = db.cursor(**kwargs)
            execute = cur.execute

            # Keep production SQL, redirect only its explicitly qualified table names.
            class Cursor:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    cur.close()

                def __getattr__(self, key):
                    return getattr(cur, key)

                def execute(self, sql, *args):
                    prefix = b"public." if isinstance(sql, bytes) else "public."
                    execute(sql.replace(prefix, prefix[:0]), *args)

            return Cursor()

        def rollback(self):
            db.cursor().execute("ROLLBACK TO SAVEPOINT attempt")

        def commit(self):
            pass

        def close(self):
            pass

    def connection():
        db.cursor().execute("SAVEPOINT attempt")
        return FixtureConnection()

    def mapping(conn, items):
        return {
            i["symbol"]: dict(
                tradingsymbol=i["symbol"],
                exchange="NSE",
                instrument_token=int(i["symbol"][1:]),
            )
            for i in items
        }

    monkeypatch.setattr(indices, "get_db_connection", connection)
    monkeypatch.setattr(indices, "_load_instrument_map", mapping)
    monkeypatch.setattr(
        indices, "_fetch_quote_snapshots", lambda rows, client: client.quotes
    )
    monkeypatch.delenv("KITE_ASSISTANT_ENABLED", raising=False)
    client = Mock()
    client.fetch_index_overview.return_value = {"previousClose": 1000}
    client.quotes = {
        f"S{i}": dict(priceInfo=dict(previousClose=100, lastPrice=100 + i))
        for i in range(1, 16)
    }
    try:
        yield client, db
    finally:
        db.rollback()
        db.close()


def csv(first=1, last=14):
    return "Company Name,Industry,Symbol,Series,ISIN Code\n" + "".join(
        f"Stock {i},Finance,S{i},EQ,INE{i:09d}\n" for i in range(first, last + 1)
    )


@pytest.mark.parametrize("source,size", [("Nifty50", 50), ("NiftyBank", 14), ("Nifty500", 500)])
def test_member_replacement_and_symbol_change_require_a_fresh_weight_basis(feed, source, size):
    from datetime import date

    client, db = feed
    client.fetch_text.return_value = csv(last=size)
    indices.refresh_single_index_constituents(source, client=client)
    weighted = source != "Nifty500"
    if weighted:
        basket = {
            f"S{i}": dict(weight=100 / size, close=100, freefloat_marketcap=5000)
            for i in range(1, size + 1)
        }
        assert indices.apply_monthly_baseline(source, date(2026, 10, 30), basket)

    # S1 leaves and S2 changes its trading symbol while keeping the same ISIN.
    client.fetch_text.return_value = csv(2, size + 1).replace(",S2,", ",S999,")
    result = indices.refresh_single_index_constituents(source, client=client)
    assert result["removed_symbols"] == ["S1", "S2"]
    assert set(result["added_symbols"]) == {"S999", f"S{size + 1}"}
    assert result["needs_review"] is weighted
    with db.cursor() as cur:
        cur.execute("SELECT count(*),count(index_weight),count(points_contribution) FROM kite_ticker_tickers")
        assert cur.fetchone() == (size, 0, 0)
        cur.execute("SELECT isin_code,baseline_ff_factor FROM kite_ticker_tickers WHERE tradingsymbol='S999'")
        assert cur.fetchone() == ("INE000000002", None)
    if weighted:
        with pytest.raises(ValueError, match="each current member"):
            indices.apply_monthly_baseline(source, date(2026, 10, 30), basket)
        basket["S999"] = basket.pop("S2")
        basket[f"S{size + 1}"] = basket.pop("S1")
        assert indices.apply_monthly_baseline(source, date(2026, 11, 30), basket)
        assert indices.get_index_refresh_state(source)["weights_verified"]


def test_index_rebalance_keeps_last_good_roster_and_requires_review(feed):
    client, db = feed
    client.fetch_text.return_value = csv()
    source = "NiftyBank"
    result = indices.refresh_single_index_constituents(source, client=client)
    assert result["needs_review"]
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(index_weight),count(last_updated) FROM kite_ticker_tickers"
        )
        assert cur.fetchone() == (0, 0)
    baselines = {f"S{i}": dict(weight=100 / 14) for i in range(1, 15)}
    assert (
        indices.apply_manual_baseline_seed(source, baselines, client=client)["updated"]
        == 14
    )
    assert indices.get_index_refresh_state(source)["weights_verified"]
    assert indices.refresh_live_metrics(source, client=client)["updated"] == 14
    assert indices.get_worker_index_snapshot(source)["member_count"] == 14
    with db.cursor() as cur:
        cur.execute(
            "SELECT sum(index_weight), sum(points_contribution) FROM kite_ticker_tickers"
        )
        weights, points = cur.fetchone()
        assert abs(float(weights) - 100) < 0.001 and abs(float(points) - 75) < 0.001
    client.fetch_text.return_value = csv(1, 13)
    with pytest.raises(ValueError, match="14 unique"):
        indices.refresh_single_index_constituents(source, client=client)
    indices.refresh_live_metrics(source, client=client)
    state = indices.get_index_refresh_state(source)
    assert not state["complete"] and "14 unique" in state["last_error"]
    with db.cursor() as cur:
        cur.execute("SELECT count(*),count(index_weight) FROM kite_ticker_tickers")
        assert cur.fetchone() == (14, 14)
    client.fetch_text.return_value = csv(2, 15)
    result = indices.refresh_single_index_constituents(source, client=client)
    assert result["added_symbols"] == ["S15"] and result["removed_symbols"] == ["S1"]
    state = indices.get_index_refresh_state(source)
    assert (
        state["complete"]
        and not state["weights_verified"]
        and state["pending_review_count"] == 14
    )
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(index_weight),count(points_contribution) FROM kite_ticker_tickers"
        )
        assert cur.fetchone() == (0, 0)
    with pytest.raises(ValueError, match="each current member"):
        indices.apply_manual_baseline_seed(source, baselines, client=client)


def test_index_incomplete_quotes_cannot_produce_inflated_weights(feed):
    client, db = feed
    client.fetch_text.return_value = csv()
    source = "NiftyBank"
    indices.refresh_single_index_constituents(source, client=client)
    baselines = {f"S{i}": dict(weight=100 / 14) for i in range(1, 15)}
    indices.apply_manual_baseline_seed(source, baselines, client=client)
    del client.quotes["S3"]
    with pytest.raises(ValueError, match="No previous close for S3"):
        indices.apply_manual_baseline_seed(source, baselines, client=client)
    assert indices.refresh_live_metrics(source, client=client)["failed_symbols"] == [
        "S3"
    ]
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(index_weight),count(points_contribution),count(last_updated) FROM kite_ticker_tickers"
        )
        assert cur.fetchone() == (0, 0, 13)
    assert indices.get_index_refresh_state(source)["weights_verified"]
    client.quotes["S3"] = dict(priceInfo=dict(previousClose=100, lastPrice=103))
    assert indices.refresh_live_metrics(source, client=client)["updated"] == 14
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(index_weight),sum(index_weight) FROM kite_ticker_tickers"
        )
        count, total = cur.fetchone()
    assert count == 14 and abs(float(total) - 100) < 0.001


def test_legacy_basis_requires_common_date_and_unchanged_identity(feed):
    client, db = feed
    client.fetch_text.return_value = csv()
    source = "NiftyBank"
    indices.refresh_single_index_constituents(source, client=client)
    baselines = {f"S{i}": dict(weight=100 / 14) for i in range(1, 15)}
    indices.apply_manual_baseline_seed(source, baselines, client=client)
    with db.cursor() as cur:
        cur.execute(
            "UPDATE kite_ticker_tickers SET weight_source='manual_normalized_seed'"
        )
    indices.refresh_single_index_constituents(source, client=client)
    state = indices.get_index_refresh_state(source)
    assert state["weight_basis"] == "legacy_estimate" and not state["weights_verified"]
    assert not state["needs_review"] and state["baseline_as_of_date"]
    with db.cursor() as cur:
        cur.execute(
            "UPDATE kite_ticker_tickers SET baseline_as_of_date=baseline_as_of_date-1 WHERE tradingsymbol='S1'"
        )
    assert indices.get_index_refresh_state(source)["weight_basis"] is None
    with db.cursor() as cur:
        cur.execute(
            "UPDATE kite_ticker_tickers SET baseline_as_of_date=baseline_as_of_date+1 WHERE tradingsymbol='S1'"
        )
    client.fetch_text.return_value = csv().replace("INE000000001", "INE000000099")
    assert indices.refresh_single_index_constituents(source, client=client)[
        "needs_review"
    ]
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(index_weight),count(baseline_ff_factor) FROM kite_ticker_tickers"
        )
        assert cur.fetchone() == (0, 13)


def test_published_basket_reaches_report_and_movers(feed, monkeypatch):
    import asyncio
    from backend.app import database
    from backend.market import movers

    client, db = feed
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    monkeypatch.setattr(database, "get_db_connection", indices.get_db_connection)
    client.fetch_text.return_value = csv()
    indices.refresh_single_index_constituents("NiftyBank", client=client)
    client.fetch_text.return_value = csv(last=50)
    client.quotes.update(
        {
            f"S{i}": dict(priceInfo=dict(previousClose=100, lastPrice=100 + i))
            for i in range(16, 51)
        }
    )
    indices.refresh_single_index_constituents("Nifty50", client=client)
    indices.apply_manual_baseline_seed(
        "Nifty50", {f"S{i}": dict(weight=2) for i in range(1, 51)}, client=client
    )
    with db.cursor() as cur:
        cur.execute(
            "SELECT members FROM assistant_nifty_history ORDER BY observed_at DESC LIMIT 1"
        )
        members = cur.fetchone()[0]
    assert len(members) == 50 and sum(m["in_bank"] for m in members) == 14
    assert all(m["factor_source"] == "manual_confirmed" for m in members)
    rows, warnings = asyncio.run(movers.read_constituents("Nifty50"))
    assert len(rows) == 50 and not warnings
    quotes = {r["tradingsymbol"]: dict(ltp=101, prev_close=100) for r in rows}
    data = movers.compute_movers(rows, quotes, 1000, 1010)
    assert data["residual_points"] == pytest.approx(0)


def test_monthly_baseline_reprices_from_report_close_and_repairs_rebalance(feed):
    from datetime import date

    client, db = feed
    source = "NiftyBank"
    client.fetch_text.return_value = csv()
    indices.refresh_single_index_constituents(source, client=client)
    day = date(2026, 10, 30)
    basket = {
        f"S{i}": dict(
            weight=100 / 14, close=50 if i == 1 else 100, freefloat_marketcap=5000
        )
        for i in range(1, 15)
    }
    assert indices.apply_monthly_baseline(source, day, basket)
    with db.cursor() as cur:
        cur.execute("""
            SELECT baseline_ff_factor,baseline_as_of_date,weight_source,index_weight,last_updated
            FROM kite_ticker_tickers WHERE tradingsymbol='S1'
        """)
        assert cur.fetchone() == (100, day, "nse_monthly", None, None)
    indices.refresh_live_metrics(source, client=client)
    assert not indices.apply_monthly_baseline(source, day, basket)
    with db.cursor() as cur:
        cur.execute(
            "SELECT index_weight FROM kite_ticker_tickers WHERE tradingsymbol='S1'"
        )
        assert float(cur.fetchone()[0]) == pytest.approx(
            100 * 202 / (202 + sum(range(102, 115))), abs=0.0001
        )
    client.fetch_text.return_value = csv(2, 15)
    indices.refresh_single_index_constituents(source, client=client)
    with pytest.raises(ValueError, match="each current member"):
        indices.apply_monthly_baseline(source, day, basket)
    assert indices.get_index_refresh_state(source)["needs_review"]
    basket["S15"] = basket.pop("S1")
    assert indices.apply_monthly_baseline(source, date(2026, 11, 30), basket)
    assert not indices.get_index_refresh_state(source)["needs_review"]
    assert not indices.apply_monthly_baseline(source, day, basket)
    indices.apply_manual_baseline_seed(source, basket, client=client)
    assert not indices.apply_monthly_baseline(source, date(2026, 11, 30), basket)

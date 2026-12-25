"""Real-PostgreSQL publication acceptance for the instrument catalog (C3/C4).

Runs against a dedicated scratch database on the disposable PostgreSQL server.
The fixtures truncate the catalog and calendar tables. Set
``CATALOG_TEST_DATABASE_URL`` to enable.

Example:

    alembic -c backend/alembic.ini upgrade head   # with DATABASE_URL pointed at the scratch database
    CATALOG_TEST_DATABASE_URL='postgresql://postgres:testonly@127.0.0.1:15433/kite_catalog_scratch' \
      pytest tests/integration/test_catalog_publication_postgres.py -q
"""

from __future__ import annotations

import concurrent.futures
import json
import os
from datetime import date, datetime, timedelta, timezone

import pytest
import psycopg2
from sqlalchemy import create_engine, text

from backend.broker_api.instruments import catalog as catalog_module
from backend.broker_api.instruments.catalog import (
    CatalogRefreshPublisher,
    InstrumentCatalog,
    RefreshFailure,
)
from backend.broker_api.market.exchange_calendar import CSV_SCHEMA_VERSION, import_calendar_csv
from backend.platform import owner_alerts

CATALOG_DB_URL = os.environ.get("CATALOG_TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not CATALOG_DB_URL,
    reason="CATALOG_TEST_DATABASE_URL not set; real-PostgreSQL publication tests skipped",
)


@pytest.fixture(scope="module")
def engine():
    engine = create_engine(CATALOG_DB_URL)
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def reset_catalog(engine):
    with engine.begin() as conn:
        conn.execute(text(
            "TRUNCATE public.instrument_catalog_staging, "
            "public.instrument_broker_mappings, public.instrument_catalog_records, "
            "public.instrument_catalog_generations CASCADE"
        ))
        conn.execute(text("""
            TRUNCATE public.exchange_calendar_sessions, public.exchange_calendar_source_documents
        """))


@pytest.fixture(autouse=True)
def owner_alerts_sent(monkeypatch):
    alerts = []
    monkeypatch.setattr(owner_alerts, "alert_owner_nowait", lambda **alert: alerts.append(alert))
    return alerts


@pytest.fixture()
def refresh_clock(monkeypatch):
    def set_clock(day, *, utc_hour=3, minute=0):
        instant = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc).replace(
            hour=utc_hour, minute=minute,
        )
        monkeypatch.setattr(catalog_module, "_utcnow_iso", instant.isoformat)
        return instant.isoformat()

    return set_clock


@pytest.fixture()
def publisher_factory(engine):
    def _make(**kwargs):
        kwargs.setdefault("minimum_count", 1)
        return CatalogRefreshPublisher(
            connection_factory=lambda: psycopg2.connect(CATALOG_DB_URL), **kwargs
        )

    return _make


def _nse_rows(n):
    return [
        {
            "instrument_token": 100000 + i,
            "exchange_token": i,
            "tradingsymbol": f"SYM{i}",
            "name": f"SYM{i}",
            "instrument_type": "EQ",
            "segment": "NSE",
            "exchange": "NSE",
            "tick_size": 0.05,
            "lot_size": 1,
            "strike": None,
            "expiry": None,
        }
        for i in range(n)
    ]


def _mcx_rows(n):
    return [
        {
            "instrument_token": 200000 + i,
            "exchange_token": 1000 + i,
            "tradingsymbol": f"GOLD{i}FUT",
            "name": "GOLD",
            "instrument_type": "FUT",
            "segment": "MCX-FUT",
            "exchange": "MCX",
            "tick_size": 1,
            "lot_size": 100,
            "strike": None,
            "expiry": date(2026, 12, 28),
        }
        for i in range(n)
    ]


def _cds_rows(n):
    return [
        {
            "instrument_token": 300000 + i,
            "exchange_token": 2000 + i,
            "tradingsymbol": f"USDINR{i}FUT",
            "name": "USDINR",
            "instrument_type": "FUT",
            "segment": "CDS-FUT",
            "exchange": "CDS",
            "tick_size": 0.0025,
            "lot_size": 1000,
            "strike": None,
            "expiry": date(2026, 11, 26),
        }
        for i in range(n)
    ]


def _nfo_rows(indices, expiry=None):
    return [
        {
            "instrument_token": 400000 + i,
            "tradingsymbol": f"NIFTY{i}FUT",
            "instrument_type": "FUT",
            "segment": "NFO-FUT",
            "exchange": "NFO",
            "expiry": expiry,
        }
        for i in indices
    ]


def _view_stats(engine):
    with engine.connect() as conn:
        generations = conn.execute(text(
            "SELECT COUNT(DISTINCT catalog_generation) FROM public.instrument_catalog_published_v"
        )).scalar()
        total = conn.execute(text(
            "SELECT COUNT(*) FROM public.instrument_catalog_published_v"
        )).scalar()
        mcx = conn.execute(text(
            "SELECT COUNT(*) FROM public.instrument_catalog_published_v WHERE exchange = 'MCX'"
        )).scalar()
    return int(generations), int(total), int(mcx)


def test_underlying_backfill_batches_stay_in_one_transaction(engine):
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from backend.broker_api.broker_api import _parse_and_backfill_underlying

    with engine.connect() as conn:
        conn.execute(text("""
            CREATE TEMP TABLE kite_instruments ON COMMIT DROP AS
            SELECT i AS instrument_token, 'FAKE' || i AS tradingsymbol,
                   CASE WHEN i=2501 THEN 'OTHER' ELSE 'EQ' END AS instrument_type,
                   CASE WHEN i=1 THEN 'KEEP' END AS underlying, NULL::text AS option_type
            FROM generate_series(1,2501) i
        """))
        with Session(conn, join_transaction_mode="create_savepoint") as db:
            @event.listens_for(db, "after_flush", once=True)
            def fail_first_batch(session, context):
                assert len(session.dirty) <= 1000
                raise RuntimeError("rollback test")

            with pytest.raises(RuntimeError, match="rollback test"):
                _parse_and_backfill_underlying(db)
            assert db.scalar(text("SELECT count(underlying) FROM kite_instruments")) == 1
            assert _parse_and_backfill_underlying(db) == dict(processed=2500, updated=2499, skipped=1)
            assert _parse_and_backfill_underlying(db, only_nulls=False) == dict(
                processed=2501, updated=1, skipped=2500,
            )


def test_full_then_scoped_refresh_keeps_single_generation(engine, publisher_factory):
    publisher = publisher_factory()

    full = publisher.publish({"NSE": _nse_rows(5), "MCX": _mcx_rows(2)})
    assert full.status == "published"
    assert full.record_count == 7

    scoped = publisher.publish({"NSE": _nse_rows(6)})
    assert scoped.status == "published"

    generations, total, mcx = _view_stats(engine)
    # C3: the published view is ONE generation even after a scoped refresh,
    # and retained MCX rows did not disappear (Go's single-generation contract).
    assert generations == 1
    assert total == 8
    assert mcx == 2
    # freshness is not faked: MCX is retained from the FIRST generation
    assert scoped.exchange_sources["MCX"]["state"] == "retained"
    assert scoped.exchange_sources["MCX"]["source_generation"] == full.generation_id
    assert scoped.exchange_sources["MCX"]["observed_at"] is not None
    assert scoped.exchange_sources["NSE"]["state"] == "accepted"


def test_truncated_refresh_retains_previous_state(engine, publisher_factory):
    publisher = publisher_factory(coverage_floor_ratio=0.5)
    good = publisher.publish({"NSE": _nse_rows(6)})
    assert good.status == "published"

    # One-row truncated NSE download must NOT retire 5 valid instruments.
    truncated = publisher.publish({"NSE": _nse_rows(1)})
    assert truncated.status == "failed"
    assert "suspiciously truncated" in truncated.validation_errors["NSE"]

    catalog = InstrumentCatalog(db=lambda: engine.connect())
    assert catalog.health()["generation"] == good.generation_id
    generations, total, _mcx = _view_stats(engine)
    assert generations == 1
    assert total == 6  # nothing retired by the truncated payload


def test_failed_scoped_refresh_displaces_nothing(engine, publisher_factory):
    publisher = publisher_factory()

    good = publisher.publish({"NSE": _nse_rows(5), "MCX": _mcx_rows(1)})
    failed = publisher.publish({}, failures=[RefreshFailure("BSE", "download timed out")])
    assert failed.status == "failed"

    catalog = InstrumentCatalog(db=lambda: engine.connect())
    health = catalog.health()
    assert health["generation"] == good.generation_id  # last usable publication
    assert health["status"] in ("published", "degraded")
    assert health["latest_attempt"]["status"] == "failed"


def test_concurrent_publications_serialize_to_one_generation(engine, publisher_factory):
    """Three overlapping refreshes (different exchanges) must serialize and
    end in one coherent single-generation view covering all of them."""
    def _publish(exchange, rows):
        publisher = publisher_factory()
        return publisher.publish({exchange: rows})

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futures = [
            pool.submit(_publish, "NSE", _nse_rows(8)),
            pool.submit(_publish, "MCX", _mcx_rows(2)),
            pool.submit(_publish, "CDS", _cds_rows(3)),
        ]
        results = [f.result() for f in futures]

    assert all(r.status == "published" for r in results)
    generations, total, _mcx = _view_stats(engine)
    # serialized publications: the final view is one coherent last-writer state
    assert generations == 1
    assert total == 13
    with engine.connect() as conn:
        per_exchange = conn.execute(text(
            "SELECT exchange, COUNT(*) FROM public.instrument_catalog_published_v GROUP BY exchange ORDER BY exchange"
        )).all()
    assert {row[0]: int(row[1]) for row in per_exchange} == {"CDS": 3, "MCX": 2, "NSE": 8}


@pytest.mark.parametrize(("indices", "reason"), [
    ([0], "suspiciously truncated"),
    (range(4, 8), "identity coverage"),
])
def test_derivative_refresh_refuses_truncated_or_replacement_payload(
    publisher_factory, indices, reason,
):
    publisher = publisher_factory()
    assert publisher.publish({"NFO": _nfo_rows(range(4))}).status == "published"

    refused = publisher.publish({"NFO": _nfo_rows(indices)})
    assert refused.status == "failed"
    assert reason in refused.validation_errors["NFO"]


def test_derivative_refresh_recovers_after_expiry_and_keeps_history(
    engine, publisher_factory, refresh_clock,
):
    with engine.connect() as conn:
        today = conn.execute(text("SELECT CURRENT_DATE")).scalar()
    publisher = publisher_factory()
    expired = _nfo_rows(range(4, 16), today - timedelta(days=20))
    live = (
        _nfo_rows([0], today) + _nfo_rows([1]) + _nfo_rows([2, 3], today + timedelta(days=10))
    )
    refresh_clock(today - timedelta(days=35))
    assert publisher.publish({"NFO": expired + live}).status == "published"
    for days_ago in (34, 33, 32, 15, 6):
        refresh_clock(today - timedelta(days=days_ago))
        assert publisher.publish({"NFO": live[:1]}).status == "failed"

    # 18:30 UTC yesterday is midnight today in India. Today's expiry
    # and the row with no expiry must both count toward the four-row baseline.
    refresh_clock(today - timedelta(days=1), utc_hour=18, minute=30)
    wrong_overlap = publisher.publish({"NFO": live[:1] + _nfo_rows([16, 17])})
    assert wrong_overlap.status == "failed"
    assert "identity coverage" in wrong_overlap.validation_errors["NFO"]
    recovered = publisher.publish({"NFO": live[:2] + _nfo_rows([16])})
    assert recovered.status == "published"

    with engine.connect() as conn:
        counts = dict(conn.execute(text("""
            SELECT lifecycle_status, count(*) FROM public.instrument_catalog_records
            WHERE exchange = 'NFO' GROUP BY lifecycle_status
        """)).all())
    assert counts == {"active": 3, "expired": 12, "retired": 2}


def test_retained_sources_keep_last_acceptance_even_after_legacy_retention(
    engine, publisher_factory, refresh_clock,
):
    publisher = publisher_factory()
    observed_at = refresh_clock(date(2026, 12, 3))
    original = publisher.publish({"NFO": _nfo_rows(range(4))})
    refresh_clock(date(2026, 12, 4))
    scoped = publisher.publish({"NSE": _nse_rows(5)})
    expected = {
        "state": "retained", "source_generation": original.generation_id,
        "observed_at": observed_at, "record_count": 4,
    }
    assert scoped.exchange_sources["NFO"] == expected

    # An old publisher would replace NFO provenance with the scoped generation.
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE public.instrument_catalog_generations SET exchange_sources =
                jsonb_set(exchange_sources, '{NFO}', CAST(:source AS jsonb))
            WHERE id = :generation
        """), {"generation": scoped.generation_id, "source": json.dumps({
            **expected, "source_generation": scoped.generation_id,
            "record_count": 99, "observed_at": "2026-12-04T03:00:00+00:00",
        })})
    catalog = InstrumentCatalog(db=lambda: engine.connect())
    assert catalog.health()["exchange_sources"]["NFO"] == expected

    refresh_clock(date(2026, 12, 7))
    failed = publisher.publish({}, failures=[RefreshFailure("NFO", "offline")])
    assert failed.exchange_sources["NFO"] == {**expected, "reason": "offline"}
    partial = publisher.publish({"NSE": _nse_rows(5)}, failures=[RefreshFailure("NFO", "offline")])
    assert partial.exchange_sources["NFO"] == failed.exchange_sources["NFO"]


def test_retained_exchange_alerts_once_per_trading_day(
    engine, publisher_factory, refresh_clock, owner_alerts_sent,
):
    thursday = date(2026, 12, 3)
    days = [
        "2026-12-04,REGULAR,09:15,15:30,true",
        "2026-12-05,HOLIDAY,,,true",
        "2026-12-06,HOLIDAY,,,true",
        "2026-12-07,HOLIDAY,,,true",
        "2026-12-08,REGULAR,09:15,15:30,true",
        "2026-12-09,REGULAR,09:15,15:30,true",
        "2026-12-10,REGULAR,09:15,15:30,true",
    ]
    conn = engine.raw_connection()
    try:
        import_calendar_csv(
            conn, "session_date,session_type,opens_at,closes_at,verified\n" + "\n".join(days),
            exchange="NSE", segment="CM", apply=True, parser_version=CSV_SCHEMA_VERSION,
            source_reference="test fixture", official_source_document_sha256="1" * 64,
            actor="test", reason="catalog staleness",
        )
    finally:
        conn.close()

    refresh_clock(thursday)
    publisher_factory().publish({"NFO": _nfo_rows(range(4))})
    failure = [RefreshFailure("NFO", "offline")]
    for offset in (1, 2, 3, 4):
        refresh_clock(thursday + timedelta(days=offset))
        publisher_factory().publish({}, failures=failure)
    assert owner_alerts_sent == []

    refresh_clock(date(2026, 12, 8))
    publisher_factory().publish({}, failures=failure)
    publisher_factory().publish({"NSE": _nse_rows(5)}, failures=failure)
    assert len(owner_alerts_sent) == 1
    assert "NFO" in owner_alerts_sent[0]["message"]
    assert "2026-12-04" in owner_alerts_sent[0]["message"]
    assert "2026-12-03" in owner_alerts_sent[0]["message"]

    refresh_clock(date(2026, 12, 9))
    publisher_factory().publish({}, failures=failure)
    assert len(owner_alerts_sent) == 2
    publisher_factory().publish({"NFO": _nfo_rows(range(4)), "NSE": _nse_rows(5)})
    refresh_clock(date(2026, 12, 10))
    publisher_factory().publish({"NSE": _nse_rows(5)}, failures=failure)
    assert len(owner_alerts_sent) == 2


def _mappings(engine, token):
    with engine.connect() as conn:
        return conn.execute(text(
            "SELECT broker_symbol, valid_from_generation::text, valid_to_generation::text, is_current "
            "FROM public.instrument_broker_mappings m JOIN public.instrument_catalog_generations g "
            "ON g.id = m.valid_from_generation WHERE broker_token = :token ORDER BY g.published_at"
        ), {"token": token}).fetchall()


def test_a_mapping_is_written_only_when_it_changes(engine, publisher_factory):
    publisher = publisher_factory()
    runs = [publisher.publish({"NSE": _nse_rows(4)}).generation_id for _ in range(3)]
    assert _mappings(engine, 100000) == [("SYM0", runs[0], None, True)]

    swapped = _nse_rows(4)
    swapped[0]["instrument_token"], swapped[1]["instrument_token"] = 100001, 100000
    last = publisher.publish({"NSE": swapped}).generation_id
    assert _mappings(engine, 100000) == [("SYM0", runs[0], last, False), ("SYM1", last, None, True)]
    assert _mappings(engine, 100002) == [("SYM2", runs[0], None, True)]


def test_only_the_last_two_payloads_per_exchange_are_kept(engine, publisher_factory):
    publisher = publisher_factory()
    first = publisher.publish({"NSE": _nse_rows(3), "MCX": _mcx_rows(2)}).generation_id
    later = [publisher.publish({"NSE": _nse_rows(3)}).generation_id for _ in range(3)]
    with engine.connect() as conn:
        kept = set(conn.execute(text(
            "SELECT DISTINCT source_exchange, generation_id::text FROM public.instrument_catalog_staging"
        )).fetchall())
    assert kept == {("MCX", first), ("NSE", later[1]), ("NSE", later[2])}


def test_contract_search_and_expiry_dates(publisher_factory):
    """Words match in any order of detail; shares first, then the nearest contract."""
    def contract(token, symbol, kind, expiry, strike=None):
        return {
            "instrument_token": token, "tradingsymbol": symbol, "name": "NIFTY",
            "instrument_type": kind, "segment": "NFO-FUT" if kind == "FUT" else "NFO-OPT",
            "exchange": "NFO", "expiry": expiry, "strike": strike,
        }

    publisher_factory().publish({
        "NSE": [{**_nse_rows(1)[0], "tradingsymbol": "NIFTYBEES", "name": "NIFTY ETF"}],
        "NFO": [
            contract(1, "NIFTY27JAN24000CE", "CE", date(2027, 1, 25), 24000),
            contract(2, "NIFTY26DEC24000CE", "CE", date(2026, 12, 29), 24000),
            contract(3, "NIFTY26DEC24000PE", "PE", date(2026, 12, 29), 24000),
            contract(4, "NIFTY26DECFUT", "FUT", date(2026, 12, 29)),
        ],
    })
    catalog = InstrumentCatalog(db=_session_factory())
    assert [item.public_key for item in catalog.search("nifty 24000 ce")] == [
        "NFO:NIFTY26DEC24000CE", "NFO:NIFTY27JAN24000CE",
    ]
    assert [item.public_key for item in catalog.search("NIFTY")][:3] == [
        "NSE:NIFTYBEES", "NFO:NIFTY26DECFUT", "NFO:NIFTY26DEC24000CE",
    ]
    assert catalog.expiries({"NFO:NIFTY26DECFUT", "NSE:NIFTYBEES", "NFO:GONE"}) == {
        "NFO:NIFTY26DECFUT": date(2026, 12, 29),
    }


def _session_factory():
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=create_engine(CATALOG_DB_URL))

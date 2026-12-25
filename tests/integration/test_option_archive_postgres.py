"""The option archive reader on PostgreSQL, in a temporary table of its own.

    ALERTS_TEST_DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
"""

import json
import os
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.workflows import option_archive
from backend.workflows.option_archive import IST, OptionArchive
from backend.workflows.watch import WatchError, parse_watch, summary_of
from backend.workflows.watch_sources import OptionSource

URL = os.environ.get("ALERTS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="ALERTS_TEST_DATABASE_URL is not set")
DAY = date(2026, 12, 24)
CALL, PUT = "NFO:NIFTY26DEC25200CE", "NFO:NIFTY26DEC25200PE"


@pytest.fixture
def archive():
    engine = create_engine(URL.replace("postgresql://", "postgresql+psycopg2://"), poolclass=StaticPool)
    factory = sessionmaker(bind=engine)
    with factory.begin() as session:
        session.execute(text("DROP TABLE IF EXISTS pg_temp.assistant_option_samples"))
        session.execute(text(
            "CREATE TEMP TABLE assistant_option_samples (slot timestamptz PRIMARY KEY, observed_at timestamptz, payload jsonb)"))
    yield OptionArchive(factory), factory
    engine.dispose()


def slot(hour, minute, day=DAY):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


def leg(side, ltp, oi, iv=0.12, first=1000, source="per_strike", **extra):
    return {"symbol": f"NIFTY26DEC25200{side}", "side": side, "strike": 25200.0, "ltp": ltp, "oi": oi, "iv": iv,
            "iv_source": source, "oi_first_seen": first, "in_window": True, "book": {"bid": ltp - 1, "ask": ltp + 1}, **extra}


def record(factory, when, legs, **payload):
    body = {"status": "ok", "spot": 25000.0, "atm": 25200.0, "expiry": "2026-12-29", "missing_quotes": 0, "legs": legs, **payload}
    with factory.begin() as session:
        session.execute(text("INSERT INTO assistant_option_samples VALUES (:s, :o, CAST(:p AS jsonb))"),
                        {"s": when, "o": when + timedelta(seconds=25), "p": json.dumps(body)})


HOURS = (slot(9, 15).time(), slot(15, 30).time())


def test_changes_are_measured_from_the_first_sample_of_the_day(archive):
    reader, factory = archive
    record(factory, slot(15, 25, DAY - timedelta(days=1)), [leg("CE", 500, 9000), leg("PE", 500, 9000)])
    record(factory, slot(9, 15), [leg("CE", 100, 1000), leg("PE", 200, 1000, iv=0.10)])
    assert len(reader.current(slot(9, 16), HOURS, None)) == 1
    record(factory, slot(9, 20), [leg("CE", 110, 1200), leg("PE", 150, 3000, iv=0.13)])  # only the new row is read
    samples = reader.current(slot(9, 21), HOURS, None)
    assert [s.slot for s in samples] == [slot(9, 15), slot(9, 20)]
    call, put = (reader.values(samples[-1], key) for key in (CALL, PUT))
    assert call["option.premium_change_pct"] == pytest.approx(10)
    assert call["option.oi_change_pct"] == pytest.approx(20)
    assert put["option.iv_change"] == pytest.approx(3)
    assert call["option.from_spot_pct"] == pytest.approx(0.8)
    assert call["option.spread_pct"] == pytest.approx(100 * 2 / 110)
    assert call["option.pcr"] == put["option.pcr"] == pytest.approx(2.5)
    assert call["option.atm_iv"] == pytest.approx(12.5)
    assert call["option.straddle_pct"] == pytest.approx(100 * 260 / 25000)


def test_numbers_that_need_a_missing_price_are_left_out(archive):
    reader, factory = archive
    record(factory, slot(9, 15), [leg("CE", 100, None, source="expiry_fallback")], missing_quotes=21)
    values = reader.values(reader.current(slot(9, 16), HOURS, None)[0], CALL)
    assert values["option.premium"] == 100
    assert not {"option.iv", "option.oi", "option.oi_change_pct", "option.pcr", "option.straddle_pct"} & set(values)


def test_only_an_unbroken_recent_run_is_current(archive):
    reader, factory = archive
    for minute in (15, 25, 30):
        record(factory, slot(9, minute), [leg("CE", 100, 1000)])
    assert [s.slot.astimezone(IST).minute for s in reader.current(slot(9, 31), HOURS, None)] == [25, 30]
    assert reader.current(slot(9, 45), HOURS, None) == []  # two samples missed
    # In the evening the closing sample is current only for the last session.
    assert reader.current(slot(20, 0), None, DAY) and not reader.current(slot(20, 0), None, DAY + timedelta(days=1))
    assert reader.current(slot(20, 0), HOURS, DAY) == []  # recording stopped long before the close


def test_iv_rank_waits_for_enough_history(archive, monkeypatch):
    reader, factory = archive
    for back, iv in ((3, 0.10), (2, 0.20), (1, 0.14)):
        day = DAY - timedelta(days=back)
        record(factory, slot(9, 15, day), [leg("CE", 1, 1, iv=0.9), leg("PE", 1, 1, iv=0.9)])
        record(factory, slot(15, 25, day), [leg("CE", 1, 1, iv=iv), leg("PE", 1, 1, iv=iv)])  # the close counts
    record(factory, slot(9, 15), [leg("CE", 1, 1, iv=0.15), leg("PE", 1, 1, iv=0.15)])
    newest = reader.samples(slot(9, 16))[-1]
    assert reader.iv_rank(newest) == (None, 3)
    monkeypatch.setattr(option_archive, "IV_RANK_SESSIONS", 3)
    rank, sessions = reader.iv_rank(newest)
    assert rank == pytest.approx(50) and sessions == 3


def test_an_option_alert_gets_one_number_per_sample_and_starts_again_after_a_gap(archive):
    reader, factory = archive
    now = [slot(9, 16)]
    source = OptionSource(parse_watch({"kind": "option", "measure": "pcr"}), reader, lambda: now[0], "e")
    record(factory, slot(9, 15), [leg("CE", 1, 100), leg("PE", 1, 120)])
    first = source.read()
    assert (first.ltp, first.epoch_id, first.received_at) == (1.2, "e:0", None)
    assert source.read() is None  # nothing new
    record(factory, slot(9, 20), [leg("CE", 1, 100), leg("PE", 1, 90)])
    now[0] = slot(9, 21)
    assert (source.read().epoch_id) == "e:0"
    record(factory, slot(9, 35), [leg("CE", 1, 100), leg("PE", 1, 150)])
    now[0] = slot(9, 36)
    assert (source.read().epoch_id) == "e:1"
    now[0] = slot(10, 0)
    assert source.read() is None  # too old


def test_the_option_watch_block_is_checked():
    spec = parse_watch({"kind": "option", "measure": "iv", "instrument": CALL})
    assert summary_of(spec) == {"quantity": "implied volatility", "unit": "percent"}
    for bad in ({"measure": "iv"}, {"measure": "pcr", "instrument": CALL}, {"measure": "iv", "instrument": "NFO:BANKNIFTY26DEC1CE"}):
        with pytest.raises(WatchError):
            parse_watch({"kind": "option", **bad})

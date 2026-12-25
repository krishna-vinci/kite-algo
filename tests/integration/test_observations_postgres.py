"""Use only the assistant's isolated schema on loopback port 15433."""

import asyncio
from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text

from backend.assistant import observations
from backend.options.market.session_pins import OpenRunLegs
from tests.assistant.test_observations import NOW, chain
from tests.integration.test_assistant_postgres import sessions  # noqa: F401


def test_immutable_slot_and_no_future_context(sessions, monkeypatch):  # noqa: F811
    migration = import_module("backend.alembic.versions.20261220_observations")
    with sessions.begin() as db:
        db.execute(
            text("""
            CREATE TABLE exchange_calendar_sessions(exchange text, segment text, session_date date,
                opens_at time, closes_at time, verified boolean, calendar_version int);
            INSERT INTO exchange_calendar_sessions VALUES ('NSE','CM','2026-12-21','09:15','15:30',true,1);
            CREATE TABLE order_trade_fills(account_id text, trade_id text, fill_timestamp timestamptz);
            CREATE TABLE paper_trades(account_scope text, trade_id text, trade_timestamp timestamptz);
            CREATE TABLE journal_decision_events(run_id uuid, id bigint, occurred_at timestamptz);
            CREATE TABLE journal_timeline_events(environment_id uuid, id uuid, occurred_at timestamptz);
            CREATE TABLE option_run_states(strategy_run_id text, metadata jsonb);
            CREATE TABLE instrument_broker_mappings(instrument_id int, broker_token int, broker text, is_current bool);
            CREATE TABLE instrument_catalog_records(instrument_id int, tradingsymbol text, expiry date,
                option_type text, strike float, exchange text, underlying text, lifecycle_status text);
            INSERT INTO instrument_broker_mappings VALUES (1,1,'kite',true);
            INSERT INTO instrument_catalog_records VALUES (1,'NIFTY26D2224000CE','2026-12-22','CE',24000,'NFO','NIFTY','active');
        """)
        )
        with Operations.context(MigrationContext.configure(db.connection())):
            migration.upgrade()
        db.execute(
            text("""
            INSERT INTO order_trade_fills VALUES ('a','1',:now - interval '1 second');
            INSERT INTO paper_trades VALUES ('a','1',:now + interval '1 second');
            INSERT INTO journal_decision_events VALUES (gen_random_uuid(),2,:now + interval '6 minutes');
        """),
            {"now": NOW},
        )
    tracked = OpenRunLegs()
    tracked.tokens.add(1)
    monkeypatch.setattr(observations, "open_run_legs", lambda factory: tracked)
    manager = SimpleNamespace(sessions={"NIFTY": SimpleNamespace(snapshot=chain())})
    manager.market_data = SimpleNamespace(
        latest_ticks={1: {"exchange_timestamp": NOW, "last_price": 3.2}}
    )
    for offset in (0, 10, 300):
        asyncio.run(
            observations.tick(
                NOW + timedelta(seconds=offset), factory=sessions, manager=manager
            )
        )
        manager.sessions.clear()
    with sessions() as db:
        assert (
            db.scalar(
                text(
                    "SELECT payload->'legs'-> -1->>'source' FROM assistant_option_samples ORDER BY slot LIMIT 1"
                )
            )
            == "pinned_tick"
        )
        assert db.scalars(
            text(
                "SELECT payload->>'status' FROM assistant_option_samples ORDER BY slot"
            )
        ).all() == ["partial", "gap"]
        assert dict(
            db.execute(
                text(
                    "SELECT source,nifty_context_at FROM assistant_journal_observations"
                )
            ).all()
        ) == {
            "live_fill": None,
            "paper_fill": NOW,
            "decision": None,
        }


def test_straddle_uses_latest_observed_pair_and_same_time_prior(sessions, monkeypatch):  # noqa: F811
    import json
    import sys
    from unittest.mock import AsyncMock
    from backend.assistant import derivatives
    from tests.assistant.test_derivatives import snapshot

    events = AsyncMock(return_value=([dict(label="India", value="Scheduled")], []))
    monkeypatch.setitem(
        sys.modules, "backend.assistant.specialists", SimpleNamespace(events=events)
    )
    with sessions.begin() as db:
        db.execute(
            text(
                "CREATE TABLE assistant_option_samples(slot timestamptz PRIMARY KEY,observed_at timestamptz,payload jsonb)"
            )
        )
        for minutes in (-7 * 24 * 60, -5, 0, 5):
            slot, observed, payload = snapshot(
                NOW + timedelta(minutes=minutes), total=100 + minutes / 1000
            )
            db.execute(
                text(
                    "INSERT INTO assistant_option_samples VALUES(:slot,:at,CAST(:data AS jsonb))"
                ),
                dict(slot=slot, at=observed, data=json.dumps(payload)),
            )
    result = asyncio.run(derivatives.analyze(sessions, "app:alice", {}, NOW))
    assert result["metrics"]["premium"] == 100
    assert result["metrics"]["comparables"] == 1
    assert result["card"]["rows"][-1]["value"] == "Scheduled"


def test_first_valid_open_interest_ignores_bad_earlier_quotes(sessions, monkeypatch):  # noqa: F811
    with sessions.begin() as db:
        db.execute(text("""
            CREATE TABLE exchange_calendar_sessions(exchange text, segment text, session_date date,
                opens_at time, closes_at time, verified boolean, calendar_version int);
            INSERT INTO exchange_calendar_sessions VALUES ('NSE','CM','2026-12-21','09:15','15:30',true,1);
            CREATE TABLE assistant_option_samples(slot timestamptz PRIMARY KEY,observed_at timestamptz,payload jsonb);
        """))
        for minutes, value in ((15, -1), (10, 0), (5, 180)):
            db.execute(text("""
                INSERT INTO assistant_option_samples VALUES (:t, :t, jsonb_build_object('legs',
                    jsonb_build_array(jsonb_build_object('identity','2026-12-22:NIFTY26D2225000CE:25000','oi',:oi))))
            """), {"t": NOW - timedelta(minutes=minutes), "oi": value})
    monkeypatch.setattr(observations, "open_run_legs", lambda factory: OpenRunLegs())
    observations._record(NOW, sessions, chain(), {})
    with sessions() as db:
        payload = db.scalar(text("SELECT payload FROM assistant_option_samples WHERE slot=:slot"), {"slot": NOW})
        leg = next(x for x in payload["legs"] if x["strike"] == 25000)
        assert leg["oi"] == 200 and leg["oi_first_seen"] == 0

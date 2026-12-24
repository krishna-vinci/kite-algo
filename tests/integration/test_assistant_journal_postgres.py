"""Exercise Journal v3 and migrated I1 schema, with fixture data rolled back."""

import asyncio
from datetime import datetime, timedelta
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.assistant import journal_review as jr
from backend.market.market_hours import IST


@pytest.mark.skipif(
    os.getenv("ASSISTANT_TEST_PG") != "1", reason="requires migrated disposable test DB"
)
def test_review_read_only_migrated():
    engine = create_engine("postgresql://postgres:testonly@127.0.0.1:15433/kite_test")
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            sessions = sessionmaker(bind=conn, join_transaction_mode="create_savepoint")
            uid = str(uuid4())
            owner = f"app:{uid}"
            cutoff = datetime(2021, 6, 7, 10, 15, tzinfo=IST)
            conn.execute(
                text("""
                INSERT INTO strategies(id, owner_id, name, account_scope)
                VALUES (:id,:owner,'Sample',:id)
            """),
                dict(id=uid, owner=owner),
            )
            conn.execute(
                text("""
                INSERT INTO assistant_option_samples(slot,observed_at,payload)
                VALUES (:earlier,:prior,jsonb_build_object('status','ok','spot',123)),
                       (:late,:late,jsonb_build_object('status','ok','spot',789))
            """),
                dict(
                    earlier=cutoff - timedelta(minutes=5),
                    prior=cutoff - timedelta(minutes=1),
                    late=cutoff + timedelta(minutes=5),
                ),
            )
            token = -(uuid4().int % 10**9)
            conn.execute(
                text("""
                INSERT INTO kite_indices(instrument_token,tradingsymbol,exchange)
                VALUES (:token,'NIFTY 50','NSE')
            """),
                dict(token=token),
            )
            conn.execute(
                text("""
                INSERT INTO historical_candles(instrument_token,interval,ts,open,high,low,close,created_at,updated_at)
                VALUES (:token,'5minute',:prior,1,5,1,4,:at,:late),
                       (:token,'5minute',:at,1,5,1,5,:at,:at)
            """),
                dict(
                    token=token,
                    prior=cutoff - timedelta(minutes=5),
                    at=cutoff,
                    late=cutoff + timedelta(minutes=5),
                ),
            )
            now = cutoff + timedelta(hours=4)
            conn.execute(
                text("""
                INSERT INTO assistant_daily_briefs VALUES
                    ('2021-06-04',:at,1,'Positive close',
                    '{"index_change_pct": 0.5,"breadth": {"advancing": {"count": 17,"known": 50}}}')
            """),
                dict(at=cutoff),
            )

            def review(**kwargs):
                return asyncio.run(jr.review(sessions, owner, kwargs, now))

            result = review(mode="paper", as_of="10:15")
            assert "NIFTY 123" in result["summary"] and "789" not in result["summary"]
            for mode in ["paper", "live"]:
                assert review(mode=mode, strategy=uid)["metrics"]["trades"] == 0
            with sessions() as db:
                after = dict(opened_at=now)
                assert jr.divergence_cohort(
                    db, [after, dict(opened_at=cutoff - timedelta(seconds=1))]
                ) == [after]
                assert "unavailable" in jr.prior_candle(
                    db, "NIFTY 50", cutoff, strict=True
                )
                assert "close 4.00" in jr.prior_candle(
                    db, "NIFTY 50", cutoff, strict=False
                )
                assert (
                    jr.decisions(
                        db,
                        owner,
                        jr.JournalQuery(mode="live"),
                        cutoff,
                        now,
                        False,
                        {"option_run_id": uid, "strategy_id": uid},
                    )
                    == []
                )
        finally:
            tx.rollback()
    engine.dispose()


@pytest.mark.skipif(os.getenv("ASSISTANT_TEST_PG") != "1", reason="disposable PG only")
def test_analyst_finds_only_the_owners_setups_by_name_idea_or_id():
    from backend.assistant import strategy_analyst

    engine = create_engine("postgresql://postgres:testonly@127.0.0.1:15433/postgres")
    with engine.connect() as conn:
        conn.execute(
            text("""
            CREATE TEMP TABLE strategy_ideas AS
              SELECT * FROM (VALUES ('i','alice','Trend')) t(id,owner_id,name);
            CREATE TEMP TABLE strategies AS
              SELECT * FROM (VALUES ('a','alice','Morning','i'), ('b','alice','Evening',NULL),
                ('c','bob','Morning',NULL)) t(id,owner_id,name,idea_id);
        """)
        )

        def found(*names):
            rows = strategy_analyst.setups(conn, "alice", list(names))
            return sorted(r["id"] for r in rows)

        assert found("morning") == ["a"] and found("TREND", "b") == ["a", "b"]
        assert found("c") == []
    engine.dispose()


@pytest.mark.skipif(os.getenv("ASSISTANT_TEST_PG") != "1", reason="disposable PG only")
def test_daily_review_counts_once_per_proposal_and_scopes_execution(monkeypatch):
    now = datetime(2026, 12, 21, 16, tzinfo=IST)
    engine = create_engine("postgresql://postgres:testonly@127.0.0.1:15433/postgres")
    with engine.connect() as conn:
        conn.execute(
            text("""
            CREATE TEMP TABLE strategies AS
              SELECT id, id AS name, id AS idea_id, owner_id, 'acc' AS account_scope
              FROM (VALUES ('s','alice'),('other','bob'),('s2','alice')) t(id,owner_id);
            CREATE TEMP TABLE strategy_run_bindings AS
              SELECT id AS strategy_id, owner_id, account_scope AS account_id,
                id||mode AS strategy_run_id, mode AS execution_environment
              FROM strategies CROSS JOIN (VALUES ('paper'),('live')) m(mode);
            CREATE TEMP TABLE strategy_plans AS
              SELECT n proposal_id, CASE WHEN n<>4 THEN n END plan_id,
                CASE WHEN n=4 THEN 'refused' ELSE 'validated' END proposal_status,
                strategy_id, account_id, strategy_run_id, 'job' job_id, :at created_at
              FROM strategy_run_bindings, generate_series(1,11) n
              WHERE strategy_run_id=CASE n WHEN 8 THEN 'slive' WHEN 9 THEN 'otherpaper'
                  WHEN 10 THEN 's2paper' ELSE 'spaper' END;
            CREATE TEMP TABLE strategy_plan_execution_events AS
              SELECT *, CASE WHEN qty=99 THEN :later ELSE :at END created_at, qty filled_quantity
              FROM (VALUES (1,1,'submitted',0),(1,1,'filled',99),(2,1,'partially_filled',2),
                (2,2,'filled',1),(3,1,'partially_filled',1),(3,1,'filled',2),(5,1,'no_op',0),
                (7,1,'rejected',0),(8,1,'filled',2),(9,1,'filled',1),(10,1,'filled',1),
                (11,1,'filled',1),(11,2,'submitted',0))
                e(plan_id,step_no,event,qty);
            CREATE TEMP TABLE hosted_execution_requests AS
              SELECT plan_id, plan_id AS request_id, 's' canonical_strategy_id, 'acc' account_id,
                'alice' owner_id, 'paper' execution_environment, 'spaper' strategy_run_id,
                'job' job_id, status, :at updated_at
              FROM (VALUES (1,'executed'), (6,'refused'), (6,'refused')) t(plan_id,status);
        """),
            dict(at=now - timedelta(hours=1), later=now + timedelta(minutes=1)),
        )
        monkeypatch.setattr(jr, "load_trades", lambda *a, **kw: ([], []))
        monkeypatch.setattr(jr, "decisions", lambda *a, **kw: [])

        def review(mode):
            return jr.build(
                conn, "alice", jr.JournalQuery(mode=mode, strategy="s"), now
            )

        paper = review("paper")
        rows = paper["card"]["rows"]
        assert rows[0]["value"] == "8 total · 3 with fill evidence · 1 no-op"
        assert (
            rows[1]["value"]
            == "2 missing fill evidence · 1 partial · 3 refused or failed"
        )
        assert rows[1]["value"] in paper["summary"]
        live = review("live")
        assert (
            live["card"]["rows"][0]["value"]
            == "1 total · 1 with fill evidence · 0 no-op"
        )
        assert "Review proposals" not in live["summary"]
    engine.dispose()

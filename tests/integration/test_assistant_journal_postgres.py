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

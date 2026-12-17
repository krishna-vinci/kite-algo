from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, text
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import sessionmaker

from backend.strategies.daily_loss import account_day_pnl_inr


def _factory_with_reconciled_at(reconciled_at: str):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _attach_public(dbapi_connection, _connection_record):
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS public")

    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE public.account_positions (
                    account_id TEXT NOT NULL,
                    instrument_token INTEGER NOT NULL,
                    product TEXT NOT NULL,
                    realized_pnl NUMERIC NOT NULL,
                    last_price NUMERIC,
                    average_price NUMERIC,
                    net_quantity INTEGER NOT NULL,
                    m2m NUMERIC,
                    last_reconciled_at TIMESTAMPTZ,
                    PRIMARY KEY (account_id, instrument_token, product)
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO public.account_positions (
                    account_id, instrument_token, product, realized_pnl,
                    last_price, average_price, net_quantity, m2m, last_reconciled_at
                ) VALUES ('kite:A', 1, 'NRML', -100, NULL, NULL, 0, -100, :reconciled_at)
                """
            ),
            {"reconciled_at": reconciled_at},
        )
    return sessionmaker(bind=engine), engine


def test_account_day_pnl_requires_current_session_reconciliation():
    now = datetime(2026, 9, 17, 4, 0, tzinfo=timezone.utc)  # 09:30 IST
    fresh_factory, fresh_engine = _factory_with_reconciled_at(
        (now - timedelta(seconds=30)).isoformat()
    )
    stale_factory, stale_engine = _factory_with_reconciled_at(
        (now - timedelta(days=1)).isoformat()
    )

    try:
        assert (
            account_day_pnl_inr(
                account_id="kite:A",
                session_factory=fresh_factory,
                now=now,
            )
            == -100.0
        )
        assert (
            account_day_pnl_inr(
                account_id="kite:A",
                session_factory=stale_factory,
                now=now,
            )
            is None
        )
    finally:
        fresh_engine.dispose()
        stale_engine.dispose()


def _add_row(engine, token, *, realized, last, average, qty, m2m, reconciled_at):
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO public.account_positions (
                    account_id, instrument_token, product, realized_pnl,
                    last_price, average_price, net_quantity, m2m, last_reconciled_at
                ) VALUES ('kite:A', :token, 'NRML', :realized, :last, :average, :qty, :m2m, :at)
                """
            ),
            {"token": token, "realized": realized, "last": last, "average": average,
             "qty": qty, "m2m": m2m, "at": reconciled_at},
        )


def test_a_carried_position_counts_only_todays_move():
    """Bought at 100, closed yesterday at 110, now 105 x 100: today is -500, not +500."""
    now = datetime(2026, 9, 17, 4, 0, tzinfo=timezone.utc)
    stamp = (now - timedelta(seconds=30)).isoformat()
    factory, engine = _factory_with_reconciled_at(stamp)
    try:
        _add_row(engine, 2, realized=0, last=105, average=100, qty=100, m2m=-500, reconciled_at=stamp)
        assert account_day_pnl_inr(account_id="kite:A", session_factory=factory, now=now) == -600.0
    finally:
        engine.dispose()


def test_identical_positions_on_different_instruments_both_count():
    now = datetime(2026, 9, 17, 4, 0, tzinfo=timezone.utc)
    stamp = (now - timedelta(seconds=30)).isoformat()
    factory, engine = _factory_with_reconciled_at(stamp)
    try:
        for token in (2, 3):
            _add_row(engine, token, realized=0, last=50, average=60, qty=10, m2m=-100, reconciled_at=stamp)
        # -100 (seed row) + -100 + -100: two economically identical rows never collapse.
        assert account_day_pnl_inr(account_id="kite:A", session_factory=factory, now=now) == -300.0
    finally:
        engine.dispose()


def test_a_row_without_broker_m2m_is_unreadable():
    now = datetime(2026, 9, 17, 4, 0, tzinfo=timezone.utc)
    stamp = (now - timedelta(seconds=30)).isoformat()
    factory, engine = _factory_with_reconciled_at(stamp)
    try:
        _add_row(engine, 2, realized=0, last=50, average=60, qty=10, m2m=None, reconciled_at=stamp)
        assert account_day_pnl_inr(account_id="kite:A", session_factory=factory, now=now) is None
    finally:
        engine.dispose()


def test_one_fresh_position_does_not_validate_stale_future_or_nonfinite_rows():
    now = datetime(2026, 9, 17, 4, 0, tzinfo=timezone.utc)
    factory, engine = _factory_with_reconciled_at(now.isoformat())
    try:
        _add_row(engine, 2, realized=0, last=50, average=60, qty=10, m2m=1000, reconciled_at=now.isoformat())
        for delta, value in [(-180, 1000), (10, 1000), (0, "NaN")]:
            with engine.begin() as db:
                db.execute(text("""
                    UPDATE public.account_positions SET last_reconciled_at=:at, m2m=:value
                    WHERE instrument_token=2
                """), {"at": (now + timedelta(seconds=delta)).isoformat(), "value": value})
            assert account_day_pnl_inr(account_id="kite:A", session_factory=factory, now=now) is None
    finally:
        engine.dispose()


def test_exact_aggregate_threshold_across_two_positions():
    from backend.strategies.daily_loss import AccountLossPolicy

    now = datetime(2026, 9, 17, 4, 0, tzinfo=timezone.utc)
    factory, engine = _factory_with_reconciled_at(now.isoformat())
    try:
        with engine.begin() as db:
            db.execute(text("UPDATE public.account_positions SET m2m=-0.10"))
        _add_row(engine, 2, realized=0, last=50, average=60, qty=10, m2m=-0.70, reconciled_at=now.isoformat())
        pnl = account_day_pnl_inr(account_id="kite:A", session_factory=factory, now=now)
        assert pnl == -0.80
        for mode, effect in (("automatic", "block_increases"), ("alert_only", "notify"), ("disabled", "none")):
            policy = AccountLossPolicy(mode, None if mode == "disabled" else 0.80)
            assert policy.risk_view(pnl)["effect"] == effect
            assert policy.risk_view(None)["effect"] == effect
    finally:
        engine.dispose()

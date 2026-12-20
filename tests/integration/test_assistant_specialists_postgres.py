from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.assistant import specialists
from backend.platform import owner_views
from tests.integration.test_assistant_history_postgres import db as db

NOW = datetime(2026, 1, 6, 12, tzinfo=timezone.utc)


def test_company_matches_close_and_revision_known_at_requested_time(db):
    db.execute(
        text("""
        CREATE TABLE instrument_catalog_published_v AS SELECT 1 broker_token,
            'kite' broker,'NSE' exchange,'S1' tradingsymbol,'EQ' instrument_type,'active' lifecycle_status;
        INSERT INTO assistant_earnings_history
            SELECT 'S1',d,d,'2025-09-30',NULL,n,10,'https://www.screener.in/company/S1/'
            FROM (VALUES ('2026-01-04'::timestamptz,40), ('2026-01-05',50), ('2026-01-07',12345)) a(d,n)
    """)
    )
    factory = sessionmaker(
        bind=db.connection(), join_transaction_mode="create_savepoint"
    )
    symbols, rows, warnings = specialists._company(factory, "S1", NOW)
    assert symbols == ["S1"] and len(warnings) == 1
    values = {r["label"]: r["value"] for r in rows}
    assert "50.00" in values["Net profit · 2025-09-30"]
    assert "40.00" in values["Observed revision"]
    assert "100.00" in values["NSE close · 2026-01-06"]
    assert "12,345" not in str(rows)


def test_exposure_is_owner_account_environment_scoped_and_uses_cached_holdings(
    db, monkeypatch
):
    monkeypatch.setenv("APP_ADMIN_USERNAME", "me")
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:DEMO")
    cache = owner_views.PortfolioCache()
    monkeypatch.setattr(owner_views, "portfolio_cache", cache)
    cached = cache.read(
        "kite:DEMO",
        lambda: dict(
            as_of=NOW.isoformat(),
            stale=False,
            holdings=[dict(symbol="INFY", exchange="NSE", quantity=3)],
        ),
    )
    factory = sessionmaker(
        bind=db.connection(), join_transaction_mode="create_savepoint"
    )
    db.execute(text("CREATE TABLE kite_sessions(session_id text,broker_user_id text)"))
    assert not specialists._exposure(factory, "app:me", NOW)[0]  # No inferred session.
    db.execute(
        text("""
        INSERT INTO kite_sessions VALUES('system','DEMO');
        CREATE TABLE strategies(id text, owner_id text, account_scope text, name text);
        INSERT INTO strategies VALUES ('A','app:me','kite:DEMO','my setup'),('B','app:other','kite:DEMO','foreign'),('C','app:me','kite:OTHER','wrong account');
        CREATE TABLE strategy_position_projection AS SELECT id strategy_id,account_scope account_id,
            'NFO' exchange,'TCSOPT' tradingsymbol,1 net_quantity,'NRML' product,
            '2026-01-05'::timestamptz updated_at, 'canonical' identity_kind,NULL::text unresolved_reason,
            'live' execution_environment,1 instrument_token,gen_random_uuid() canonical_instrument_id
            FROM strategies;
        INSERT INTO strategy_position_projection SELECT 'A','kite:DEMO','NSE','PAPER',1,'CNC','2026-01-05','canonical',NULL,'paper',4,gen_random_uuid();
        CREATE TABLE instrument_catalog_published_v AS SELECT canonical_instrument_id instrument_id,
            'kite' broker,1 broker_token,exchange,tradingsymbol,'active' lifecycle_status,'TCS' underlying
            FROM strategy_position_projection;
        CREATE TABLE strategy_run_bindings AS SELECT 'r' strategy_run_id, 'A' strategy_id, 'app:me' owner_id,
            'kite:DEMO' account_id,'live' execution_environment,'2026-01-05'::timestamptz bound_at;
        CREATE TABLE algo_worker_runs AS SELECT 'r' strategy_run_id,'kite:DEMO' account_scope,'live' execution_mode,'open' status;
    """)
    )
    symbols, rows, _ = specialists._exposure(factory, "app:me", NOW)
    assert symbols == ["INFY", "TCS"]
    assert (
        "latest open setup run r" in str(rows)
        and "foreign" not in str(rows)
        and "wrong account" not in str(rows)
    )
    cached["stale"] = True
    assert specialists._exposure(factory, "app:me", NOW)[0] == ["TCS"]
    assert not specialists._exposure(factory, "app:other", NOW)[0]
    monkeypatch.delenv("HOSTED_STRATEGY_ACCOUNT_SCOPES")
    assert not specialists._exposure(factory, "app:me", NOW)[0]

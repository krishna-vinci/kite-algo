"""Durable research lifecycle and lease races on the isolated assistant test schema."""

import asyncio
from datetime import datetime, time, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

import backend.assistant
from backend.app.auth import AppUser, require_app_user
from backend.assistant import router, store, workflow_routes, workflows
from backend.market.market_hours import IST
from tests.integration.test_assistant_postgres import sessions  # noqa: F401

RULE = dict(kind="divergence", schedule="interval", minutes=5, consecutive=2)
START = datetime(2026, 12, 21, 9, 16, tzinfo=IST)
OWNER = "app:alice"


@pytest.fixture
def database(sessions, monkeypatch):  # noqa: F811
    migration = import_module("backend.alembic.versions.20261220_research_rules")
    with sessions.begin() as db:
        with Operations.context(MigrationContext.configure(db.connection())):
            migration.upgrade()
            migration.downgrade()
            migration.upgrade()
    monkeypatch.setattr(
        workflows, "verified_session_window", lambda *_: (time(9, 15), time(15, 30))
    )
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    monkeypatch.setenv("KITE_ASSISTANT_WATCHES", "1")
    return sessions


def test_confirm_edit_clone_preview_and_owner_fences(database, monkeypatch):
    app = FastAPI()
    app.include_router(workflow_routes.build_router(router.watch_owner, router.factory))
    app.dependency_overrides[router.factory] = lambda: database
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    monkeypatch.setattr(store, "now", lambda: START)
    recipes = SimpleNamespace(
        preview=AsyncMock(return_value={"recipe": RULE, "sample": {}}),
        evaluate=AsyncMock(return_value={"summary": "Here"}),
    )
    monkeypatch.setattr(backend.assistant, "recipes", recipes, raising=False)
    client = TestClient(app, headers={"X-Kite-Assistant": "1"})
    url = "/workflows"
    assert (
        client.post(
            url + "/preview", json={}, headers={"sec-fetch-site": "cross-site"}
        ).status_code
        == 403
    )
    draft = client.post(url + "/preview", json={"recipe": RULE}).json()
    confirmation = {"preview_id": draft["preview_id"]}
    assert client.get(url).json() == {"workflows": [], "notices": []}
    assert (
        client.post(url + "/confirm", json={**confirmation, "recipe": RULE}).status_code
        == 422
    )
    app.dependency_overrides[require_app_user] = lambda: AppUser("other")
    assert client.post(url + "/confirm", json=confirmation).status_code == 409
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    created = client.post(url + "/confirm", json=confirmation).json()
    assert created["recipe"] == RULE and created["version"] == 1
    assert client.post(url + "/confirm", json=confirmation).status_code == 409
    rule = url + "/" + created["id"]
    edit = client.post(
        url + "/preview", json=dict(recipe=RULE, workflow_id=created["id"], version=1)
    ).json()
    assert client.post(rule + "/run", json={"version": 1}).json() == {
        "result": {"summary": "Here"}
    }
    clone = client.post(rule + "/clone", json={"version": 1}).json()
    assert clone["recipe"] == RULE and clone["preview_id"] != draft["preview_id"]
    assert len(client.get(url).json()["workflows"]) == 1
    assert client.post(rule + "/pause", json={"version": 1}).status_code == 200
    assert (
        client.post(
            url + "/confirm", json={"preview_id": edit["preview_id"]}
        ).status_code
        == 409
    )
    assert client.post(rule + "/resume", json={"version": 1}).status_code == 409
    assert client.post(rule + "/resume", json={"version": 2}).status_code == 200
    assert client.post(rule + "/archive", json={"version": 3}).status_code == 200
    assert client.get(url).json()["workflows"] == []
    monkeypatch.setattr(store, "now", lambda: START + timedelta(minutes=11))
    assert (
        client.post(
            url + "/confirm", json={"preview_id": clone["preview_id"]}
        ).status_code
        == 409
    )
    monkeypatch.delenv("KITE_ASSISTANT_WATCHES")
    assert client.get(url).status_code == 404


def activate(database, recipe):
    draft = workflows.preview(database, OWNER, recipe, START)
    return workflows.confirm(database, OWNER, draft["preview_id"], START)


def test_two_claims_expired_lease_stale_result_and_pause(database):
    workflow = activate(database, RULE)
    due = workflow["next_run"]
    first = workflows.claim(database, due)
    assert first and workflows.claim(database, due) is None
    now = due + timedelta(minutes=2)
    reclaimed = workflows.claim(database, now)
    assert reclaimed and reclaimed["lease_until"] != first["lease_until"]
    positive = {"summary": "Matched", "matched": True}
    workflows.record(database, first, due, positive, now)
    workflows.record(database, reclaimed, due, positive, now)
    workflows.record(database, reclaimed, due, positive, now)
    with database() as db:
        assert db.scalar(text("SELECT count(*) FROM assistant_workflow_runs")) == 1
    now = due + timedelta(minutes=5)
    late = workflows.claim(database, now)
    workflows.action(database, OWNER, workflow["id"], 1, "pause", now)
    workflows.record(database, late, now, positive, now)
    assert not workflows.listing(database, OWNER)["notices"]
    assert not workflows.claim(database, now + timedelta(hours=1))


def test_missing_observations_break_streak_and_only_fresh_clear_rearms(
    database, monkeypatch
):
    due = activate(database, RULE)["next_run"]
    evaluate = AsyncMock()
    monkeypatch.setattr(
        backend.assistant, "recipes", SimpleNamespace(evaluate=evaluate), raising=False
    )
    for offset, matched, expected in (
        (0, True, 0),
        (10, True, 0),
        (15, None, 0),
        (20, True, 0),
        (25, True, 1),
        (30, True, 1),
        (35, None, 1),
        (40, True, 1),
        (45, True, 1),
        (50, False, 1),
        (55, True, 1),
        (60, True, 2),
    ):
        now = due + timedelta(minutes=offset)
        monkeypatch.setattr(store, "now", lambda: now)
        evaluate.return_value = dict(summary=f"Observation {offset}", matched=matched)
        assert asyncio.run(workflows.run_once(database))
        assert not asyncio.run(workflows.run_once(database))
        data = workflows.listing(database, OWNER)
        assert len(data["notices"]) == expected
        if offset == 10:
            assert "Missed checks" in data["workflows"][0]["last_status"]
    run_id = data["notices"][-1]["id"]
    assert not workflows.result(database, "app:bob", run_id)
    assert (
        workflows.result(database, OWNER, run_id)["result"]["summary"]
        == "Observation 25"
    )


def test_report_recovers_latest_day_only_and_version_snapshot_survives_edit(database):
    rule = dict(kind="brief", schedule="close")
    saved = activate(database, rule)
    now = START.replace(day=23, hour=19)
    job = workflows.claim(database, now)
    slot = workflows.latest(rule, job["next_run"], now)
    workflows.record(database, job, slot, {"summary": "Wednesday"}, now)
    assert not workflows.claim(database, now)
    (notice,) = workflows.listing(database, OWNER)["notices"]
    assert notice["logical_at"] == now.replace(hour=15, minute=45)
    draft = workflows.preview(database, OWNER, RULE, now, saved["id"], 1)
    assert workflows.confirm(database, OWNER, draft["preview_id"], now)["version"] == 2
    assert workflows.result(database, OWNER, notice["id"])["recipe"] == rule


def test_report_outage_retries_same_useful_slot_only_once(database, monkeypatch):
    due = activate(database, dict(kind="brief", schedule="close"))["next_run"]
    evaluate = AsyncMock(side_effect=[TimeoutError(), {"summary": "Recovered"}])
    monkeypatch.setattr(
        backend.assistant, "recipes", SimpleNamespace(evaluate=evaluate), raising=False
    )
    monkeypatch.setattr(store, "now", lambda: due)
    assert asyncio.run(workflows.run_once(database))
    assert not asyncio.run(workflows.run_once(database))
    assert workflows.listing(database, OWNER)["notices"] == []
    monkeypatch.setattr(store, "now", lambda: due + timedelta(minutes=1))
    assert asyncio.run(workflows.run_once(database))
    (notice,) = workflows.listing(database, OWNER)["notices"]
    assert notice["logical_at"] == due and notice["summary"] == "Recovered"


def test_question_to_saved_morning_brief_and_friday_screen(database, monkeypatch):
    """Use the real calendar loader, checklist, chat API, preview and delivery."""
    from uuid import uuid4
    from backend.assistant import briefs, recipes
    from backend.market.envelope import MarketResult

    with database.begin() as db:
        with Operations.context(MigrationContext.configure(db.connection())):
            for name in ("market_history", "daily_briefs"):
                import_module("backend.alembic.versions.20261220_" + name).upgrade()
        db.execute(
            text("""
            CREATE TABLE exchange_calendar_source_documents AS SELECT 'NSE' exchange,
              'CM' segment, 1 calendar_version, '2026-01-01'::timestamptz imported_at;
            CREATE TABLE exchange_calendar_sessions AS SELECT 'NSE' exchange,'CM' segment,
              1 calendar_version,d::date session_date,TRUE verified,
              CASE WHEN extract(isodow FROM d)<6 THEN time '09:15' END opens_at,
              CASE WHEN extract(isodow FROM d)<6 THEN time '15:30' END closes_at
              FROM generate_series('2026-08-01'::date,'2026-12-21','1 day') d;
            CREATE TABLE kite_indices AS SELECT 100 instrument_token, 'NSE' exchange,
              'NIFTY 50' tradingsymbol, now() last_updated;
            CREATE TABLE historical_candles AS SELECT n instrument_token,
              session_date::timestamp AT TIME ZONE 'Asia/Kolkata' ts, 'day' interval,
              (session_date+time '16:00') AT TIME ZONE 'Asia/Kolkata' updated_at,
              99 open, 300 high, 98 low, 100+(session_date-'2026-08-01'::date) AS close
              FROM generate_series(1,100) n,exchange_calendar_sessions
              WHERE opens_at IS NOT NULL;
            INSERT INTO assistant_nifty_history
              SELECT session_date::timestamp AT TIME ZONE 'Asia/Kolkata',
                jsonb_agg(jsonb_build_object('symbol','S'||n,'token',n,'sector','Finance',
                  'factor',1,'factor_date','2026-08-01','factor_source','manual_confirmed',
                  'confirmed_at',session_date::timestamp AT TIME ZONE 'Asia/Kolkata',
                  'bank_confirmed_at',session_date::timestamp AT TIME ZONE 'Asia/Kolkata',
                  'in_bank',n<=3))
              FROM exchange_calendar_sessions,generate_series(1,50) n
              WHERE opens_at IS NOT NULL GROUP BY session_date;
            INSERT INTO assistant_earnings_history(symbol,confirmed_at,observed_at,profit,source_url)
              SELECT 'S'||n,d,d,10,'test' FROM generate_series(1,50) n,
              generate_series('2026-12-17'::timestamptz,'2026-12-21','1 day') d;
        """)
        )
    friday = datetime(2026, 12, 18, 16, tzinfo=IST)
    briefs.capture_close(database, friday)
    briefs.capture_close(database, friday + timedelta(minutes=1))
    assert len(briefs.recent(database)) == 1
    now = datetime(2026, 12, 21, 8, 55, tzinfo=IST)
    monkeypatch.setattr(store, "now", lambda: now)
    monkeypatch.setattr(
        briefs.calendar,
        "get_calendar",
        AsyncMock(return_value=MarketResult([], "test", now.isoformat())),
    )
    monkeypatch.setattr(
        briefs.newsy, "member_headlines", AsyncMock(side_effect=TimeoutError)
    )
    monkeypatch.setattr(router, "get_market_deps", lambda: object())
    monkeypatch.setattr(recipes, "get_market_deps", lambda: object())
    app = FastAPI()
    app.include_router(router.router)
    app.dependency_overrides[router.factory] = lambda: database
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    client = TestClient(app, headers={"X-Kite-Assistant": "1"})
    root = "/api/assistant"
    url = root + "/workflows"

    def ask(question):
        return client.post(
            root + "/turn",
            json=dict(
                scope="NIFTY",
                text=question,
                message_id=str(uuid4()),
                thread_id=str(uuid4()),
            ),
        ).json()

    direct = ask("NIFTY 50 brief")
    assert direct["report"]["breadth"]["qualified"]["count"] == 50
    assert "Newsy unavailable." in direct["card"]["warnings"]
    assert direct["report"]["attribution"]["50"]["status"] == "complete"
    suggested = ask("NIFTY 50 report every morning")
    preview = client.post(
        url + "/preview", json={"text": suggested["workflow_request"]}
    ).json()
    assert client.get(url).json()["workflows"] == []
    assert preview["sample"]["report"] == direct["report"]
    assert (
        client.post(
            url + "/confirm", json={"preview_id": preview["preview_id"]}
        ).status_code
        == 200
    )
    now = now.replace(hour=9, minute=0)
    assert asyncio.run(workflows.run_once(database))
    assert not asyncio.run(workflows.run_once(database))
    [notice] = client.get(url).json()["notices"]
    run = client.get(url + "/runs/" + notice["id"]).json()
    assert run["result"]["report"]["members"] == direct["report"]["members"]
    bank = client.post(
        url + "/preview",
        json={
            "text": "Every Friday after close rank profitable NIFTY bank members with rising EMA20 by distance from 60-session low"
        },
    ).json()
    assert bank["historical_matches"] == 1
    assert len(bank["sample"]["report"]["members"]) == 3
    app.dependency_overrides[require_app_user] = lambda: AppUser("bob")
    assert client.get(url + "/runs/" + notice["id"]).status_code == 404


def test_hourly_question_refine_save_promote_and_revise(database, monkeypatch):
    """Real turn storage, validation, confirmation and scheduled result against minute data."""
    from uuid import uuid4
    from backend.assistant import intraday, pi

    app = FastAPI()
    app.include_router(router.router)
    app.dependency_overrides[router.factory] = lambda: database
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    monkeypatch.setattr(router, "get_market_deps", lambda: object())
    monkeypatch.setattr(
        pi, "request", AsyncMock(side_effect=AssertionError("must stay local"))
    )
    prices = {s: {m: 90.0 for m in range(1, 201)} for s in ["A", "B", "C", "NIFTY 50"]}
    prices["A"][120], prices["A"][180] = 99, 100
    prices["B"][180], prices["C"][180] = 105, 89
    data = dict(
        opens=START - timedelta(minutes=1),
        closes=START + timedelta(hours=6),
        members=[dict(symbol=s, sector="IT", weight_pct=None) for s in "ABC"],
        previous={"A": 105, "B": 100, "C": 100},
        prices=prices,
    )
    monkeypatch.setattr(intraday, "_load", lambda *_: data)
    now = START + timedelta(minutes=179)
    monkeypatch.setattr(store, "now", lambda: now)
    thread = str(uuid4())
    api = "/api/assistant"
    client = TestClient(app, headers={"X-Kite-Assistant": "1"})

    def ask(question, tid=thread):
        # History is ordered by request time, with random UUIDs only as a tie-breaker.
        nonlocal now
        now += timedelta(microseconds=1)
        reply = client.post(
            api + "/turn",
            json=dict(
                text=question, thread_id=tid, message_id=str(uuid4()), scope="NIFTY"
            ),
        )
        assert reply.status_code == 200, reply.text
        return reply.json()

    unsupported = ask("Nifty 50 stocks with EMA 8 and SMA 16", str(uuid4()))
    assert unsupported["analysis_gap"] and "recipe" not in unsupported
    first = ask("In last one hour how much stocks gained in nifty 50?")
    assert first["recipe"]["windows"] == [60]
    assert [r["symbol"] for r in first["cohort"]] == ["B", "A"]
    assert first["cohort"][1]["return_pct"] == pytest.approx(100 / 99)
    assert first["cohort"][1]["day_pct"] == pytest.approx(-500 / 105)
    prices["A"][180] = 110
    follow = "Which of those are still down today?"
    assert "cohort" not in ask(follow, str(uuid4()))
    second = ask(follow)
    assert [r["symbol"] for r in second["cohort"]] == ["A"]
    assert second["card"]["as_of"] == first["card"]["as_of"]
    changed = ask("Make that 30 minutes")
    assert (
        changed["recipe"]["windows"] == [30]
        and changed["recipe"]["direction"] == "gainers"
    )
    assert second["recipe"]["filters"] == ["day_down"] and "filters" not in changed["recipe"]
    # Save the exact follow-up rule. A fresh set of prices must change the matches.
    draft = dict(second["recipe"], windows=[30], schedule="interval", retention=7, title="")
    url = api + "/workflows"
    preview = client.post(url + "/preview", json=dict(recipe=draft)).json()
    assert "sample" in preview and not client.get(url).json()["workflows"]
    confirm = dict(preview_id=preview["preview_id"])
    saved = client.post(url + "/confirm", json=confirm).json()
    assert client.post(url + "/confirm", json=confirm).status_code == 409
    prices["B"][185], prices["A"][185] = 95, 110
    now += timedelta(minutes=5)
    assert asyncio.run(workflows.run_once(database))
    listing = client.get(url).json()
    assert not listing["notices"]
    rule = listing["workflows"][0]
    assert len(rule["history"]) == 1
    run = rule["history"][0]["id"]
    path = url + "/" + saved["id"]
    assert client.post(path + "/promote", json={"version": 1}).status_code == 200
    promoted = client.get(url).json()["workflows"][0]
    assert (
        promoted["recipe"]["placement"] == "mine"
        and promoted["next_run"] == rule["next_run"]
    )
    edit = client.post(
        url + "/preview",
        json=dict(
            recipe=dict(promoted["recipe"], windows=[15], retention=0),
            workflow_id=saved["id"],
            version=2,
        ),
    ).json()
    updated = client.post(
        url + "/confirm", json=dict(preview_id=edit["preview_id"])
    ).json()
    assert updated["version"] == 3
    now += timedelta(minutes=5)
    assert asyncio.run(workflows.run_once(database))
    assert len(client.get(url).json()["workflows"][0]["history"]) == 1
    snapshot = client.get(url + "/runs/" + run).json()
    assert snapshot["recipe"]["windows"] == [30]
    assert snapshot["recipe"]["filters"] == ["day_down"]
    assert [row[0] for row in snapshot["result"]["card"]["table"]["rows"]] == ["B"]
    app.dependency_overrides[require_app_user] = lambda: AppUser("bob")
    assert client.get(url + "/runs/" + run).status_code == 404
    workflows.expire_snapshots(database, now + timedelta(days=8))
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    assert client.get(url + "/runs/" + run).status_code == 404

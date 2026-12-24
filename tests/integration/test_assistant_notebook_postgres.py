"""Notebook HTTP boundaries and scheduler against a disposable PostgreSQL schema."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from importlib import import_module
import json
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.app.auth import AppUser, require_app_user
from backend.assistant import notebook_reviews, router, store, workflows
from backend.market.market_hours import IST
from tests.integration.test_assistant_workflows_postgres import database, sessions  # noqa: F401

ROOT = "/api/assistant/notebook"
DAY = "2026-12-24"
NOW = datetime(2026, 12, 24, 10, 0, tzinfo=IST)
OWNER = "app:alice"


def body(**extra):
    return dict(request_id=str(uuid4()), **extra)


@pytest.fixture
def client(database, monkeypatch):  # noqa: F811
    migration = import_module("backend.alembic.versions.20261224_assistant_notebook")
    with database.begin() as db:
        with Operations.context(MigrationContext.configure(db.connection())):
            migration.upgrade()
            migration.downgrade()
            migration.upgrade()
    app = FastAPI()
    app.include_router(router.router)
    app.dependency_overrides[router.factory] = lambda: database
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    monkeypatch.setattr(store, "now", lambda: NOW)
    monkeypatch.setattr(
        notebook_reviews,
        "sessions",
        lambda db, start, end: [
            (
                start + timedelta(days=i),
                "HOLIDAY" if i == 1 else "REGULAR",
                time(15, 30),
            )
            for i in range((end - start).days + 1)
        ],
    )
    with TestClient(app, headers={"X-Kite-Assistant": "1"}) as c:
        yield c


def test_snapshots_retries_owner_and_concurrent_edits(database, client):  # noqa: F811
    mid = str(uuid4())
    turn = dict(
        message_id=mid,
        thread_id=str(uuid4()),
        skill="analysis",
        scope="INFY",
        created_at=NOW.isoformat(),
        text="What moved?",
        answer="Six rose.",
        card=dict(rows=[], source="synthetic", warnings=["partial"]),
    )
    with database.begin() as db:
        db.execute(
            text("""INSERT INTO assistant_turns(owner,id,thread_id,payload,created_at)
        VALUES(:owner,:id,:thread,CAST(:turn AS jsonb),:now)"""),
            dict(
                owner=OWNER,
                id=mid,
                thread=turn["thread_id"],
                turn=json.dumps(turn),
                now=NOW,
            ),
        )
    payload = body(message_id=mid, title="Morning", day=DAY, body="Local view")
    assert (
        client.post(
            ROOT, json=payload, headers={"sec-fetch-site": "cross-site"}
        ).status_code
        == 403
    )
    client.app.dependency_overrides[require_app_user] = lambda: AppUser("bob")
    assert client.post(ROOT, json=payload).status_code == 404
    client.app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    note = client.post(ROOT, json=payload).json()
    assert note["snapshots"] == [turn]
    for title in ("Midday", "Close"):
        assert client.post(ROOT, json=body(title=title, day=DAY)).status_code == 200
    assert len(client.get(ROOT + "?day=" + DAY).json()["items"]) == 3
    assert len(client.get(ROOT + "?q=infy").json()["items"]) == 1
    store.clear(database, OWNER)
    assert client.post(ROOT, json=payload).json() == note
    path = ROOT + "/" + note["id"]

    def edit(title):
        return client.post(path, json=body(version=1, title=title)).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(edit, ["New", "Other"])) == [200, 409]
    assert client.get(path).json()["snapshots"] == [turn]
    client.app.dependency_overrides[require_app_user] = lambda: AppUser("bob")
    assert not client.get(ROOT).json()["items"]
    assert client.get(path).status_code == 404
    assert client.post(path, json=body(version=2, title="Other")).status_code == 404


def test_reviews_link_versions_holidays_and_manual_scores(
    client,
    database,  # noqa: F811
    monkeypatch,
):  # noqa: F811
    from backend.journaling import strategy_journal

    trade = str(uuid4())
    with database.begin() as db:
        db.execute(
            text("""CREATE TABLE hosted_strategy_versions(id text,strategy_id text,version int);
        CREATE TABLE strategy_jobs(owner_id text,version_id text,strategy_id text,run_id text,execution_mode text);
        INSERT INTO hosted_strategy_versions VALUES ('v','s',7);
        INSERT INTO strategy_jobs VALUES ('app:alice','v','s','r','paper');""")
        )

    def load(db, *, owner, environment, **kwargs):
        assert owner == OWNER and kwargs["include_worker_ids"]
        return (
            [
                dict(
                    id=trade,
                    strategy_id="s",
                    strategy_name="Example",
                    _worker_ids=["r"],
                    status="closed",
                    closed_at=NOW,
                    pnl={"net": 12},
                )
            ]
            if environment == "paper"
            else []
        ), []

    monkeypatch.setattr(strategy_journal, "load_trades", load)
    note = client.post(
        ROOT, json=body(day="2026-12-22", title="Holiday observation")
    ).json()
    path = ROOT + "/" + note["id"]
    outcome = dict(
        mode="live", trade_id=trade, met=True, definition="Close within 0.5%"
    )
    assert client.post(path, json=body(version=1, outcome=outcome)).status_code == 404
    outcome["mode"] = "paper"
    assert (
        client.post(
            path, json=body(version=1, outcome=dict(outcome, definition="Maybe"))
        ).status_code
        == 422
    )
    linked = client.post(path, json=body(version=1, outcome=outcome)).json()
    assert linked["outcomes"][0]["setup_version"] == "7"

    def weekly():
        return client.post(ROOT + "/review", json=body(period="week", day=DAY)).json()

    review = weekly()
    assert (
        "0/3 verified" in review["body"]
        and "1/1" in review["body"]
        and "12.00" in review["body"]
    )
    assert (
        "partial" in review["title"] and review["version"] == weekly()["version"] == 1
    )
    assert (
        client.post(
            path, json=body(version=2, outcome=dict(outcome, met=False))
        ).status_code
        == 200
    )
    assert client.get(ROOT + "/" + review["id"]).json()["links"][0]["stale"]
    updated = weekly()
    assert (
        updated["version"] == 2
        and "0/1" in updated["body"]
        and "24.00" not in updated["body"]
    )
    for period in ("day", "month", "year"):
        result = client.post(
            ROOT + "/review", json=body(period=period, day="2026-12-22")
        ).json()
        assert [link["id"] for link in result["links"]] == [note["id"]]


def test_notebook_template_is_local_and_scheduler_is_idempotent(
    client,
    database,  # noqa: F811
    monkeypatch,
):  # noqa: F811
    base = ROOT + "-templates"
    recipe = dict(kind="notebook", title="Day", sections=["day"], schedule="manual")

    def preview(**fields):
        return client.post(base + "/preview", json=dict(recipe=recipe, **fields))

    def confirm(p):
        return client.post(
            base + "/confirm", json=dict(preview_id=p.json()["preview_id"])
        ).json()

    wf = confirm(preview())
    run = base + "/" + wf["id"] + "/run"
    req = body(version=1)
    first = client.post(run, json=req)
    assert first.status_code == 200, first.text
    assert first.json() == client.post(run, json=req).json()
    recipe["schedule"] = "close"
    assert preview().status_code == 422
    wf = confirm(preview(workflow_id=wf["id"], version=1))
    for action in ("pause", "resume"):
        assert (
            client.post(
                f"/api/assistant/workflows/{wf['id']}/{action}",
                json=dict(version=wf["version"]),
            ).status_code
            == 200
        )
        wf = client.get(base).json()["items"][0]
    monkeypatch.setattr(store, "now", lambda: NOW.replace(hour=16))
    assert asyncio.run(workflows.run_once(database))
    assert not asyncio.run(workflows.run_once(database))
    assert len(client.get(ROOT).json()["items"]) == 1
    with database() as db:
        row = db.execute(
            text("SELECT notice,result FROM assistant_workflow_runs")
        ).one()
        assert not row.notice and row.result["note_id"] == first.json()["id"]
    for schedule in ("monthly", "yearly"):
        due = workflows.next_run(dict(recipe, schedule=schedule), NOW)
        assert due.date().isoformat() == "2026-12-31"
        assert workflows.next_run(dict(recipe, schedule=schedule), due).year == 2027


def test_suggestions_send_only_the_instruction(client, monkeypatch):
    seen = []

    async def infer(kind, **args):
        seen.append((kind, args))
        return dict(sections=["orders"], schedule="close", gaps=[])

    monkeypatch.setattr(router.pi, "request", infer)
    assert (
        client.post(
            ROOT, json=body(day=DAY, title="Private note", body="Private")
        ).status_code
        == 200
    )
    suggestion = client.post(
        ROOT + "-templates/suggest", json={"instruction": "Breadth"}
    ).json()
    assert suggestion["recipe"]["sections"] == ["breadth"]
    private = client.post(
        ROOT + "-templates/suggest", json={"instruction": "Monthly journal review"}
    )
    assert private.json()["recipe"]["sections"] == ["month"]
    assert seen == [("notebook", {"instruction": "Breadth"})]


def test_daily_notes_survive_ten_sessions_without_model_access(
    client,
    database,  # noqa: F811
    monkeypatch,
):
    from unittest.mock import AsyncMock

    unavailable = AsyncMock(return_value={})
    monkeypatch.setattr(router.pi, "request", unavailable)
    base = ROOT + "-templates"
    suggestion = client.post(
        base + "/suggest", json={"instruction": "NIFTY breadth every morning"}
    )
    assert suggestion.json()["recipe"]["sections"] == ["breadth"]
    unavailable.reset_mock()
    recipe = dict(kind="notebook", title="Day", sections=["day"], schedule="close")
    preview = workflows.preview(database, OWNER, recipe, NOW)
    workflows.confirm(database, OWNER, preview["preview_id"], NOW, True)
    for offset in range(10):
        day = NOW + timedelta(days=offset)
        monkeypatch.setattr(store, "now", lambda day=day: day.replace(hour=16))
        assert client.post(
            ROOT, json=body(day=day.date().isoformat(), title="My view")
        ).is_success
        assert asyncio.run(workflows.run_once(database))
        assert not asyncio.run(workflows.run_once(database))
    assert len(client.get(ROOT).json()["items"]) == 20
    with database() as db:
        assert (
            db.scalar(
                text("SELECT count(*) FROM assistant_workflow_runs WHERE NOT notice")
            )
            == 10
        )
    unavailable.assert_not_awaited()


def test_locked_range_uses_consecutive_final_closes(database, client, monkeypatch):  # noqa: F811
    with database.begin() as db:
        db.execute(
            text("""
            CREATE TABLE exchange_calendar_source_documents(exchange text,segment text,calendar_version int);
            INSERT INTO exchange_calendar_source_documents VALUES ('NSE','CM',1);
            CREATE TABLE exchange_calendar_sessions(exchange text, segment text, calendar_version int,
                session_date date, session_type text, closes_at time, verified bool);
            INSERT INTO exchange_calendar_sessions VALUES
                ('NSE','CM',1,'2026-12-22','REGULAR','15:30',true),
                ('NSE','CM',1,'2026-12-23','HOLIDAY',null,false),
                ('NSE','CM',1,'2026-12-24','REGULAR','15:30',true);
            CREATE TABLE kite_indices(exchange text,tradingsymbol text,instrument_token int,last_updated timestamptz);
            INSERT INTO kite_indices VALUES ('NSE','NIFTY 50',1,now());
            CREATE TABLE historical_candles(instrument_token int,interval text,ts timestamptz,
                close numeric,updated_at timestamptz);
            INSERT INTO historical_candles VALUES
                (1,'day','2026-12-22 00:00+0530',20000,'2026-12-22 16:00+0530'),
                (1,'day','2026-12-24 00:00+0530',19900,'2026-12-24 15:29+0530');
        """)
        )

    def create(limit, day=DAY):
        return client.post(ROOT, json=body(day=day, title="View", range_pct=limit))

    assert create(0.5, "2026-12-22").status_code == create(0.001).status_code == 422
    note = create(0.5).json()
    assert "unverified" in note["prediction"]["reason"]
    path = ROOT + "/" + note["id"]
    assert client.post(path, json=body(version=1, range_pct=2)).status_code == 422
    assert (
        client.post(path, json=body(version=1, append="Still watching")).status_code
        == 200
    )
    daily = client.post(ROOT + "/review", json=body(period="day", day=DAY)).json()
    assert not daily["review_stale"] and "partial" in daily["title"]
    daily_path = ROOT + "/" + daily["id"]
    other = create(0.49).json()
    assert client.get(daily_path).json()["review_stale"]
    daily = client.post(ROOT + "/review", json=body(period="day", day=DAY)).json()
    assert not daily["review_stale"]
    with database.begin() as db:
        db.execute(text("UPDATE exchange_calendar_sessions SET verified=true"))
    monkeypatch.setattr(store, "now", lambda: NOW.replace(hour=15, minute=30))
    assert create(0.5).status_code == 422
    assert client.get(path).json()["prediction"]["status"] == "pending"
    with database.begin() as db:
        db.execute(
            text(
                "UPDATE historical_candles SET updated_at='2026-12-24 15:31+0530' WHERE close=19900"
            )
        )
    assert client.get(path).json()["prediction"]["status"] == "pending"
    monkeypatch.setattr(store, "now", lambda: NOW.replace(hour=16))
    assert client.get(daily_path).json()["review_stale"]
    assert client.get(path).json()["prediction"] == dict(
        range_pct=0.5,
        move_pct=-0.5,
        status="met",
        reason=None,
        previous_day="2026-12-22",
    )
    assert (
        client.get(ROOT + "/" + other["id"]).json()["prediction"]["status"] == "missed"
    )
    review = client.post(ROOT + "/review", json=body(period="year", day=DAY)).json()
    assert (
        "1/2 scored checks met" in review["body"] and "Outside range" in review["body"]
    )


def test_only_the_user_can_enable_change_filter(client, monkeypatch):
    async def infer(kind, **kwargs):
        return dict(sections=["breadth"], schedule="manual", gaps=[], changes_only=True)

    monkeypatch.setattr(router.pi, "request", infer)
    for instruction, expected in (("Breadth", False), ("Breadth changes only", True)):
        recipe = client.post(
            ROOT + "-templates/suggest", json=dict(instruction=instruction)
        ).json()["recipe"]
        assert recipe.get("changes_only", False) is expected


def test_changes_only_retries_unfinished_close_once(database, client, monkeypatch):  # noqa: F811
    from backend.assistant import notebook_format as formats
    from tests.assistant.test_notebook_format import report

    prior = report(as_of="2026-12-23")
    latest = report(as_of=DAY, pending_close=True)
    for snapshot in (prior, latest):
        snapshot["members"][-1]["change_pct"] = -1
        for member in snapshot["members"]:
            member["advancing"] = member["change_pct"] > 0
        snapshot["breadth"]["advancing"]["known"] = 50
    monkeypatch.setattr(formats.briefs, "calculate", lambda *args: latest)
    monkeypatch.setattr(formats.changes, "previous", lambda *args: prior)
    base = ROOT + "-templates"
    recipe = dict(
        kind="notebook",
        title="Moves",
        sections=["breadth"],
        schedule="manual",
        changes_only=True,
    )

    def save(**fields):
        preview = client.post(
            base + "/preview", json=dict(recipe=recipe, **fields)
        ).json()
        assert preview["recipe"]["changes_only"]
        return client.post(
            base + "/confirm", json=dict(preview_id=preview["preview_id"])
        ).json()

    workflow = save()
    recipe.update(schedule="close")
    save(workflow_id=workflow["id"], version=1)
    monkeypatch.setattr(store, "now", lambda: NOW.replace(hour=16))
    assert asyncio.run(workflows.run_once(database))
    assert not client.get(ROOT).json()["items"]
    latest["pending_close"] = False
    monkeypatch.setattr(store, "now", lambda: NOW.replace(hour=16, minute=2))
    assert asyncio.run(workflows.run_once(database))
    assert not asyncio.run(workflows.run_once(database))
    [note] = client.get(ROOT).json()["items"]
    result = client.get(ROOT + "/" + note["id"]).json()
    assert "No material changes" in result["body"] and not result["snapshots"]

"""Opt in with SESSION_DECISION_PG_TEST=1. Uses a unique disposable database."""

import os
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import text

from tests.integration.test_session_decisions_postgres import pg, worker  # noqa: F401

pytestmark = pytest.mark.skipif(
    os.getenv("SESSION_DECISION_PG_TEST") != "1", reason="disposable PG opt-in"
)
BASE = "/api/assistant/strategies/setup"
READ = BASE + "/context?mode=paper"


def decide(db, revision, status, snapshot="{}", trigger=None):
    proposed = status == "delivered"
    db.execute(
        text("""
        INSERT INTO hosted_session_decisions (
            owner_id,strategy_id,account_id,execution_environment,occurrence_key,trigger_key,
            evaluation_id,job_id,run_id,version_id,lease_epoch,attempt,revision,sequence,
            schema_version,snapshot,watermark,state_before,next_state,decision_hash,proposal,
            proposal_result,status,decision_time,committed_at,delivered_at)
        VALUES ('owner','setup','kite:paper','paper','day',:trigger,:evaluation,'job','run','v1',
            1,1,:revision,:revision,1,CAST(:snapshot AS jsonb),'{}','{}','{}','hash',
            CAST(:proposal AS jsonb),CAST(:result AS jsonb),:status,
            clock_timestamp(),clock_timestamp(),
            CASE WHEN :proposed THEN clock_timestamp() END)
    """),
        dict(
            trigger=trigger or f"t{revision}",
            evaluation=f"e{revision}",
            revision=revision,
            snapshot=snapshot,
            status=status,
            proposed=proposed,
            proposal='{"target_kind":"single_instrument","payload":{}}'
            if proposed
            else None,
            result='{"status":"validated"}' if proposed else None,
        ),
    )


@pytest.fixture
def client(worker, monkeypatch):  # noqa: F811
    from backend.assistant import router

    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:paper")
    app, factory, _, _ = worker
    app.include_router(router.router)
    app.dependency_overrides[router.factory] = lambda: factory
    app.dependency_overrides[router.active] = lambda: "owner"
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://context.test"
    )
    return app, factory, http


@pytest.mark.asyncio
async def test_strategy_choices_are_owner_and_account_scoped(client, monkeypatch):
    from backend.assistant import router

    app, _, http = client
    url = "/api/assistant/strategy-choices"
    async with http:
        assert (await http.get(url)).json() == {
            "strategies": [{"id": "setup", "name": "example"}]
        }
        monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:other")
        assert (await http.get(url)).json() == {"strategies": []}
        monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:paper")
        app.dependency_overrides[router.active] = lambda: "different-owner"
        assert (await http.get(url)).json() == {"strategies": []}


@pytest.mark.asyncio
async def test_exact_run_never_inherits_or_guesses(client, monkeypatch):
    import backend.assistant
    from backend.assistant import router, strategy_context

    app, factory, http = client
    async with http:
        body = (await http.get(READ)).json()
        assert body["scope"]["job_id"] == "job" and body["decision"] is None
        assert "no_decision" in [m["code"] for m in body["missing"]]
        assert body["daily"]["status"] != "hold"

        with factory.begin() as db:
            decide(db, 1001, "noop", '{"input":{"kind":"fill"}}')
            decide(db, 1002, "noop", trigger="rebuild:x")
        assert (await http.get(READ)).json()["decision"] is None

        # State-only triggers do not count as a decision for a finished run either.
        status = text("UPDATE strategy_jobs SET status=:status WHERE id='job'")
        with factory.begin() as db:
            before = db.scalar(text("SELECT status FROM strategy_jobs WHERE id='job'"))
            db.execute(status, dict(status="stopped"))
        daily = (await http.get(READ)).json()["daily"]
        assert daily["status"] == "missing" and daily["truncated"] is False
        assert "no_decision" in [e["code"] for e in daily["exceptions"]]

        with factory.begin() as db:
            db.execute(status, dict(status=before))
            decide(db, 1003, "noop")
        body = (await http.get(READ)).json()
        assert body["decision"]["outcome"] == body["daily"]["status"] == "hold"
        assert body["nifty_after"] is None  # Only a picked decision reads prices.
        assert body["execution"]["status"] == "not_applicable"

        with factory.begin() as db:
            decide(db, 1004, "delivered")
            db.execute(
                text("""
                INSERT INTO strategy_plans (proposal_id,plan_id,strategy_id,account_id,job_id,
                    strategy_run_id,evaluation_id,evaluation_kind,target_kind,payload,payload_sha256,
                    proposal_status,plan_kind,plan_hash,logical_plan,resolved_plan,pinned_catalog_generation)
                SELECT gen_random_uuid(),gen_random_uuid(),'setup','kite:paper','job','run','e1004',
                       'session_occurrence','single_instrument','{}','test','validated',
                       'single_instrument','hash','{}','{}',id
                FROM instrument_catalog_generations LIMIT 1;
                INSERT INTO strategy_plan_execution_events(id,plan_id,step_no,event,actor_id,detail)
                SELECT gen_random_uuid(),plan_id,n,'submitted','executor',
                       jsonb_build_object('tradingsymbol','TEST'||n,'side','BUY','quantity',10)
                FROM strategy_plans CROSS JOIN generate_series(1,2) n;
                INSERT INTO strategy_plan_execution_events
                    (id,plan_id,step_no,event,actor_id,filled_quantity,paper_order_id)
                SELECT gen_random_uuid(),plan_id,n,status,'executor',filled,'order'||n
                FROM strategy_plans CROSS JOIN
                    (VALUES (1,'filled',10),(2,'partially_filled',2)) o(n,status,filled);
                INSERT INTO paper_order_fill_progress
                    (account_scope,paper_order_id,filled_quantity,remaining_quantity,status)
                VALUES ('kite:paper','order2',4,6,'partially_filled')
            """)
            )
        body = (await http.get(READ)).json()
        assert body["scope"]["evaluation_id"] == "e1004"
        assert body["decision"]["outcome"] == "proposed"
        assert body["execution"]["status"] == "partial"
        assert [
            (s["symbol"], s["filled_quantity"], s["pending_quantity"])
            for s in body["execution"]["steps"]
        ] == [("TEST2", 4, 6), ("TEST1", 10, 0)]
        assert body["daily"]["status"] == "acted"
        assert "partial_fill" in [e["code"] for e in body["daily"]["exceptions"]]

        calls = []
        entry = SimpleNamespace(
            for_job=lambda db, job_id, now: calls.append(job_id) or {"title": "Entry"}
        )
        monkeypatch.setattr(backend.assistant, "since_entry", entry, raising=False)
        assert (await http.get(READ)).json()["since_entry"] is None and not calls
        body = (await http.get(READ + "&include_entry=true")).json()
        assert body["since_entry"] == {"title": "Entry"} and calls == ["job"]

        with factory.begin() as db:
            db.execute(
                text("""
                INSERT INTO order_request_steps
                    (submission_id,plan_id,step_no,step_ref,strategy_id,account_id,
                     execution_environment,state,detail)
                SELECT 'live'||n,plan_id,n,'live'||n,'setup','kite:paper','live',state,
                       CAST('{"released_quantity": 10}' AS jsonb) || CAST(detail AS jsonb)
                FROM strategy_plans CROSS JOIN (VALUES
                    (1,'partial',:timeout),(2,'repair_required',:residual)) o(n,state,detail)
            """),
                dict(
                    timeout='{"cursor":{"filled_quantity":0},"limit_timeout":{"filled_quantity":4}}',
                    residual='{"filled_quantity":3}',
                ),
            )
            plan = db.scalar(text("SELECT CAST(plan_id AS text) FROM strategy_plans"))
            scope = dict(sid="setup", account="kite:paper", mode="live")
            steps = strategy_context._steps(db, scope, [plan])[plan]
        assert [
            (s["status"], s["filled_quantity"], s["pending_quantity"], s["needs_action"])
            for s in steps
        ] == [("partial", 4, 6, False), ("partial", 3, 0, True)]

        older = (await http.get(READ + "&evaluation_id=e1003")).json()
        assert older["decision"]["outcome"] == "hold"
        assert older["execution"]["steps"] == []
        assert older["nifty_after"]["benchmark"] == "NIFTY 50"
        proposed = (await http.get(READ + "&evaluation_id=e1004")).json()
        assert proposed["nifty_after"] is None

        for query in ("&job_id=missing", "&job_id=job&version_id=v2", "&evaluation_id=x"):
            assert (await http.get(READ + query)).status_code == 404
        live = READ.replace("paper", "live")
        assert (await http.get(live + "&job_id=job")).status_code == 404
        body = (await http.get(live)).json()
        assert body["job"] is None and body["missing"][0]["code"] == "no_run"

        body = (await http.post(BASE + "/compare", json={})).json()
        assert not body["comparable"] and body["live"] is None
        assert body["paper"]["sample"]["decisions"] == 2
        assert [m["kind"] for m in body["mismatches"]] == ["missing_side"]

        with factory.begin() as db:
            db.execute(
                text("""
                UPDATE strategy_jobs SET lease_until=now()-interval '1 second' WHERE id='job';
                INSERT INTO strategy_jobs
                    (id,strategy_id,version_id,owner_id,account_scope,job_kind,execution_mode,
                     occurrence_key,status,max_duration_s,progress_deadline_s,created_at)
                VALUES ('next','setup','v2','owner','kite:paper','continuous','paper',
                        'next','queued',3600,300,clock_timestamp())
            """)
            )
        body = (await http.get(READ)).json()
        assert body["scope"]["job_id"] == "next" and body["scope"]["version_id"] == "v2"
        assert body["decision"] is None and body["decisions"] == []
        assert body["execution"]["steps"] == [] and body["since_entry"] is None
        exact = (await http.get(READ + "&job_id=job")).json()
        assert exact["scope"]["selection"] == "exact"
        assert exact["decision"]["evaluation_id"] == "e1004"

        app.dependency_overrides[router.active] = lambda: "other"
        assert (await http.get(READ)).status_code == 404
        assert (await http.post(BASE + "/compare", json={})).status_code == 404
        app.dependency_overrides[router.active] = lambda: "owner"
        monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:other")
        assert (await http.get(READ)).status_code == 403


@pytest.mark.asyncio
async def test_nifty_after_reads_only_finished_index_minutes(client):
    from backend.assistant import strategy_context

    _, factory, _ = client
    decided = datetime.fromisoformat("2026-12-21T10:00:20+05:30")
    with factory() as db:
        # Temporary tables hide any real ones here and vanish with the transaction.
        db.execute(
            text("""
            CREATE TEMP TABLE exchange_calendar_sessions (exchange text, segment text,
                session_date date, calendar_version text, verified boolean,
                opens_at time, closes_at time) ON COMMIT DROP;
            CREATE TEMP TABLE exchange_calendar_source_documents (exchange text, segment text,
                calendar_version text, imported_at timestamptz) ON COMMIT DROP;
            CREATE TEMP TABLE kite_indices (instrument_token bigint, exchange text,
                tradingsymbol text) ON COMMIT DROP;
            CREATE TEMP TABLE historical_candles (instrument_token bigint, interval text,
                ts timestamptz, close numeric, updated_at timestamptz) ON COMMIT DROP;
            INSERT INTO exchange_calendar_source_documents
                VALUES ('NSE','CM','v1','2026-12-01 00:00+05:30');
            INSERT INTO exchange_calendar_sessions
                VALUES ('NSE','CM','2026-12-21','v1',true,'09:15','15:30');
            INSERT INTO kite_indices VALUES (1,'NSE','NIFTY 50'),(2,'NSE','NIFTY BANK');
            INSERT INTO historical_candles VALUES
                (1,'minute','2026-12-21 09:59+05:30',1,'2026-12-21 10:00:02+05:30'),
                (1,'minute','2026-12-21 10:00+05:30',25000,'2026-12-21 10:01:02+05:30'),
                (2,'minute','2026-12-21 10:00+05:30',2,'2026-12-21 10:01:02+05:30'),
                (1,'day','2026-12-21 10:15+05:30',3,'2026-12-21 15:31:00+05:30'),
                (1,'minute','2026-12-21 10:15+05:30',25050,'2026-12-21 10:16:02+05:30'),
                (1,'minute','2026-12-21 11:00+05:30',25100,'2026-12-21 11:00:30+05:30')
        """)
        )
        move = strategy_context._nifty_after(db, decided, decided + timedelta(hours=2))
    assert move["message"] is None
    assert move["start"]["level"] == 25000
    assert move["start"]["at"] == decided + timedelta(seconds=40)
    # The 11:00 bar was last written before its minute ended, so it does not count.
    assert [(p["status"], p["level"], p["change_pct"]) for p in move["points"]] == [
        ("ready", 25050, 0.2),
        ("missing", None, None),
    ]


@pytest.mark.asyncio
async def test_duties_need_a_current_preview_and_stay_with_the_version(client):
    from backend.assistant import router

    app, factory, http = client
    draft = dict(mode="paper", version_id="v1", duties=["daily_exceptions"])
    async with http:

        async def preview(**changes):
            response = await http.post(
                BASE + "/duties/preview", json={**draft, **changes}
            )
            assert response.status_code == 200, response.text
            return {"preview_id": response.json()["preview_id"]}

        async def confirm(body):
            return await http.post(BASE + "/duties/confirm", json=body)

        first, second = await preview(), await preview(duties=["since_entry"])
        assert (await http.get(READ)).json()["duties"]["selected"] == []
        app.dependency_overrides[router.active] = lambda: "other"
        assert (await confirm(first)).status_code == 404
        app.dependency_overrides[router.active] = lambda: "owner"
        assert (await confirm(first)).json()["selected"] == ["daily_exceptions"]
        for stale in (first, second):
            assert (await confirm(stale)).status_code == 409

        body = (await http.get(READ + "&version_id=v1")).json()["duties"]
        assert body["available"] and body["selected"] == ["daily_exceptions"]
        body = (await http.get(READ + "&version_id=v2")).json()["duties"]
        assert body["selected"] == [] and body["saved_for_other_version"]
        assert (await confirm(await preview(duties=[]))).json()["selected"] == []
        response = await http.post(
            BASE + "/duties/preview", json={**draft, "version_id": "missing"}
        )
        assert response.status_code == 404
        with factory() as db:
            assert db.scalar(text("SELECT count(*) FROM hosted_execution_grants")) == 0


@pytest.mark.asyncio
async def test_private_strategy_chat_reload_followup_and_confirm(client, monkeypatch):
    from uuid import uuid4
    from backend.assistant import pi, store, strategy_monitor, strategy_chat, strategy_answers

    _, factory, http = client
    for flag in ("ENABLED", "MEMORY_ENABLED", "WATCHES"):
        monkeypatch.setenv("KITE_ASSISTANT_" + flag, "1")
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_REVIEWED", "0")
    calls = []

    async def model(kind, **payload):
        calls.append((kind, payload, pi.MODEL.get()))
        return {"intents": ["decision"], "explanation": ""}

    monkeypatch.setattr(pi, "request", model)
    url = BASE + "/chat"
    scope = dict(mode="paper", version_id="v1", job_id="job")
    body = dict(scope, message_id=str(uuid4()), model="kimi-k3", question="Why did example skip ABCSECRET123?")
    async with http:
        first = await http.post(url, json=body)
        assert first.status_code == 200, first.text
        assert first.json()["engine"] == "ai"
        assert calls[0][2] == "kimi-k3" and pi.MODEL.get() is None
        assert "ABCSECRET" not in str(calls) and "example" not in str(calls)
        assert (await http.post(url, json=body)).json() == first.json()
        assert len(calls) == 1
        assert (await http.get(url, params=scope)).json()["turns"] == [first.json()]
        assert not (await http.get("/api/assistant/history")).json()["turns"]
        assert not (await http.get(url, params=dict(mode="live"))).json()["turns"]
        assert (await http.get(url, params=dict(scope, version_id="v2"))).status_code == 404
        assert (await http.get(url, params=dict(scope, mode="live"))).status_code == 404
        assert (await http.post(url, json=dict(body, command="execute"))).status_code == 422
        assert (await http.post(url, json=dict(body, message_id=str(uuid4()), question="And why?"))).status_code == 200
        assert calls[-1][1]["previous"] == "decision"
        remember = dict(scope, message_id=str(uuid4()))
        assert (await http.post(url, json=dict(remember, question="Remember to check breadth"))).json()["preview"]["kind"] == "memory"
        assert (await http.post(url + "/confirm", json=remember)).status_code == 200
        assert (await http.post(url + "/confirm", json=remember)).status_code == 409
        assert len(calls) == 2
        with factory.begin() as db:
            assert db.scalar(text("SELECT count(*) FROM assistant_memory WHERE owner='owner' AND NOT share")) == 1
            db.execute(text("""
                INSERT INTO hosted_strategy_schedules
                (id,strategy_id,version_id,owner_id,account_scope,execution_mode,job_kind,
                 max_duration_s,progress_deadline_s,schedule_kind,at_time,timezone,enabled)
                VALUES ('chat-test','setup','v2','owner','kite:paper','paper','finite',
                        3600,600,'daily','09:30','Asia/Kolkata',true)
            """))
        preview = dict(scope, message_id=str(uuid4()))
        draft = await http.post(url, json=dict(preview, question="Notify me if a run fails"))
        assert draft.json()["preview"]["kind"] == "monitor"
        assert "Scheduled version 2" in draft.json()["preview"]["label"]
        assert not store.list_watches(factory, "owner")["watches"]
        confirmed = await http.post(url + "/confirm", json=preview)
        assert confirmed.status_code == 200 and confirmed.json()["monitor"], confirmed.text
        job = store.claim(factory)
        assert job["rule"]["version_id"] == "v2"
        job["rule"]["checks"] = list(strategy_monitor.CHECKS)
        job["rule"]["since"] = dict.fromkeys(strategy_monitor.CHECKS, store.now().isoformat())
        _, notices = strategy_monitor.check(factory, job, store.now())
        assert not notices
        ctx = strategy_chat._context(factory, "owner", "setup", strategy_chat.Selection(**scope))
        for intent in ("positions", "settings", "momentum", "rules", "performance", "market", "scenario"):
            answer, labels = strategy_answers.answer(factory, "owner", ctx, intent, "How did this strategy perform?", store.now())
            assert labels and answer, (intent, answer)
        stop = dict(scope, message_id=str(uuid4()))
        assert (await http.post(url, json=dict(stop, question="Stop monitoring"))).json()["preview"]["action"] == "stop"
        assert (await http.post(url + "/confirm", json=stop)).json()["monitor"] is None
        assert len(calls) == 2


@pytest.mark.asyncio
async def test_saved_setup_name_in_a_general_question_stays_local(client, monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from backend.assistant import pi, router

    _, _, http = client
    request = AsyncMock(return_value={})
    monkeypatch.setattr(pi, "request", request)
    monkeypatch.setattr(router, "get_market_deps", lambda: object())
    async with http:
        body = dict(message_id=str(uuid4()), thread_id=str(uuid4()), scope="NIFTY",
                    text="How does the example strategy work?")
        reply = await http.post("/api/assistant/turn", json=body)
        assert reply.status_code == 200, reply.text
        assert reply.json()["open"] == "strategies"
        request.assert_not_called()

"""Opt in with SESSION_DECISION_PG_TEST=1. Uses a unique disposable database."""
import os
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import text

from tests.integration.test_session_decisions_postgres import ROOT, pg, worker  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("SESSION_DECISION_PG_TEST") != "1", reason="disposable PG opt-in")


@pytest.mark.asyncio
async def test_strategy_report_is_a_scoped_idempotent_observation(worker, monkeypatch):
    from backend.api.routers import platform, worker_protection

    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:paper")
    app, factory, headers, _ = worker
    app.include_router(worker_protection.router, prefix="/api")
    app.include_router(platform.router, prefix="/api")
    app.state.platform_session_factory = factory
    app.dependency_overrides[platform.require_strategy_owner] = lambda: "owner"
    monkeypatch.setattr(worker_protection, "SessionLocal", factory)
    published = AsyncMock()
    monkeypatch.setattr(worker_protection, "publish_event", published)
    with factory.begin() as db:
        db.execute(text("""UPDATE algo_worker_tokens SET allowed_actions='["runs:log"]' WHERE token_id='child'"""))

    report = dict(title="Exposure", summary="No change", metrics={"Cash": 100},
                  rows=[{"Name": "ONE"}], series={"Weight": [1, 2]}, decision_id="a")
    event = dict(decision_type="note", action="observe", summary="No change",
                 metadata={"strategy_report": report})
    write = f"{ROOT}/runs/run/decision-events"
    read = "/api/platform/strategies/setup/reports?mode=paper"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://reports.test", headers=headers,
    ) as client:
        response = await client.post(write, json=event)
        assert response.status_code == 200, response.text
        replay = await client.post(write, json=event)
        assert replay.json() == {"cursor": response.json()["cursor"], "duplicate": True}
        assert published.await_count == 1
        for update, status in (({"metrics": {"Cash": 90}}, 409), ({"rows": [{}]}, 422), ({"private": 3}, 422)):
            changed = dict(event, metadata={"strategy_report": dict(report, **update)})
            assert (await client.post(write, json=changed)).status_code == status

        response = await client.get(read)
        assert response.status_code == 200, response.text
        snapshot, = response.json()["reports"]
        assert snapshot.pop("recorded_at")
        assert snapshot == dict(report, job_id="job", run_id="run", version_id="v1", mode="paper")
        for url in (read.replace("paper", "live"), read.replace("setup", "other"), read + "&job_id=missing"):
            assert (await client.get(url)).json() == {"reports": []}
        app.dependency_overrides[platform.require_strategy_owner] = lambda: "other"
        assert (await client.get(read)).json() == {"reports": []}
        app.dependency_overrides[platform.require_strategy_owner] = lambda: "owner"
        for cash in (100, 80, 100, 100):
            update = dict(report, decision_id=None, metrics={"Cash": cash})
            result = await client.post(write, json=dict(event, metadata={"strategy_report": update}))
            assert result.status_code == 200
        assert published.await_count == 4
        response = await client.get(read)
        latest, = response.json()["reports"]
        assert latest["decision_id"] is None and latest["metrics"] == {"Cash": 100}
        with factory.begin() as db:
            assert db.scalar(text("SELECT count(*) FROM strategy_plans")) == 0
            db.execute(text("""
                UPDATE strategy_jobs SET lease_until=now()-interval '1 second' WHERE id='job';
                INSERT INTO strategy_jobs
                    (id,strategy_id,version_id,owner_id,account_scope,job_kind,execution_mode,
                     occurrence_key,status,max_duration_s,progress_deadline_s)
                    VALUES ('next','setup','v2','owner','kite:paper','continuous','paper',
                            'next','queued',3600,300)
            """))
            db.execute(text("""
                INSERT INTO strategy_plans (proposal_id,plan_id,strategy_id,account_id,job_id,strategy_run_id,evaluation_id,
                    evaluation_kind,target_kind,payload,payload_sha256,proposal_status,plan_kind,plan_hash,
                    logical_plan,resolved_plan,pinned_catalog_generation)
                SELECT gen_random_uuid(),gen_random_uuid(),'setup','kite:paper','job','run','a','run_now','single_instrument',
                       '{"product":"CNC"}','test','validated','single_instrument','hash','{}','{}',id
                FROM instrument_catalog_generations LIMIT 1;
                INSERT INTO strategy_plan_execution_events(id,plan_id,step_no,event,actor_id,detail)
                SELECT gen_random_uuid(),plan_id,n,'submitted','executor',
                       jsonb_build_object('tradingsymbol','TEST'||n,'side','BUY','quantity',10)
                FROM strategy_plans CROSS JOIN generate_series(1,4) n;
                INSERT INTO strategy_plan_execution_events(id,plan_id,step_no,event,actor_id,filled_quantity,paper_order_id)
                SELECT gen_random_uuid(),plan_id,n,status,'executor',filled,'order'||n
                FROM strategy_plans CROSS JOIN (VALUES (1,'filled',10),(2,'partially_filled',2),
                    (3,'rejected',NULL)) outcomes(n,status,filled);
                INSERT INTO paper_order_fill_progress
                    (account_scope,paper_order_id,filled_quantity,remaining_quantity,status)
                VALUES ('kite:paper','order2',4,6,'partially_filled');
                INSERT INTO order_request_steps
                    (submission_id,plan_id,step_no,step_ref,strategy_id,account_id,execution_environment,state,detail)
                SELECT 'step',plan_id,1,'step','setup','kite:paper','live','filled',
                       '{"step_spec":{"tradingsymbol":"LIVE","side":"SELL","quantity": 12},
                         "released_quantity": 8,"cursor":{"filled_quantity": 8}}'
                FROM strategy_plans
            """))
            db.execute(text("""
                INSERT INTO order_request_steps
                    (submission_id,plan_id,step_no,step_ref,strategy_id,account_id,execution_environment,state,detail)
                SELECT 'claim',plan_id,2,'claim',strategy_id,account_id,execution_environment,'pending',
                       detail - 'cursor' FROM order_request_steps
            """))
            # Even an overlapping live step must never bleed into a Practice read.
            from backend.platform.strategy_reports import _execution

            live, claim = _execution(db, job="job", run="run", sid="setup", account="kite:paper", mode="live")
            assert claim["status"] == "unknown" and claim["pending_quantity"] is None
            assert live["symbol"] == "LIVE" and live["status"] == "filled"
            assert live["requested_quantity"] == live["filled_quantity"] == 8
        assert (await client.post(write, json=event)).status_code == 409
        assert (await client.get(read)).json() == {"reports": []}
        history = (await client.get(read + "&job_id=job")).json()
        assert history["reports"] == response.json()["reports"]
        assert [(r["symbol"], r["status"], r["filled_quantity"], r["pending_quantity"])
                for r in history["execution"]] == [
            ("TEST1", "filled", 10, None), ("TEST2", "pending", 4, 6),
            ("TEST3", "failed", None, None), ("TEST4", "unknown", None, None),
        ]
        assert all(r["recorded_at"] and r["requested_quantity"] == 10 and r["side"] == "BUY"
                   for r in history["execution"])
        monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:other")
        assert (await client.get(read + "&job_id=job")).status_code == 403

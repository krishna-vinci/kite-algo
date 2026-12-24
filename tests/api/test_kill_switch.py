"""Platform kill switch: stop every job, flatten every exposed book, close lanes.

SQLite, fake broker, no PostgreSQL. The app mounts the SAME three routers the
real deployment uses (platform control plane, hosted strategies, owner actions)
so the kill switch is exercised through its public routes with the production
orchestration, and reuses the owner-action suite's SQLite fixture and seeding
helpers rather than inventing a second one.

Pinned properties:

- a body without the exact ``"confirm": "FLATTEN ALL"`` moves NOTHING;
- a confirmed call stops every active hosted job, flattens every strategy with
  live or paper exposure (cancelling pending entry work first, through the SAME
  governed owner actions), and closes every live lane with the reason audited;
- the operation is durable and idempotent: a second call while it is still open
  returns the SAME operation instead of starting a parallel one.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.test_support import install_dependency_stubs  # noqa: E402

install_dependency_stubs()

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy import text  # noqa: E402

from backend.api.routers import platform as platform_router  # noqa: E402
from backend.api.routers import strategies as strategies_router  # noqa: E402
from backend.api.routers import strategy_owner_actions as owner_actions_router  # noqa: E402
from backend.app.auth import AppUser  # noqa: E402
from backend.api.services.kill_switch import strategy_exposure_targets  # noqa: E402
from backend.strategies.attribution_models import OrderRequestStep, StrategyPositionProjection  # noqa: E402
from backend.platform.models import (  # noqa: E402
    PlatformLiveSetting,
    PlatformLiveSettingAudit,
)

# Reuse the owner-action suite's SQLite fixture (with the ``public.`` ATTACH
# tables the reduction/cancel paths read) and its seeding helpers.
from tests.api.test_strategy_owner_actions_api import (  # noqa: E402,F401
    ACCOUNT,
    EQ_ID,
    _FakeReductionPipeline,
    _canned_reduction_builder,
    _create,
    _rows,
    _seed_catalog,
    _seed_job,
    _seed_projection,
    session_factory,
)

KILL_URL = "/api/platform/kill-switch"
CONFIRM = "FLATTEN ALL"
LANES = ("cnc", "mis", "futures", "options")
SECOND_ID = "NSE:TCS"
SECOND = "TCS"


class _PerBookPipeline(_FakeReductionPipeline):
    """A pipeline that closes ONLY the book its plan targets.

    ``_FakeReductionPipeline`` zeroes every row, which would let one strategy's
    reduction hide another's. Each strategy here has its OWN instrument, so this
    variant proves every strategy's book was reduced by its own plan.
    """

    async def execute(self, plan, *, actor):
        legs = (plan.get("resolved_plan") or {}).get("legs") or []
        instrument = str((legs[0] if legs else {}).get("instrument_id") or "")
        self.executed.append({"plan_id": plan.get("plan_id"), "actor": str(actor)})
        self.events.append(f"reduce:{instrument}")
        with self.session_factory() as session:
            session.execute(
                text(
                    "UPDATE strategy_position_projection SET net_quantity = 0 "
                    "WHERE canonical_instrument_id = :instrument"
                ),
                {"instrument": instrument},
            )
            session.commit()
        return {"status": "filled", "steps": [{"step_no": 1, "filled_quantity": 150}]}


class _FlatAccount:
    account_id = "kite:fake"

    def snapshot(self, operation_id):
        return dict(operation_id=operation_id, state="complete", complete=True, rows=[],
                    account_id=self.account_id, gtt_warning="GTTs stay active in Kite.")

    async def start_internal(self, actor, reason, *, link, expected_account):
        link(None, "ac_fake", self.account_id)
        return self.snapshot("ac_fake")

    async def live_remainder(self, _):
        return {"positions": [], "orders": []}


def _app(session_factory, monkeypatch, username="admin", **state):
    from backend.app import auth as auth_module

    monkeypatch.setattr(
        auth_module,
        "get_optional_app_user",
        lambda _request: AppUser(username=username, role="admin"),
    )
    app = FastAPI()
    app.include_router(platform_router.router, prefix="/api")
    app.include_router(strategies_router.router, prefix="/api")
    app.include_router(owner_actions_router.router, prefix="/api")
    app.dependency_overrides[platform_router._platform_db] = lambda: session_factory
    app.dependency_overrides[strategies_router._strategies_db] = lambda: session_factory
    app.dependency_overrides[owner_actions_router._owner_actions_db] = lambda: (
        session_factory
    )
    app.state.platform_session_factory = session_factory
    app.state.account_close_service = _FlatAccount()
    for name, value in state.items():
        if value is not None:
            setattr(app.state, name, value)
    return app


def _client(session_factory, monkeypatch, **state):
    app = _app(session_factory, monkeypatch, **state)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


def _lane_row(session_factory):
    with session_factory() as session:
        return session.query(PlatformLiveSetting).one_or_none()


def _kill_rows(session_factory):
    return _rows(
        session_factory,
        "SELECT strategy_id, evaluation_id, detail FROM strategy_proposal_journal "
        "WHERE reason_code = 'kill_switch' ORDER BY created_at, id",
    )


async def _seed_paper_strategy_with_exposure(
    client, session_factory, name, *, job_status="queued", instrument_id=EQ_ID
):
    strategy_id = await _create(client, name=name)
    _seed_projection(
        session_factory,
        strategy_id=strategy_id,
        instrument_id=instrument_id,
        product="CNC",
        net_quantity=150,
    )
    job_id = _seed_job(session_factory, strategy_id=strategy_id, status=job_status)
    return strategy_id, job_id


@pytest.fixture(autouse=True)
def account_policy(monkeypatch):
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", ACCOUNT)
    yield


@pytest.mark.asyncio
async def test_kill_switch_stops_jobs_flattens_every_strategy_and_closes_lanes(
    session_factory, monkeypatch
):
    pipeline = _PerBookPipeline(session_factory)
    async with _client(session_factory, monkeypatch) as client:
        first_id, first_job = await _seed_paper_strategy_with_exposure(
            client, session_factory, "ks-one"
        )
        second_id, second_job = await _seed_paper_strategy_with_exposure(
            client, session_factory, "ks-two", instrument_id=SECOND_ID
        )
    _seed_catalog(session_factory)
    _seed_catalog(
        session_factory,
        instrument_id=SECOND_ID,
        symbol=SECOND,
        broker_token=738561,
        generation="gen-ks-2",
    )

    async with _client(
        session_factory,
        monkeypatch,
        owner_action_reduction_plan_builder=_canned_reduction_builder(),
        owner_action_reduction_pipeline=pipeline,
    ) as client:
        response = await client.post(
            KILL_URL, json={"reason": "operator_abort", "confirm": CONFIRM}
        )
        assert response.status_code == 200, response.text
        body = response.json()

    assert body["status"] == "complete", body
    assert body["operation_id"]
    assert body["reason"] == "operator_abort"
    assert {row["outcome"] for row in body["jobs"]} == {"stopped"}
    assert {row["job_id"] for row in body["jobs"]} == {first_job, second_job}
    assert {row["strategy_id"] for row in body["strategies"]} == {first_id, second_id}
    assert all(row["status"] == "complete" for row in body["strategies"])
    # Both books were actually reduced through the governed pipeline.
    assert len(pipeline.executed) == 2
    # Every live lane is closed and reported closed.
    assert body["lanes_closed"] == {lane: False for lane in LANES}
    row = _lane_row(session_factory)
    assert row is not None
    assert {lane: bool(row.lanes.get(lane)) for lane in LANES} == {
        lane: False for lane in LANES
    }
    with session_factory() as session:
        audit = session.query(PlatformLiveSettingAudit).order_by(
            PlatformLiveSettingAudit.audit_id
        ).all()
    assert len(audit) == 1
    assert audit[0].reason == "operator_abort"
    assert audit[0].actor_id == "kill-switch:app:admin"
    # The jobs really stopped and the operation is durable.
    assert {
        row["status"]
        for row in _rows(session_factory, "SELECT status FROM strategy_jobs")
    } == {"stopped"}
    assert len(_kill_rows(session_factory)) == 3  # header + two targets

    # GET returns the same operation's per-strategy progress.
    async with _client(session_factory, monkeypatch) as client:
        fetched = await client.get(KILL_URL)
        assert fetched.status_code == 200, fetched.text
        latest = fetched.json()
    assert latest["operation_id"] == body["operation_id"]
    assert latest["status"] == "complete"
    assert {row["strategy_id"] for row in latest["strategies"]} == {
        first_id,
        second_id,
    }


@pytest.mark.asyncio
async def test_kill_switch_requires_the_exact_confirm_phrase(
    session_factory, monkeypatch
):
    """Without ``confirm`` nothing moves: no stop, no flatten, no lane change."""
    async with _client(session_factory, monkeypatch) as client:
        strategy_id, job_id = await _seed_paper_strategy_with_exposure(
            client, session_factory, "ks-unconfirmed"
        )
    _seed_catalog(session_factory)
    pipeline = _FakeReductionPipeline(session_factory)

    async with _client(
        session_factory,
        monkeypatch,
        owner_action_reduction_plan_builder=_canned_reduction_builder(),
        owner_action_reduction_pipeline=pipeline,
    ) as client:
        refused = await client.post(
            KILL_URL, json={"reason": "oops", "confirm": "flatten all"}
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"]["rejection_reason"] == (
            "KILL_SWITCH_CONFIRM_REQUIRED"
        )

    _ = strategy_id
    assert pipeline.executed == []
    assert _rows(session_factory, "SELECT operation_id FROM strategy_flatten_operations") == []
    assert _lane_row(session_factory) is None
    assert _rows(
        session_factory,
        "SELECT status FROM strategy_jobs WHERE id = :id",
        {"id": job_id},
    )[0]["status"] == "queued"


@pytest.mark.asyncio
async def test_kill_switch_can_restart_after_live_close_with_a_blocked_paper_book(
    session_factory, monkeypatch
):
    """A blocked paper book leaves the report incomplete after live closes."""
    pipeline = _FakeReductionPipeline(session_factory, zero_book=False)
    async with _client(session_factory, monkeypatch) as client:
        strategy_id, _job_id = await _seed_paper_strategy_with_exposure(
            client, session_factory, "ks-idem"
        )
    _seed_catalog(session_factory)

    async with _client(
        session_factory,
        monkeypatch,
        owner_action_reduction_plan_builder=_canned_reduction_builder(),
        owner_action_reduction_pipeline=pipeline,
    ) as client:
        with patch("backend.api.services.kill_switch.alert_owner_nowait") as alert:
            first = await client.post(
                KILL_URL, json={"reason": "abort", "confirm": CONFIRM}
            )
        alert.assert_called_once()
        assert alert.call_args.kwargs["key"].startswith("killswitch:")
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert first_body["status"] == "blocked", first_body
        assert first_body["idempotent"] is False

        second = await client.post(
            KILL_URL, json={"reason": "abort again", "confirm": CONFIRM}
        )
        assert second.status_code == 200, second.text
        second_body = second.json()

    assert second_body["idempotent"] is False
    assert second_body["operation_id"] != first_body["operation_id"]
    assert second_body["reason"] == "abort again"
    assert {row["strategy_id"] for row in second_body["strategies"]} == {strategy_id}
    assert len(_kill_rows(session_factory)) == 4  # two headers and two targets
    with session_factory() as session:
        assert session.query(PlatformLiveSettingAudit).count() == 1


@pytest.mark.asyncio
async def test_kill_switch_spans_a_strategy_owned_by_another_operator(
    session_factory, monkeypatch
):
    """The kill switch is platform-wide, not only the caller's own strategies."""
    pipeline = _FakeReductionPipeline(session_factory)
    async with _client(session_factory, monkeypatch, username="other") as client:
        other_id = await _create(client, name="ks-other-owner")
    _seed_projection(
        session_factory,
        strategy_id=other_id,
        instrument_id=EQ_ID,
        product="CNC",
        net_quantity=150,
    )
    other_job = _seed_job(
        session_factory, strategy_id=other_id, owner_id="app:other", status="queued"
    )
    _seed_catalog(session_factory)

    # The ADMIN triggers the kill switch; the other operator's strategy is still
    # stopped and flattened.
    async with _client(
        session_factory,
        monkeypatch,
        owner_action_reduction_plan_builder=_canned_reduction_builder(),
        owner_action_reduction_pipeline=pipeline,
    ) as client:
        response = await client.post(
            KILL_URL, json={"reason": "abort", "confirm": CONFIRM}
        )
        assert response.status_code == 200, response.text
        body = response.json()

    assert {row["strategy_id"] for row in body["jobs"]} == {other_id}
    assert body["jobs"][0]["job_id"] == other_job
    assert {row["strategy_id"] for row in body["strategies"]} == {other_id}
    assert body["strategies"][0]["status"] == "complete"
    assert len(pipeline.executed) == 1


def test_exposure_targets_keep_each_leg_when_a_hedge_nets_to_zero():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    StrategyPositionProjection.__table__.create(engine)
    OrderRequestStep.__table__.create(engine)
    factory = sessionmaker(bind=engine)

    with factory() as session:
        for instrument_id, token, quantity in (
            ("opt-short", 101, -75),
            ("opt-long", 102, 75),
        ):
            session.add(
                StrategyPositionProjection(
                    account_id="kite:A",
                    strategy_id="stg-roll",
                    execution_environment="live",
                    identity_kind="canonical",
                    identity_key=instrument_id,
                    product="NRML",
                    canonical_instrument_id=instrument_id,
                    instrument_token=token,
                    exchange="NFO",
                    tradingsymbol=instrument_id,
                    net_quantity=quantity,
                    projection_version=1,
                )
            )
        session.commit()

    assert strategy_exposure_targets(factory, ["stg-roll"]) == [
        {
            "strategy_id": "stg-roll",
            "account_id": "kite:A",
            "execution_environment": "live",
        }
    ]
    engine.dispose()


def test_a_flat_strategy_with_a_working_live_order_is_a_target():
    """An approved order still working at the broker can fill after the switch."""
    engine = create_engine("sqlite+pysqlite:///:memory:")
    StrategyPositionProjection.__table__.create(engine)
    OrderRequestStep.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    with factory() as session:
        for submission_id, strategy_id, state in (
            ("sub-1", "stg-working", "pending"),
            ("sub-2", "stg-done", "filled"),
        ):
            session.add(
                OrderRequestStep(
                    submission_id=submission_id, plan_id=f"plan-{submission_id}", step_no=1,
                    step_ref=f"plan-{submission_id}:1", strategy_id=strategy_id,
                    account_id="kite:A", execution_environment="live", state=state,
                )
            )
        session.commit()

    assert strategy_exposure_targets(factory, ["stg-working", "stg-done"]) == [
        {"strategy_id": "stg-working", "account_id": "kite:A", "execution_environment": "live"}
    ]
    engine.dispose()


@pytest.mark.asyncio
async def test_kill_switch_closes_manual_account_even_without_strategy_targets(session_factory, monkeypatch):
    from unittest.mock import AsyncMock

    account = _FlatAccount()
    close = AsyncMock(wraps=account.start_internal)
    account.start_internal = close
    async with _client(session_factory, monkeypatch, account_close_service=account) as client:
        response = await client.post(KILL_URL, json={"confirm": CONFIRM})
    assert response.status_code == 200
    assert close.await_count == 1
    assert response.json()["account_close"]["operation_id"] == "ac_fake"


@pytest.mark.asyncio
async def test_kill_switch_does_not_close_until_every_job_is_proven_stopped(session_factory, monkeypatch):
    """A launched job is unproven until the supervisor confirms cleanup, as Flatten requires."""
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock

    account = _FlatAccount()
    close = AsyncMock(wraps=account.start_internal)
    account.start_internal = close
    async with _client(session_factory, monkeypatch, account_close_service=account) as client:
        strategy_id = await _create(client, name="ks-unproven")
        job_id = _seed_job(session_factory, strategy_id=strategy_id, status="running",
                           handoff_at=datetime.now(timezone.utc))
        first = await client.post(KILL_URL, json={"confirm": CONFIRM})
        assert first.status_code == 200, first.text
        body = first.json()
        assert close.await_count == 0
        assert body["status"] != "complete"
        assert [row["job_id"] for row in body["waiting_on_jobs"]] == [job_id]

        # The supervisor confirms the process is gone; the next pass may close.
        with session_factory() as session:
            session.execute(text("UPDATE strategy_jobs SET status = 'stopped', "
                                 "process_cleanup_state = 'confirmed' WHERE id = :id"), {"id": job_id})
            session.commit()
        second = await client.post(KILL_URL, json={"confirm": CONFIRM})
        assert second.status_code == 200, second.text
    assert close.await_count == 1
    assert second.json()["waiting_on_jobs"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("claim_open", [False, True])
async def test_kill_switch_treats_a_long_expired_lease_as_stopped(session_factory, monkeypatch, claim_open):
    """A job fenced by a restart never gets supervisor cleanup proof; its expired lease is the proof."""
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock

    from backend.api.services import kill_switch as kill_switch_module

    monkeypatch.setattr(kill_switch_module, "has_open_claims", lambda _db, _account: claim_open)
    account = _FlatAccount()
    close = AsyncMock(wraps=account.start_internal)
    account.start_internal = close
    async with _client(session_factory, monkeypatch, account_close_service=account) as client:
        strategy_id = await _create(client, name="ks-dead-lease")
        job_id = _seed_job(session_factory, strategy_id=strategy_id, status="running",
                           handoff_at=datetime.now(timezone.utc) - timedelta(hours=2))
        expired = datetime.now(timezone.utc) - timedelta(seconds=kill_switch_module.DEAD_LEASE_GRACE_S + 60)
        with session_factory() as session:
            session.execute(text("UPDATE strategy_jobs SET lease_until = :at, account_scope = 'kite:TEST' "
                                 "WHERE id = :id"), {"at": expired, "id": job_id})
            session.commit()
        response = await client.post(KILL_URL, json={"confirm": CONFIRM})
        assert response.status_code == 200, response.text
    body = response.json()
    if claim_open:
        # An open write claim means an order may still be on its way: keep waiting.
        assert close.await_count == 0
        assert [(row["job_id"], row["state"]) for row in body["waiting_on_jobs"]] == [(job_id, "write_claim_open")]
    else:
        assert close.await_count == 1
        assert body["waiting_on_jobs"] == []


@pytest.mark.asyncio
async def test_kill_switch_resumes_a_paper_book_after_a_crash_before_its_flatten(session_factory, monkeypatch):
    """A key checkpointed as attempted with no Flatten operation is run again, not skipped."""
    from backend.api.services.kill_switch import KillSwitchService

    pipeline = _PerBookPipeline(session_factory)
    async with _client(session_factory, monkeypatch) as client:
        await _seed_paper_strategy_with_exposure(client, session_factory, "ks-crash")
    _seed_catalog(session_factory)
    state = dict(owner_action_reduction_plan_builder=_canned_reduction_builder(),
                 owner_action_reduction_pipeline=pipeline)

    async def crash(self, target, owner, reason):
        raise RuntimeError("process died after the checkpoint")

    with monkeypatch.context() as patch:
        patch.setattr(KillSwitchService, "_run", crash)
        async with _client(session_factory, monkeypatch, **state) as client:
            with pytest.raises(RuntimeError, match="process died"):
                await client.post(KILL_URL, json={"confirm": CONFIRM})
    assert pipeline.executed == []

    async with _client(session_factory, monkeypatch, **state) as client:
        response = await client.post(KILL_URL, json={"confirm": CONFIRM})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "complete", response.json()
    assert len(pipeline.executed) == 1

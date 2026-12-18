"""Owner-issued standing authorisation: mode, grants, policy evidence (Phase 2).

These are service-level tests over a real SQLite schema created from the ORM, so
the new tables, the check constraints and the partial unique index are exercised
rather than mocked. PostgreSQL adds the trigger-level guarantees (identity
immutability, no resurrection, a real row lock); those live in
``tests/integration/test_hosted_execution_authorization_postgres.py``.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from sqlalchemy import create_engine, inspect, select, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.strategies.admission import ActiveSharedFundingGrant, AdmissionService  # noqa: E402
from backend.strategies.execution_authorization import (  # noqa: E402
    AuthorizationInputError,
    AuthorizationKeyConflict,
    AuthorizationModeError,
    AuthorizationPolicyIncomplete,
    ExecutionAuthorizationService,
    GrantNotActive,
    GrantNotFound,
)
from backend.strategies.models import (  # noqa: E402
    HostedExecutionAudit,
    HostedExecutionGrant,
)
from backend.strategies.repository import SqlAlchemyStrategyRepository  # noqa: E402
from backend.workflows.repository import Base  # noqa: E402

OWNER = "app:admin"
ACCOUNT = "kite:paper"
NOW = datetime(2026, 9, 23, 9, 0, tzinfo=timezone.utc)


@pytest.fixture()
def factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield maker
    finally:
        engine.dispose()


@pytest.fixture()
def world(factory):
    repo = SqlAlchemyStrategyRepository(factory)
    strategy = repo.create_strategy(
        owner_id=OWNER,
        name="governed",
        description=None,
        execution_mode="paper",
        job_kind="finite",
        account_scope=ACCOUNT,
        max_duration_s=21600,
        progress_deadline_s=600,
        stale_exit_policy="exit_on_worker_stale",
    )
    version = repo.create_version(
        strategy_id=strategy.id,
        source="print('v1')",
        source_sha256="a" * 64,
        parameters_schema={"type": "object"},
        capabilities_snapshot={"schema_version": 1},
        created_by=OWNER,
    )
    version2 = repo.create_version(
        strategy_id=strategy.id,
        source="print('v2')",
        source_sha256="b" * 64,
        parameters_schema={"type": "object"},
        capabilities_snapshot={"schema_version": 1},
        created_by=OWNER,
    )
    service = ExecutionAuthorizationService(factory)
    return repo, strategy, version, version2, service


def _record_policy(factory, strategy_id, allocation=100000.0, **extra):
    return AdmissionService(session_factory=factory).upsert_policy(
        strategy_id=str(strategy_id),
        account_id=ACCOUNT,
        updated_by=OWNER,
        allocation_inr=allocation,
        **extra,
    )


def _audit_events(factory, strategy_id):
    with factory() as session:
        return [
            str(row.event)
            for row in session.execute(
                select(HostedExecutionAudit)
                .where(HostedExecutionAudit.strategy_id == str(strategy_id))
                .order_by(HostedExecutionAudit.audit_id)
            )
            .scalars()
            .all()
        ]


def test_new_tables_and_columns_exist_in_created_schema(factory):
    engine = factory().bind
    tables = set(inspect(engine).get_table_names())
    assert {
        "hosted_execution_grants",
        "hosted_execution_requests",
        "hosted_execution_audit",
    } <= tables
    assert "authorization_mode" in {
        column["name"] for column in inspect(engine).get_columns("hosted_strategies")
    }
    assert {"approval_pins", "approval_status", "approval_actor_kind", "approval_evidence"} <= {
        column["name"] for column in inspect(engine).get_columns("hosted_execution_requests")
    }
    assert "strategy_approvals" not in tables


def test_default_authorization_mode_is_approval_based(world):
    repo, strategy, _v1, _v2, service = world
    with repo.session_factory() as session:
        value = session.execute(
            text("SELECT authorization_mode FROM hosted_strategies WHERE id = :id"),
            {"id": strategy.id},
        ).scalar_one()
    assert value == "approval_based"
    assert service.authorization_mode(strategy.id) == "approval_based"


def test_autonomous_selection_alone_grants_nothing(world):
    _repo, strategy, _v1, _v2, service = world
    _record_policy(service.session_factory, strategy.id)
    result = service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    assert result["authorization_mode"] == "autonomous"
    status = service.status(OWNER, strategy.id)
    assert status["active_grant"] is None
    assert status["grant_usable"] is False
    assert "GRANT_REQUIRED" in status["blocking_reasons"]


def test_unknown_mode_is_refused_and_owner_scope_is_enforced(world):
    _repo, strategy, _v1, _v2, service = world
    with pytest.raises(AuthorizationInputError):
        service.set_mode(OWNER, strategy.id, "auto", actor=OWNER)
    with pytest.raises(GrantNotFound):
        service.set_mode("app:someone-else", strategy.id, "autonomous", actor="app:someone-else")
    with pytest.raises(GrantNotFound):
        service.status("app:someone-else", strategy.id)


def test_policy_hash_is_stable_and_moves_with_either_half(world):
    repo, strategy, _v1, _v2, service = world
    _record_policy(repo.session_factory, strategy.id, allocation=50000.0)
    first = service.policy_basis(OWNER, strategy.id)

    # A metadata change must not move the policy hash.
    repo.update_strategy(OWNER, strategy.id, description="notes")
    assert service.policy_basis(OWNER, strategy.id)["policy_hash"] == first["policy_hash"]

    # The admission half moves it.
    _record_policy(repo.session_factory, strategy.id, allocation=75000.0)
    tightened = service.policy_basis(OWNER, strategy.id)
    assert tightened["policy_hash"] != first["policy_hash"]

    # A policy-free strategy has no concrete basis at all.
    assert first["concrete"] is True

    # The mandatory run-protection half moves it too: a tightening is not a
    # hidden subset comparison - ANY change invalidates the grant.
    with repo.session_factory() as session:
        session.execute(
            text("UPDATE hosted_strategies SET stale_exit_policy = 'none' WHERE id = :id"),
            {"id": strategy.id},
        )
        session.commit()
    assert service.policy_basis(OWNER, strategy.id)["policy_hash"] != tightened["policy_hash"]


def test_grant_before_autonomous_mode_is_refused(world):
    repo, strategy, version, _v2, service = world
    _record_policy(repo.session_factory, strategy.id)
    with pytest.raises(AuthorizationModeError):
        service.issue_grant(
            OWNER,
            strategy.id,
            actor=OWNER,
            idempotency_key="grant-key-0001",
            version_id=version.id,
            execution_environment="paper",
        )


def test_grant_without_a_concrete_policy_is_refused(world):
    _repo, strategy, version, _v2, service = world
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    with pytest.raises(AuthorizationPolicyIncomplete):
        service.issue_grant(
            OWNER,
            strategy.id,
            actor=OWNER,
            idempotency_key="grant-key-0002",
            version_id=version.id,
            execution_environment="paper",
        )
    # An allocation of 0 is a real (and unspendable) limit, not a mandate.
    _record_policy(service.session_factory, strategy.id, allocation=0.0)
    with pytest.raises(AuthorizationPolicyIncomplete):
        service.issue_grant(
            OWNER,
            strategy.id,
            actor=OWNER,
            idempotency_key="grant-key-0003",
            version_id=version.id,
            execution_environment="paper",
        )


def test_grant_requires_an_owned_version(world):
    repo, strategy, version, _v2, service = world
    _record_policy(repo.session_factory, strategy.id)
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    with pytest.raises(AuthorizationInputError):
        service.issue_grant(
            OWNER,
            strategy.id,
            actor=OWNER,
            idempotency_key="grant-key-0004",
            version_id="ver_does_not_exist",
            execution_environment="paper",
        )
    with pytest.raises(GrantNotFound):
        service.issue_grant(
            "app:someone-else",
            strategy.id,
            actor="app:someone-else",
            idempotency_key="grant-key-0005",
            version_id=version.id,
            execution_environment="paper",
        )


def test_identical_repeat_is_idempotent_and_changed_content_conflicts(world):
    repo, strategy, version, version2, service = world
    _record_policy(repo.session_factory, strategy.id)
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    first = service.issue_grant(
        OWNER,
        strategy.id,
        actor=OWNER,
        idempotency_key="grant-key-1000",
        version_id=version.id,
        execution_environment="paper",
    )
    assert first["idempotent"] is False

    replay = service.issue_grant(
        OWNER,
        strategy.id,
        actor=OWNER,
        idempotency_key="grant-key-1000",
        version_id=version.id,
        execution_environment="paper",
    )
    assert replay["idempotent"] is True
    assert replay["grant"]["grant_id"] == first["grant"]["grant_id"]

    with pytest.raises(AuthorizationKeyConflict):
        service.issue_grant(
            OWNER,
            strategy.id,
            actor=OWNER,
            idempotency_key="grant-key-1000",
            version_id=version2.id,
            execution_environment="paper",
        )
    assert _audit_events(repo.session_factory, strategy.id) == ["mode_changed", "granted"]


def test_new_grant_supersedes_the_previous_active_grant(world):
    repo, strategy, version, _v2, service = world
    _record_policy(repo.session_factory, strategy.id)
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    first = service.issue_grant(
        OWNER,
        strategy.id,
        actor=OWNER,
        idempotency_key="grant-key-2000",
        version_id=version.id,
        execution_environment="paper",
    )
    _record_policy(
        repo.session_factory, strategy.id, allocation=200000.0, daily_loss_budget_inr=5000.0
    )
    second = service.issue_grant(
        OWNER,
        strategy.id,
        actor=OWNER,
        idempotency_key="grant-key-2001",
        version_id=version.id,
        execution_environment="paper",
    )
    old = service.get_grant(first["grant"]["grant_id"])
    assert old["status"] == "superseded"
    assert old["superseded_by"] == second["grant"]["grant_id"]
    assert old["supersession_reason"] == "replaced_by_new_grant"
    assert _audit_events(repo.session_factory, strategy.id) == [
        "mode_changed",
        "granted",
        "superseded",
        "granted",
    ]

    # ONE active grant per (strategy, account, environment): the partial unique
    # index is what makes that a database fact.
    with repo.session_factory() as session:
        active = (
            session.execute(
                select(HostedExecutionGrant).where(
                    HostedExecutionGrant.strategy_id == strategy.id,
                    HostedExecutionGrant.status == "active",
                )
            )
            .scalars()
            .all()
        )
    assert len(active) == 1


def test_replay_of_a_revoked_key_never_resurrects_the_grant(world):
    repo, strategy, version, _v2, service = world
    _record_policy(repo.session_factory, strategy.id)
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    issued = service.issue_grant(
        OWNER,
        strategy.id,
        actor=OWNER,
        idempotency_key="grant-key-3000",
        version_id=version.id,
        execution_environment="paper",
    )
    grant_id = issued["grant"]["grant_id"]
    service.revoke_grant(OWNER, strategy.id, actor=OWNER, reason="operator stop", grant_id=grant_id)

    replay = service.issue_grant(
        OWNER,
        strategy.id,
        actor=OWNER,
        idempotency_key="grant-key-3000",
        version_id=version.id,
        execution_environment="paper",
    )
    assert replay["idempotent"] is True
    assert replay["grant"]["grant_id"] == grant_id
    assert replay["grant"]["status"] == "revoked"
    assert service.active_grant(strategy.id) is None

    with pytest.raises(GrantNotActive):
        service.revoke_grant(OWNER, strategy.id, actor=OWNER, grant_id=grant_id)


def test_changing_mode_back_to_approval_based_supersedes_the_grant(world):
    repo, strategy, version, _v2, service = world
    _record_policy(repo.session_factory, strategy.id)
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    issued = service.issue_grant(
        OWNER,
        strategy.id,
        actor=OWNER,
        idempotency_key="grant-key-4000",
        version_id=version.id,
        execution_environment="paper",
    )
    service.set_mode(OWNER, strategy.id, "approval_based", actor=OWNER, reason="back to review")
    assert service.get_grant(issued["grant"]["grant_id"])["status"] == "superseded"
    status = service.status(OWNER, strategy.id)
    assert status["authorization_mode"] == "approval_based"
    assert status["active_grant"] is None
    assert "AUTHORIZATION_MODE_NOT_AUTONOMOUS" in status["blocking_reasons"]


# ---------------------------------------------------------------------------
# execution-time evaluation
# ---------------------------------------------------------------------------


def _autonomous_grant(world, *, key, version):
    repo, strategy, _v1, _v2, service = world
    _record_policy(repo.session_factory, strategy.id)
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    return service.issue_grant(
        OWNER,
        strategy.id,
        actor=OWNER,
        idempotency_key=key,
        version_id=version.id,
        execution_environment="paper",
        now=NOW,
    )


def _evaluate(world, service, grant, **overrides):
    _repo, strategy, version, _v2, _svc = world
    payload = {
        "strategy_id": strategy.id,
        "mode": "autonomous",
        "account_id": ACCOUNT,
        "environment": "paper",
        "version_id": version.id,
        "source_sha256": version.source_sha256,
        # The caller always passes the CURRENT policy hash, exactly as the
        # request service does at dispatch-claim time; the grant's recorded hash
        # is what it is compared against.
        "policy_hash": service.policy_basis(OWNER, strategy.id)["policy_hash"],
        "grant_id": grant["grant"]["grant_id"],
        "now": NOW,
    }
    payload.update(overrides)
    return service.evaluate(**payload)


def test_uncovered_version_needs_consent_in_the_issued_grant(world):
    repo, strategy, _, _, service = world
    policy = {"naked_permitted": True, "allowed_structure_families": ["short_single"]}
    version = repo.create_version(
        strategy_id=strategy.id, source="print('v3')", source_sha256="c" * 64,
        parameters_schema={"type": "object"}, capabilities_snapshot={"schema_version": 1},
        created_by=OWNER, risk_policy=policy,
    )
    grant = _autonomous_grant(world, key="uncovered-scope", version=version)
    scope = grant["grant"]["policy_snapshot"]["uncovered_option_scope"]
    assert scope == {"version_id": version.id, "risk_policy": policy}
    pinned = {"version_id": version.id, "source_sha256": version.source_sha256}
    assert _evaluate(world, service, grant, **pinned)["authorized"]

    # Recreate the snapshot format recorded before the explicit scope existed.
    with repo.session_factory.begin() as session:
        row = session.get(HostedExecutionGrant, grant["grant"]["grant_id"])
        row.policy_snapshot = {k: v for k, v in row.policy_snapshot.items() if k != "uncovered_option_scope"}
        row.policy_hash = service.policy_hash_for(row.policy_snapshot)
    assert _evaluate(world, service, grant, **pinned)["refusal_code"] == "GRANT_POLICY_CHANGED"


def test_evaluate_authorizes_only_the_exact_bound_work(world):
    repo, strategy, version, version2, service = world
    grant = _autonomous_grant(world, key="grant-key-5000", version=version)
    good = _evaluate(world, service, grant)
    assert good["authorized"] is True
    assert good["grant"]["grant_id"] == grant["grant"]["grant_id"]

    assert (
        _evaluate(world, service, grant, mode="approval_based")["refusal_code"]
        == "AUTHORIZATION_MODE_NOT_AUTONOMOUS"
    )
    # changed code version, then a changed source hash
    assert (
        _evaluate(world, service, grant, version_id=version2.id)["refusal_code"]
        == "GRANT_VERSION_MISMATCH"
    )
    assert (
        _evaluate(world, service, grant, source_sha256="c" * 64)["refusal_code"]
        == "GRANT_SOURCE_CHANGED"
    )
    # changed policy - a tightening included
    _record_policy(repo.session_factory, strategy.id, allocation=12345.0)
    assert _evaluate(world, service, grant)["refusal_code"] == "GRANT_POLICY_CHANGED"


def test_evaluate_refuses_other_accounts_and_revoked_grants(world):
    _repo, strategy, version, _v2, service = world
    grant = _autonomous_grant(world, key="grant-key-6000", version=version)
    assert (
        _evaluate(world, service, grant, account_id="kite:other")["refusal_code"]
        == "GRANT_ACCOUNT_MISMATCH"
    )
    assert (
        _evaluate(world, service, grant, environment="live")["refusal_code"]
        == "GRANT_ACCOUNT_MISMATCH"
    )

    service.revoke_grant(OWNER, strategy.id, actor=OWNER, grant_id=grant["grant"]["grant_id"])
    assert _evaluate(world, service, grant)["refusal_code"] == "GRANT_REVOKED"
    # A revocation is evaluated at the moment of use, not only at issue.
    assert (
        _evaluate(world, service, grant, now=NOW + timedelta(days=30))["refusal_code"]
        == "GRANT_REVOKED"
    )


def test_expired_grant_is_refused(world):
    _repo, strategy, version, _v2, service = world
    _record_policy(service.session_factory, strategy.id)
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    issued = service.issue_grant(
        OWNER,
        strategy.id,
        actor=OWNER,
        idempotency_key="grant-key-7000",
        version_id=version.id,
        execution_environment="paper",
        expires_at=NOW + timedelta(hours=1),
        now=NOW,
    )
    assert _evaluate(world, service, issued, now=NOW + timedelta(minutes=30))["authorized"] is True
    later = _evaluate(world, service, issued, now=NOW + timedelta(hours=2))
    assert later["authorized"] is False
    assert later["refusal_code"] == "GRANT_EXPIRED"

    # An expiry in the past is refused at issue time rather than stored.
    with pytest.raises(AuthorizationInputError):
        service.issue_grant(
            OWNER,
            strategy.id,
            actor=OWNER,
            idempotency_key="grant-key-7001",
            version_id=version.id,
            execution_environment="paper",
            expires_at=NOW - timedelta(minutes=1),
            now=NOW,
        )


def test_environment_vocabulary_is_enforced(world):
    _repo, strategy, version, _v2, service = world
    _record_policy(service.session_factory, strategy.id)
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    with pytest.raises(AuthorizationInputError):
        service.issue_grant(
            OWNER,
            strategy.id,
            actor=OWNER,
            idempotency_key="grant-key-8000",
            version_id=version.id,
            execution_environment="prod",
        )


def test_live_grant_is_refused_while_hosted_live_is_disabled(world, monkeypatch):
    _repo, strategy, version, _v2, service = world
    _record_policy(service.session_factory, strategy.id)
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    monkeypatch.delenv("HOSTED_LIVE_ENABLED", raising=False)
    with pytest.raises(Exception) as info:
        service.issue_grant(
            OWNER,
            strategy.id,
            actor=OWNER,
            idempotency_key="grant-key-9000",
            version_id=version.id,
            execution_environment="live",
        )
    assert "LIVE_DISABLED" in str(info.value.as_detail())


def test_shared_options_requires_explicit_code_grant_and_preserves_individual_limits(world):
    repo, strategy, first, _, service = world
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    pool = {"policy_version": 1, "trading_budget_inr": 10000.0,
            "investing_reserve_inr": 2000.0, "cash_buffer_inr": 500.0}
    version = repo.create_version(
        strategy_id=strategy.id, source="print('spread')", source_sha256="d" * 64,
        parameters_schema={"type": "object"}, capabilities_snapshot={"schema_version": 1},
        created_by=OWNER, risk_policy={"allowed_structure_families": ["vertical_spread"]},
    )

    def issue(funding, pinned=version):
        return service.issue_grant(
            OWNER, strategy.id, actor=OWNER, idempotency_key="shared-grant",
            version_id=pinned.id, execution_environment="paper", now=NOW, shared_options_funding=funding,
        )

    with pytest.raises(AuthorizationPolicyIncomplete):
        issue(None)
    with pytest.raises(AuthorizationInputError):
        issue(pool, first)
    with pytest.raises(AuthorizationInputError):
        issue({**pool, "cash_buffer_inr": float("nan")})
    grant = issue(pool)
    snapshot = grant["grant"]["policy_snapshot"]
    assert snapshot["shared_options_funding"] == {**pool, "account_id": ACCOUNT, "execution_environment": "paper"}
    assert issue(pool)["idempotent"]
    pins = {"version_id": version.id, "source_sha256": version.source_sha256}
    assert _evaluate(world, service, grant, **pins)["authorized"]
    _record_policy(repo.session_factory, strategy.id, allocation=None, daily_loss_budget_inr=0)
    assert _evaluate(world, service, grant, **pins)["refusal_code"] == "GRANT_POLICY_CHANGED"
    with pytest.raises(AuthorizationPolicyIncomplete):
        issue(pool)


def test_account_funding_binds_the_split_but_preserves_the_allocated_grant(world):
    from backend.strategies.shared_options import funding_policies, shared_grants

    repo, strategy, version, _, service = world
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    split = dict(policy_version=1, trading_budget_inr=50000, investing_reserve_inr=20000, cash_buffer_inr=500)
    args = dict(actor=OWNER, idempotency_key="individual-split", version_id=version.id,
                execution_environment="paper", now=NOW, account_funding=split)
    with pytest.raises(AuthorizationPolicyIncomplete):
        service.issue_grant(OWNER, strategy.id, **args)
    _record_policy(repo.session_factory, strategy.id, allocation=12000)
    with pytest.raises(AuthorizationInputError):
        service.issue_grant(OWNER, strategy.id, **args, shared_options_funding=split)
    grant = service.issue_grant(OWNER, strategy.id, **args)
    snapshot = grant["grant"]["policy_snapshot"]
    assert snapshot["admission"]["allocation_inr"] == 12000
    assert snapshot["account_funding"] == dict(split, account_id=ACCOUNT, execution_environment="paper")
    assert _evaluate(world, service, grant)["authorized"]
    with repo.session_factory() as db:
        assert not shared_grants(db, ACCOUNT, "paper")
        assert not funding_policies(db, ACCOUNT, "live")
        assert funding_policies(db, ACCOUNT, "paper") == {strategy.id: snapshot["account_funding"]}
    _record_policy(repo.session_factory, strategy.id, allocation=15000)
    assert not _evaluate(world, service, grant)["authorized"]


def test_clearing_individual_limits_cannot_reactivate_a_shared_grant(world):
    repo, strategy, _, _, service = world
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    version = repo.create_version(
        strategy_id=strategy.id, source="print('spread')", source_sha256="d" * 64,
        parameters_schema={}, capabilities_snapshot={}, created_by=OWNER,
        risk_policy={"allowed_structure_families": ["vertical_spread"]},
    )
    _record_policy(repo.session_factory, strategy.id, allocation=None)
    grant = service.issue_grant(
        OWNER, strategy.id, actor=OWNER, idempotency_key="shared-clear-guard", version_id=version.id,
        execution_environment="paper", now=NOW,
        shared_options_funding={"policy_version": 1, "trading_budget_inr": 10000,
                                "investing_reserve_inr": 0, "cash_buffer_inr": 0},
    )["grant"]
    _record_policy(repo.session_factory, strategy.id, allocation=5000)
    blocked = service.status(OWNER, strategy.id, now=NOW)
    assert blocked["shared_options_version_ids"] == [str(version.id)]
    assert blocked["policy_hash"] != grant["policy_hash"] and not blocked["grant_usable"]
    with pytest.raises(ActiveSharedFundingGrant):
        _record_policy(repo.session_factory, strategy.id, allocation=None, updated_fields={"allocation_inr"})
    assert service.status(OWNER, strategy.id, now=NOW)["policy_hash"] == blocked["policy_hash"]
    service.revoke_grant(OWNER, strategy.id, actor=OWNER, grant_id=grant["grant_id"])
    cleared = _record_policy(repo.session_factory, strategy.id, allocation=None, updated_fields={"allocation_inr"})
    assert cleared["allocation_inr"] is None
    assert service.status(OWNER, strategy.id, now=NOW)["active_grant"] is None


def test_setup_loss_stop_requires_explicit_grant_and_pinned_threshold(world, monkeypatch):
    _, strategy, version, _, service = world
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    monkeypatch.setenv("HOSTED_LIVE_ENABLED", "true")
    params = dict(actor=OWNER, idempotency_key="stop-v1-key", version_id=version.id, execution_environment="live")
    _record_policy(service.session_factory, strategy.id)
    with pytest.raises(AuthorizationInputError):
        service.issue_grant(OWNER, strategy.id, **params, setup_loss_stop=True)
    _record_policy(service.session_factory, strategy.id, daily_loss_budget_inr=0)
    granted = service.issue_grant(OWNER, strategy.id, **params, setup_loss_stop=True)["grant"]
    assert granted["policy_snapshot"]["setup_loss_stop"] == {"policy_version": 1, "exit_product": "MIS"}
    assert service.policy_basis(OWNER, strategy.id)["policy_hash"] == granted["policy_hash"]
    with pytest.raises(AuthorizationKeyConflict):
        service.issue_grant(OWNER, strategy.id, **params)
    legacy = service.issue_grant(OWNER, strategy.id, **{**params, "idempotency_key": "replacement-stop"})["grant"]
    assert "setup_loss_stop" not in legacy["policy_snapshot"]


def test_restart_uses_matching_grant_and_policy_across_environments(world, monkeypatch):
    from types import SimpleNamespace

    from backend.strategies.models import HostedStrategy
    from backend.strategies.session_restart import authorized

    repo, strategy, version, _, service = world
    _record_policy(repo.session_factory, strategy.id, daily_loss_budget_inr=3000)
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    monkeypatch.setenv("HOSTED_LIVE_ENABLED", "true")
    monkeypatch.setenv("HOSTED_PAPER_SESSION_RESTART", "1")
    monkeypatch.setenv("HOSTED_LIVE_SESSION_RESTART", "1")
    for offset, mode in enumerate(("paper", "live")):
        grant = service.issue_grant(
            OWNER, strategy.id, actor=OWNER, version_id=version.id,
            execution_environment=mode, idempotency_key=f"restart-{mode}",
            now=NOW + timedelta(minutes=offset),
        )["grant"]
    monkeypatch.setenv("HOSTED_LIVE_SESSION_RESTART_STRATEGIES", grant["canonical_strategy_id"])
    job = SimpleNamespace(
        strategy_id=grant["canonical_strategy_id"], version_id=version.id, owner_id=OWNER,
        account_scope=ACCOUNT, created_at=(NOW + timedelta(minutes=2)).replace(tzinfo=None),
        execution_mode="paper",
    )
    with repo.session_factory() as db:
        hosted = db.get(HostedStrategy, strategy.id)
        rows = {row.execution_environment: row for row in db.scalars(select(HostedExecutionGrant))}
        assert rows["paper"].status == "superseded" and not authorized(repo, db, hosted, job)
        # Model a historical database with one active row per environment.
        paper = rows["paper"]
        paper.status = "active"
        paper.superseded_by = paper.superseded_at = paper.supersession_reason = None
        db.flush()
        assert authorized(repo, db, hosted, job)
        job.execution_mode = "live"
        assert authorized(repo, db, hosted, job)
        live = rows["live"]
        live.policy_snapshot = {**live.policy_snapshot, "setup_loss_stop": {"policy_version": 1, "exit_product": "MIS"}}
        live.policy_hash = service.policy_hash_for(live.policy_snapshot)
        db.flush()
        assert not authorized(repo, db, hosted, job)
        job.execution_mode = "paper"
        assert authorized(repo, db, hosted, job)


@pytest.mark.parametrize("budget", [0, 3000])
def test_new_bounded_code_grant_requires_explicit_daily_limit_clear(world, monkeypatch, budget):
    repo, strategy, _, _, service = world
    service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
    version = repo.create_version(
        strategy_id=strategy.id, source="print('spread')", source_sha256="d" * 64,
        parameters_schema={}, capabilities_snapshot={}, created_by=OWNER,
        risk_policy={"allowed_structure_families": ["vertical_spread"], "max_loss_inr": 10000},
    )
    _record_policy(repo.session_factory, strategy.id, daily_loss_budget_inr=budget)

    def issue(key):
        return service.issue_grant(
            OWNER, strategy.id, actor=OWNER, idempotency_key=key, version_id=version.id,
            execution_environment="paper", now=NOW,
        )

    # Reproduce a pre-migration grant with an owner's original ceiling.
    with monkeypatch.context() as patch:
        patch.setattr(service, "_shared_options_versions", lambda *args: [])
        original = issue("legacy-bounded")
    assert issue("legacy-bounded")["idempotent"]
    with pytest.raises(AuthorizationPolicyIncomplete) as error:
        issue("fresh-bounded")
    assert "explicitly clear" in error.value.detail["message"]
    assert service.get_grant(original["grant"]["grant_id"])["status"] == "active"
    assert service.policy_basis(OWNER, strategy.id)["policy_snapshot"]["admission"]["daily_loss_budget_inr"] == budget
    _record_policy(repo.session_factory, strategy.id, daily_loss_budget_inr=None, updated_fields={"daily_loss_budget_inr"})
    fresh = issue("fresh-bounded")
    assert fresh["grant"]["policy_snapshot"]["admission"]["daily_loss_budget_inr"] is None

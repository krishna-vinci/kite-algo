"""Hosted session decisions. A committed row is its own proposal delivery outbox."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager, nullcontext
from datetime import date, datetime
from functools import lru_cache
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from backend.api.schemas.proposals import ProposalSubmitRequest

_SCOPE = """owner_id=:owner_id AND strategy_id=:strategy_id AND account_id=:account_id
            AND execution_environment=:execution_environment"""
_SCHEMA = 1

# Reuse immutable statement templates on the per-tick path. Arguments,
# sessions, authority and query results remain local to each transaction.
_statement = lru_cache(maxsize=24)(text)


class Checkpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    strategy_run_id: str = Field(min_length=1, max_length=255)
    schema_version: Literal[1] = 1


class Begin(Checkpoint):
    trigger_key: str = Field(pattern=r"^[!-~]{1,256}$")
    snapshot: dict[str, Any]
    watermark: dict[str, Any]


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    target_kind: Literal["single_instrument", "target_weights", "intent_bundle", "target_futures", "option_structure"]
    payload: dict[str, Any]


class Commit(Checkpoint):
    evaluation_id: str = Field(min_length=1, max_length=255)
    trigger_key: str = Field(pattern=r"^[!-~]{1,256}$")
    revision: int = Field(ge=0)
    lease_epoch: int = Field(gt=0)
    next_state: dict[str, Any]
    proposal: Proposal | None  # An explicit null is the no-op decision.


def _reject(reason: str):
    raise HTTPException(status_code=409, detail={"rejection_reason": reason})


def _json(value, limit=65536):
    try:
        encoded = json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        if len(encoded.encode()) > limit or "\\u0000" in encoded:
            _reject("DECISION_DATA_INVALID")
        return encoded
    except (ValueError, TypeError, RecursionError):
        _reject("DECISION_DATA_INVALID")


def _check_cursor(previous, current):
    if not current:
        _reject("DECISION_CURSOR_INVALID")
    if "slot" in current:
        slot = current["slot"]
        if type(slot) is not int or slot < 0 or slot < previous.get("slot", 0):
            _reject("DECISION_CURSOR_REGRESSION")
    before = previous.get("cursors", {})
    after = current.get("cursors", {})
    if not isinstance(after, dict) or not before.keys() <= after.keys():
        _reject("DECISION_CURSOR_INVALID")
    for shard, point in after.items():
        if (
            not isinstance(point, list) or len(point) != 2 or not isinstance(point[0], str)
            or not point[0] or type(point[1]) is not int or point[1] <= 0
        ):
            _reject("DECISION_CURSOR_INVALID")
        # The ordered reader checks continuity before filtering out unrelated symbols.
        if shard in before and (point[0] != before[shard][0] or point[1] < before[shard][1]):
            _reject("DECISION_CURSOR_REGRESSION")
    if before and before == after:
        _reject("DECISION_CURSOR_NOT_ADVANCED")


@contextmanager
def legacy_session_guard(factory, strategy_id: str, evaluation_id: str, *, ledger=None):
    """Prevent a direct proposal racing a reserved ID, including a committed no-op."""
    match = re.fullmatch(r"session:([^:]+:\d{4}-\d{2}-\d{2}):\d+", evaluation_id)
    if not match:
        yield
        return
    database = ledger._locked() if ledger is not None else factory()
    with database as db, (nullcontext() if ledger is not None else db.begin()):
        if db.get_bind().dialect.name == "postgresql":
            args = {"strategy": strategy_id, "occurrence": match[1]}
            if ledger is None:
                db.execute(text("SELECT id FROM public.hosted_strategies WHERE id=:strategy FOR NO KEY UPDATE"), args)
            elif ledger.job.attempt > 1:
                _reject("SESSION_DECISION_LEDGER_REQUIRED")
            if db.scalar(text("""
                SELECT 1 FROM public.hosted_session_decisions
                WHERE strategy_id=:strategy AND occurrence_key=:occurrence LIMIT 1
            """), args):
                _reject("SESSION_DECISION_LEDGER_REQUIRED")
        yield


class SessionDecisions:
    def __init__(self, factory, job, token_id, nonce):
        self.factory = factory
        self.job = job
        self.token_id = token_id
        self.nonce = nonce
        self.scope = dict(
            strategy_id=job.strategy_id, owner_id=job.owner_id, account_id=job.account_scope,
            execution_environment=job.execution_mode, job_id=job.id, run_id=job.run_id,
            version_id=job.version_id, occurrence_key=job.occurrence_key,
            lease_epoch=job.lease_epoch, attempt=job.attempt,
        )

    @contextmanager
    def _locked(self):
        # Serialize the setup even before its first decision. Re-read the attempt,
        # binding, credential and nonce under lock after the HTTP authorization.
        with self.factory() as db, db.begin():
            bound = db.execute(_statement("""
                WITH authority AS MATERIALIZED (
                    SELECT j.identity_json, j.lease_until, r.worker_session_nonce, t.expires_at
                    FROM public.hosted_strategies h
                    JOIN public.strategy_jobs j ON j.strategy_id=h.id AND j.owner_id=h.owner_id
                    JOIN public.algo_worker_runs r ON r.strategy_run_id=j.run_id AND r.token_id=j.token_id
                    JOIN public.algo_worker_tokens t ON t.token_id=r.token_id
                    JOIN public.strategy_run_bindings b ON b.strategy_run_id=j.run_id
                    WHERE h.id=:strategy_id AND h.owner_id=:owner_id AND h.status='active'
                      AND j.id=:job_id AND j.version_id=:version_id AND j.occurrence_key=:occurrence_key
                      AND j.lease_epoch=:lease_epoch AND j.attempt=:attempt AND j.token_id=:token_id
                      AND j.lease_owner=:lease_owner AND j.run_id=:run_id AND j.status IN ('starting','running') AND j.desired_state='started'
                      AND j.account_scope=:account_id AND j.execution_mode=:execution_environment
                      AND r.template_id=h.template_id AND r.status='open' AND r.account_scope=j.account_scope
                      AND r.execution_mode=j.execution_mode AND t.status='active'
                      AND jsonb_exists(t.allowed_actions, 'proposals:submit')
                      AND b.strategy_id=h.id AND b.owner_id=h.owner_id AND b.account_id=j.account_scope
                      AND b.execution_environment=j.execution_mode AND b.binding_source='hosted_job'
                    FOR NO KEY UPDATE OF h, j, r, t, b
                )
                SELECT authority.*, clock_timestamp() AS locked_at FROM authority
            """), {**self.scope, "token_id": self.token_id, "lease_owner": self.job.lease_owner}).mappings().one_or_none()
            # Read the database clock after the row locks, including time
            # spent waiting behind another decision or credential rotation.
            if not bound:
                _reject("DECISION_AUTHORITY_LOST")
            now = bound.locked_at
            if (
                not self.nonce or bound.worker_session_nonce != self.nonce
                or not bound.lease_until or bound.lease_until <= now
                or (bound.expires_at and bound.expires_at <= now)
            ):
                _reject("DECISION_AUTHORITY_LOST")
            identity = bound.identity_json
            occurrence = self.scope["occurrence_key"]
            try:
                day = date.fromisoformat(identity["session_date"])
                schedule = identity["schedule_id"]
                valid = (
                    identity["evaluation_kind"] == "session_occurrence"
                    and schedule and ":" not in schedule and occurrence == f"{schedule}:{day.isoformat()}"
                    and identity["occurrence_key"] == occurrence
                    and identity["evaluation_id"] == f"session:{occurrence}:0"
                    and datetime.fromisoformat(identity["due_at"]) <= now < datetime.fromisoformat(identity["stop_at"])
                )
            except (ValueError, KeyError, TypeError):
                valid = False
            if not valid:
                _reject("DECISION_SESSION_REQUIRED")
            yield db

    def _latest(self, db, *, checkpoint=False):
        # The next trigger only needs the cursor and state. Do not decode
        # the previous market snapshot, proposal and receipt on every tick.
        fields = ("*" if checkpoint else """
            schema_version, version_id, owner_id, strategy_id, account_id, execution_environment,
            job_id, run_id, occurrence_key, lease_epoch, attempt, status, sequence, revision,
            watermark, next_state
        """)
        row = db.execute(_statement(f"""
            SELECT {fields} FROM public.hosted_session_decisions WHERE {_SCOPE}
            ORDER BY revision DESC LIMIT 1
        """), self.scope).mappings().first()
        if row and (row.schema_version != _SCHEMA or (
                row.version_id != self.job.version_id and not self._paper_successor(db, row))):
            _reject("DECISION_STATE_MIGRATION_REQUIRED")
        if row and (row.occurrence_key == self.job.occurrence_key or row.status in ("pending", "claimed")):
            # Only the checkpoint can cross a proven retry. Writes and trigger
            # replays still require their exact original lease and attempt.
            if self._completed_predecessor(db, row):
                return row
            self._verify_binding(row)
        return row

    def _paper_successor(self, db, row):
        """Carry state forward only for the reviewed Practice portfolio upgrade.

        The new job still proves its own binding and grant. No prior decision,
        trigger or request becomes replayable. The worker checks the actual book
        against both snapshots before using the inherited state.
        """
        if (self.job.execution_mode != "paper" or row.status not in ("noop", "delivered")
                or row.occurrence_key == self.job.occurrence_key or row.job_id == self.job.id):
            return False
        from backend.strategies import portfolio_versions

        return bool(db.scalar(_statement("""
            SELECT 1 FROM public.strategy_jobs j
            JOIN public.hosted_strategy_versions old ON old.id=j.version_id
            JOIN public.hosted_strategy_versions successor ON successor.strategy_id=old.strategy_id
            JOIN public.hosted_execution_grants g ON g.version_id=successor.id
            WHERE j.id=:prior_job AND j.version_id=:prior_version AND j.run_id=:prior_run
              AND j.owner_id=:owner_id AND j.strategy_id=:strategy_id AND j.account_scope=:account_id
              AND j.execution_mode='paper' AND j.status='stopped' AND j.reconciled_at IS NOT NULL
              AND old.strategy_id=:strategy_id AND old.source_sha256=:original
              AND successor.id=:version_id AND successor.source_sha256=:monthly
              AND g.owner_id=:owner_id AND g.strategy_id=:strategy_id AND g.account_id=:account_id
              AND g.execution_environment='paper' AND g.source_sha256=:monthly AND g.status='active'
              AND (g.expires_at IS NULL OR g.expires_at>now())
              AND NOT EXISTS (
                  SELECT FROM public.hosted_execution_requests r
                  WHERE r.strategy_id=:strategy_id AND r.execution_environment='paper'
                    AND (r.status NOT IN ('executed','rejected','refused')
                         OR r.hold_status IN ('active','renewed','action_required')))
        """), {**self.scope, "prior_job": row.job_id, "prior_run": row.run_id,
               "prior_version": row.version_id, "original": portfolio_versions.ORIGINAL,
               "monthly": portfolio_versions.MONTHLY}))

    def _completed_predecessor(self, db, row):
        if row.attempt + 1 != self.job.attempt or row.lease_epoch + 1 != self.job.lease_epoch:
            return False
        from backend.strategies.session_restart import predecessor

        return (row.status in ("noop", "delivered") and row.schema_version == _SCHEMA
                and all(row[k] == v for k, v in self.scope.items() if k not in ("attempt", "lease_epoch"))
                and predecessor(db, self.job))

    def _verify_binding(self, row):
        if row and (row.schema_version != _SCHEMA or row.version_id != self.job.version_id):
            _reject("DECISION_STATE_MIGRATION_REQUIRED")
        if not row or any(row[k] != v for k, v in self.scope.items()):
            _reject("DECISION_BINDING_MISMATCH")

    def checkpoint(self):
        with self._locked() as db:
            row = self._latest(db, checkpoint=True)
            pending = row if row and row.status in ("claimed", "pending") else None
            if row and row.status == "claimed":
                row = db.execute(_statement(f"""
                    SELECT * FROM public.hosted_session_decisions WHERE {_SCOPE} AND revision=:prior
                """), {**self.scope, "prior": row.revision - 1}).mappings().first()
            return {
                "revision": row.revision + 1 if row else 0,
                "state": row.next_state if row else {},
                "watermark": row.watermark if row and row.occurrence_key == self.job.occurrence_key else {},
                "pending_trigger": pending.trigger_key if pending else None,
                "pending_snapshot": pending.snapshot if pending else None,
                "pending_watermark": pending.watermark if pending else None,
            }

    def begin(self, body: Begin):
        snapshot, watermark = _json(body.snapshot, 262144), _json(body.watermark, 8192)
        data = body.snapshot.get("input", body.snapshot)
        reconstruct = body.trigger_key.startswith("rebuild:")
        replayed = data.get("replayed", False) if isinstance(data, dict) else False
        if replayed is not reconstruct:
            _reject("DECISION_REPLAY_INPUT")
        with self._locked() as db:
            args = {**self.scope, "trigger_key": body.trigger_key}
            existing = db.execute(_statement(f"""
                SELECT * FROM public.hosted_session_decisions WHERE {_SCOPE}
                  AND occurrence_key=:occurrence_key AND trigger_key=:trigger_key
            """), args).mappings().first()
            if existing:
                if self._completed_predecessor(db, existing):
                    _reject("DECISION_PREDECESSOR_COMPLETED")
                self._verify_binding(existing)
                if _json(existing.snapshot, 262144) != snapshot or _json(existing.watermark, 8192) != watermark:
                    _reject("DECISION_INPUT_CONFLICT")
                return existing

            # A changed schedule can introduce a second occurrence for the
            # same intended investment period. The setup lock also guards
            # this cross-occurrence lookup, even before the first commit.
            if re.fullmatch(r"(?:weekly:[0-9]{4}-W[0-9]{2}|monthly:[0-9]{4}-[0-9]{2})", body.trigger_key):
                status = db.scalar(_statement(f"""
                    SELECT status FROM public.hosted_session_decisions WHERE {_SCOPE}
                      AND trigger_key=:trigger_key
                    ORDER BY (status IN ('noop','delivered')), revision DESC LIMIT 1
                """), args)
                if status in ("noop", "delivered"):
                    _reject("DECISION_PERIOD_ALREADY_COMPLETED")
                if status is not None:
                    _reject("DECISION_PERIOD_ALREADY_CLAIMED")
            last = self._latest(db)
            if last and last.status in ("claimed", "pending"):
                _reject("DECISION_BACKPRESSURE")
            same_session = last and last.occurrence_key == self.job.occurrence_key
            if not same_session and db.scalar(_statement("""
                SELECT 1 FROM public.strategy_plans WHERE strategy_id=:strategy_id
                  AND starts_with(evaluation_id, 'session:' || :occurrence_key || ':') LIMIT 1
            """), args):
                _reject("SESSION_LEGACY_PROPOSAL_EXISTS")
            _check_cursor(last.watermark if same_session else {}, body.watermark)
            sequence = last.sequence + 1 if same_session else 0
            return db.execute(_statement("""
                INSERT INTO public.hosted_session_decisions (
                    owner_id, strategy_id, account_id, execution_environment, occurrence_key,
                    trigger_key, evaluation_id, job_id, run_id, version_id, lease_epoch, attempt,
                    revision, sequence, schema_version, snapshot, watermark, state_before, status
                ) VALUES (
                    :owner_id, :strategy_id, :account_id, :execution_environment, :occurrence_key,
                    :trigger_key, :evaluation_id, :job_id, :run_id, :version_id, :lease_epoch, :attempt,
                    :revision, :sequence, :schema_version, CAST(:snapshot AS jsonb),
                    CAST(:watermark AS jsonb), CAST(:state AS jsonb), 'claimed'
                ) RETURNING *
            """), {
                **args, "evaluation_id": f"session:{self.job.occurrence_key}:{sequence}",
                "sequence": sequence, "revision": last.revision + 1 if last else 0,
                "schema_version": _SCHEMA, "snapshot": snapshot, "watermark": watermark,
                "state": _json(last.next_state if last else {}),
            }).mappings().one()

    def _find(self, db, evaluation_id):
        row = db.execute(_statement(f"""
            SELECT * FROM public.hosted_session_decisions WHERE {_SCOPE} AND evaluation_id=:evaluation_id
        """), {**self.scope, "evaluation_id": evaluation_id}).mappings().first()
        self._verify_binding(row)
        return row

    def commit(self, body: Commit):
        proposal = body.proposal.model_dump() if body.proposal else None
        state = _json(body.next_state)
        encoded = _json(proposal, 262144) if proposal else None
        digest = hashlib.sha256(_json(body.model_dump(), 393216).encode()).hexdigest()
        with self._locked() as db:
            # No proposal can be emitted by this transition. Compare the
            # entire binding in the write, avoiding a second snapshot read.
            # Replays and mismatches still take the diagnostic path below.
            if proposal is None and body.lease_epoch == self.scope["lease_epoch"]:
                saved = db.execute(_statement(f"""
                    UPDATE public.hosted_session_decisions
                    SET next_state=CAST(:state AS jsonb), decision_hash=:digest,
                        committed_at=clock_timestamp(), status='noop'
                    WHERE {_SCOPE} AND evaluation_id=:evaluation_id AND status='claimed'
                      AND job_id=:job_id AND run_id=:run_id AND version_id=:version_id
                      AND occurrence_key=:occurrence_key AND lease_epoch=:lease_epoch AND attempt=:attempt
                      AND schema_version=:schema AND trigger_key=:trigger_key AND revision=:revision
                    RETURNING *
                """), {**self.scope, "evaluation_id": body.evaluation_id, "trigger_key": body.trigger_key,
                       "schema": _SCHEMA, "revision": body.revision, "state": state, "digest": digest}
                ).mappings().one_or_none()
                if saved is not None:
                    return saved
            row = self._find(db, body.evaluation_id)
            if (row.trigger_key, row.lease_epoch, row.revision) != (body.trigger_key, body.lease_epoch, body.revision):
                _reject("DECISION_REVISION_MISMATCH")
            data = row.snapshot.get("input", row.snapshot)
            if proposal and (row.trigger_key.startswith("rebuild:") or (
                isinstance(data, dict) and (data.get("replayed") or data.get("kind") in ("fill", "position"))
            )):
                _reject("DECISION_STATE_ONLY")
            if row.status != "claimed":
                if row.decision_hash != digest:
                    _reject("DECISION_OUTPUT_CONFLICT")
                return row
            return db.execute(_statement("""
                UPDATE public.hosted_session_decisions
                SET next_state=CAST(:state AS jsonb), decision_hash=:digest, committed_at=clock_timestamp(),
                    proposal=CAST(:proposal AS jsonb), status=:status
                WHERE strategy_id=:strategy_id AND evaluation_id=:evaluation_id AND status='claimed'
                RETURNING *
            """), {
                "strategy_id": row.strategy_id, "evaluation_id": row.evaluation_id,
                "state": state, "digest": digest, "proposal": encoded, "status": "pending" if proposal else "noop",
            }).mappings().one()

    def proposal(self, row):
        self._verify_binding(row)
        frozen = {
            "strategy_run_id": row.run_id, "schema_version": row.schema_version,
            "trigger_key": row.trigger_key, "evaluation_id": row.evaluation_id,
            "revision": row.revision, "lease_epoch": row.lease_epoch,
            "next_state": row.next_state, "proposal": row.proposal,
        }
        if hashlib.sha256(_json(frozen, 393216).encode()).hexdigest() != row.decision_hash:
            _reject("DECISION_OUTPUT_CONFLICT")
        return ProposalSubmitRequest(
            strategy_id=row.strategy_id, account_scope=row.account_id, strategy_run_id=row.run_id,
            evaluation_kind="session_occurrence", evaluation_id=row.evaluation_id, job_id=row.job_id,
            **row.proposal,
        )

    def deliver(self, evaluation_id, submit):
        # ProposalStore owns its own atomic transaction. A crash after its commit
        # leaves "pending" here. Replay uses that exact evaluation and envelope.
        with self._locked() as db:
            row = self._find(db, evaluation_id)
            if row.status != "pending":
                return row
            result = submit(self.proposal(row))
            return db.execute(_statement("""
                UPDATE public.hosted_session_decisions
                SET status='delivered', delivered_at=clock_timestamp(), proposal_result=CAST(:result AS jsonb)
                WHERE strategy_id=:strategy_id AND evaluation_id=:evaluation_id AND status='pending'
                RETURNING *
            """), {
                "strategy_id": row.strategy_id, "evaluation_id": row.evaluation_id,
                "result": result.model_dump_json(),
            }).mappings().one()


def resolve_retired_delivery(db, job):
    """Consume a dead attempt's committed outbox without issuing an execution request.

    Only called under the restart transaction's setup/job locks, after confirmed
    death, revocation and settlement checks. A successor may restore the state
    but cannot request this attempt's plan (ExecutionRequestService fences it).
    """
    from sqlalchemy.orm import sessionmaker
    from backend.strategies.compiler import ValidationRefusal
    from backend.strategies.proposals import ProposalStore, ProposalSubmission, payload_sha256

    # ProposalStore owns its transaction. Join by savepoint so a rollback of
    # the recovery transaction also rolls back a newly journalled refusal.
    factory = sessionmaker(bind=db.connection(), join_transaction_mode="create_savepoint")
    ledger = SessionDecisions(factory, job, job.token_id, None)
    row = db.execute(text(f"""
        SELECT * FROM public.hosted_session_decisions WHERE {_SCOPE}
        ORDER BY revision DESC LIMIT 1 FOR UPDATE
    """), ledger.scope).mappings().first()
    if not row or row.status not in ("pending", "delivered"):
        return
    if (row.status == "delivered" and (
        row.attempt != job.attempt or row.job_id != job.id or row.proposal_result.get("status") != "validated"
        or row.proposal_result.get("retired_without_execution")
    )):
        return
    frozen = ledger.proposal(row)  # Exact binding and original decision hash.
    if row.evaluation_id != f"session:{row.occurrence_key}:{row.sequence}":
        _reject("DECISION_BINDING_MISMATCH")
    store = ProposalStore(session_factory=factory)
    digest = payload_sha256(frozen.payload)
    prior = store.find_by_evaluation(strategy_id=row.strategy_id, evaluation_id=row.evaluation_id)
    if prior is None:
        if row.status != "pending":
            return  # An acknowledged proposal missing from storage is unresolved.
        result = store._write(
            ProposalSubmission(
                strategy_id=row.strategy_id, account_id=row.account_id, evaluation_id=row.evaluation_id,
                evaluation_kind="session_occurrence", strategy_run_id=row.run_id, job_id=row.job_id,
                target_kind=frozen.target_kind, payload=frozen.payload,
            ),
            digest=digest, compiled=None, refusal=ValidationRefusal("SESSION_ATTEMPT_RETIRED"),
        )
    else:
        if (prior["status"] not in ("validated", "refused") or prior["payload_sha256"] != digest
                or any(prior[k] != v for k, v in {
                    "account_id": row.account_id, "strategy_run_id": row.run_id, "job_id": row.job_id,
                    "evaluation_kind": "session_occurrence", "target_kind": frozen.target_kind,
                    "payload": frozen.payload,
                }.items())):
            _reject("DECISION_PROPOSAL_CONFLICT")
        if row.status == "pending":
            result = store._resolve_existing(prior, digest)
        else:
            result = dict(row.proposal_result)
            plan = store.plan_for_proposal(prior["proposal_id"])
            if (not plan or any(result.get(k) != prior[k] for k in ("proposal_id", "status"))
                    or any((result.get("plan") or {}).get(k) != plan[k] for k in ("plan_id", "plan_hash"))):
                _reject("DECISION_PROPOSAL_CONFLICT")
        if result["status"] == "validated":
            plan_id = result["plan"]["plan_id"]
            if db.scalar(text("SELECT 1 FROM public.hosted_execution_requests WHERE plan_id=:plan LIMIT 1"),
                         {"plan": plan_id}):
                if row.status == "delivered":
                    return
            else:
                result["retired_without_execution"] = True
    db.execute(text("""
        UPDATE public.hosted_session_decisions
        SET status='delivered', delivered_at=coalesce(delivered_at, clock_timestamp()),
            proposal_result=CAST(:result AS jsonb)
        WHERE strategy_id=:strategy AND evaluation_id=:evaluation AND status=:status
    """), dict(strategy=row.strategy_id, evaluation=row.evaluation_id, status=row.status,
               result=json.dumps(result)))

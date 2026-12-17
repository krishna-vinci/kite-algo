"""Opt-in local D3 smoke load. No proposals, broker, networked market feed or hosted children."""

import json
import math
import os
import platform
import resource
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.integration.test_platform_telemetry_postgres import pg  # noqa: F401


pytestmark = pytest.mark.skipif(os.getenv("SETUP_LOAD_PG_TEST") != "1", reason="disposable PG opt-in")


def _setup(factory, index, start, *, case_id=None):
    from backend.strategies.models import StrategyJob
    from backend.strategies.session_decisions import Begin, Commit, SessionDecisions
    from kite_algo_worker.cadence import Cadence, Trigger

    key = f"load{index}" if case_id is None else case_id
    day = start.date().isoformat()
    occurrence = f"{key}:{day}"
    nonce = uuid4().hex
    identity = dict(evaluation_kind="session_occurrence", evaluation_id=f"session:{occurrence}:0",
                    schedule_id=key, session_date=day, occurrence_key=occurrence,
                    due_at=start.isoformat(), stop_at=(start + timedelta(hours=1)).isoformat())
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO strategies (id,owner_id,name,account_scope) VALUES (:k,'test',:k,'kite:paper');
            INSERT INTO hosted_strategies (id,owner_id,name,template_id,default_account_scope,
                max_duration_s,progress_deadline_s,stale_exit_policy)
                VALUES (:k,'test',:k,'hosted:' || :k,'kite:paper',3600,300,'none');
            INSERT INTO hosted_strategy_versions (id,strategy_id,version,source,source_sha256,created_by)
                VALUES (:k,:k,1,'pass',repeat('a',64),'test');
            INSERT INTO algo_worker_tokens (token_id,name,token_hash,account_scope,allowed_actions)
                VALUES (:k,:k,:hash,'kite:paper','["proposals:submit"]');
            INSERT INTO algo_worker_runs (strategy_run_id,token_id,template_id,account_scope,execution_mode,worker_session_nonce)
                VALUES (:k,:k,'hosted:' || :k,'kite:paper','paper',:nonce);
            INSERT INTO strategy_run_bindings
                (strategy_run_id,strategy_id,owner_id,account_id,execution_environment,bound_by,binding_source)
                VALUES (:k,:k,'test','kite:paper','paper','supervisor','hosted_job');
            INSERT INTO strategy_jobs (id,strategy_id,version_id,owner_id,account_scope,job_kind,execution_mode,
                occurrence_key,run_id,token_id,lease_owner,lease_epoch,lease_until,status,max_duration_s,
                progress_deadline_s,identity_json)
                VALUES (:k,:k,:k,'test','kite:paper','continuous','paper',:occ,:k,:k,'supervisor',1,
                        now()+interval '1 hour','running',3600,300,CAST(:identity AS jsonb));
        """), dict(k=key, hash=uuid4().hex, nonce=nonce, occ=occurrence, identity=json.dumps(identity)))
        job = db.get(StrategyJob, key)
        db.expunge(job)
    ledger = SessionDecisions(factory, job, key, nonce)
    def begin(data, **_):
        row = ledger.begin(Begin(**data))
        return dict(row, state=row.state_before, decision_time=row.decision_time.isoformat())

    client = SimpleNamespace(
        preview_cadence=lambda *_: dict(status="ready", first_at=identity["due_at"], cutoff=identity["stop_at"],
                                         session_date=day, period_key=f"daily:{day}"),
        begin_decision=begin,
        commit_decision=lambda data, **_: ledger.commit(Commit(**data)),
    )
    ctx = SimpleNamespace(client=client, session=SimpleNamespace(market_open=lambda **_: True),
                          run=SimpleNamespace(session_nonce=nonce), run_id=key)
    kind = ("received_tick", "seconds", "event", "daily")[index // 5]
    return Cadence(ctx, Trigger(1, kind, "NSE", instruments=(100,),
                               source="latest_quote" if kind == "seconds" else "clock",
                               event_kind="price" if kind == "event" else ""), day=day)


def _stats(samples):
    ordered = sorted(samples)
    return {k: round(ordered[math.ceil(len(samples) * q) - 1] * 1000, 3)
            for k, q in zip(("p50", "p95", "p99", "max"), (.5, .95, .99, 1))}


def _protection(done, samples):
    from backend.api.services.protection import evaluate_backend_protection, validate_backend_protection_payload

    config = validate_backend_protection_payload({"enabled": True, "basket": {"stoploss_pct": 5}})
    legs = [dict(product="MIS", net_quantity=10, average_price=100, last_price=99, exchange="NSE", instrument_token=i)
            for i in range(5)]
    due = time.perf_counter()
    while not done.is_set():
        woke = time.perf_counter()
        result = evaluate_backend_protection(config, state={}, positions=legs, heartbeat_age_sec=0,
                                             now=datetime.now(timezone.utc), squareoff_schedule={})
        assert not result.get("errors")
        finished = time.perf_counter()
        samples.append((finished - due, woke - due, finished - woke))
        due += .01
        done.wait(max(0, due - time.perf_counter()))


@contextmanager
def _probe():
    stop, samples = Event(), []
    with ThreadPoolExecutor(max_workers=1) as pool:
        probe = pool.submit(_protection, stop, samples)
        try:
            yield samples
        finally:
            stop.set()
            probe.result()
    assert samples


def _dispatch(cadence, received, stamp, seq):
    started = time.perf_counter()
    data = dict(instrument_token=100, received_at=stamp.isoformat(), last_price=100 + seq / 100,
                shard_id=1, feed_epoch="fixture", sequence=seq, cursors={"1": ["fixture", seq]},
                producer="local", event_id=str(seq), kind="price", occurred_at=stamp.isoformat())
    result = cadence.dispatch(lambda x: {"proposal": None, "next_state": {"n": x["revision"] + 1}},
                              data=data, now=datetime.now(timezone.utc))
    assert result["status"] == "noop"
    return started - received, time.perf_counter() - received


def test_mixed_setup_load(pg, request):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    factory, _ = pg
    pooled = os.getenv("SETUP_LOAD_UNPOOLED") != "1"
    if pooled:
        engine = create_engine(factory.kw["bind"].url, pool_size=2, max_overflow=0)
        request.addfinalizer(engine.dispose)
        factory = sessionmaker(bind=engine)
    start = datetime.now(timezone.utc)
    setups = [_setup(factory, i, start) for i in range(20)]
    with _probe() as baseline:
        time.sleep(1.5)
    with _probe() as loaded:
        futures, blocked, offered, seq, pending = [], set(), 0, 0, {}
        cpu = time.process_time()
        # The first slot opens after fixture setup and baseline collection.
        first = datetime.now(timezone.utc).isoformat()
        for setup in setups:
            setup.preview["first_at"] = first
        began = time.perf_counter()
        with ThreadPoolExecutor(max_workers=2) as pool:
            for rate in (2, 4):
                for tick in range(3 * rate):
                    received, stamp = time.perf_counter(), datetime.now(timezone.utc)
                    seq += 1
                    for i, cadence in enumerate(setups):
                        if (5 <= i < 15 and tick % rate) or (i >= 15 and seq > 1):
                            continue
                        offered += 1
                        if i in blocked or (i in pending and not pending[i].done()):
                            # Stop this setup at the first gap. Never advance its cursor past a missed input.
                            blocked.add(i)
                            continue
                        pending[i] = pool.submit(_dispatch, cadence, received, stamp, seq)
                        futures.append((i, pending[i]))
                    time.sleep(max(0, received + 1 / rate - time.perf_counter()))
            drain = time.perf_counter()
        drained = time.perf_counter()
    results = [(i, *future.result()) for i, future in futures]
    with factory() as db:
        count = db.scalar(text("SELECT count(*) FROM hosted_session_decisions WHERE status='noop'"))
    assert count == len(results)
    assert {i for i, _, _ in results} == set(range(20))
    print(json.dumps({
        "platform": platform.machine(), "logical_cpus": os.cpu_count(), "setups": 20,
        "stream_hz": [2, 4], "seconds_per_phase": 3, "decision_threads": 2, "pooled": pooled,
        "seconds": round(drained - began, 3), "cpu_seconds": round(time.process_time() - cpu, 3),
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "offered": offered, "blocked": offered - count, "commits": count, "ledger_row_writes": count * 2,
        "drain_ms": round(1000 * (drained - drain), 3), "queue_ms": _stats([r[1] for r in results]),
        "commit_ms": _stats([r[2] for r in results]), "tick_commit_ms": _stats([r[2] for r in results if r[0] < 5]),
        # Compare the original end-to-end p99 against the 10% budget. Component
        # percentiles diagnose delay and cannot be summed to recover the total.
        "protection_baseline_ms": _stats([s[0] for s in baseline]),
        "protection_loaded_ms": _stats([s[0] for s in loaded]),
        "wake_lag_baseline_ms": _stats([s[1] for s in baseline]),
        "wake_lag_loaded_ms": _stats([s[1] for s in loaded]),
        "evaluator_baseline_ms": _stats([s[2] for s in baseline]),
        "evaluator_loaded_ms": _stats([s[2] for s in loaded]),
        "missed_10ms": sum(total > .01 for total, _, _ in loaded),
    }, sort_keys=True))

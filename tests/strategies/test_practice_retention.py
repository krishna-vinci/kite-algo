"""Supervisor recording quota and process-cleanup boundaries."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from backend.strategies.practice_retention import PracticeRetention, TAPE_NAME
from backend.strategies.supervisor import ENV_PRACTICE_TAPE_LIMIT, HostedSupervisor, SupervisorConfig


def test_pending_reservations_survive_restart_and_exclude_concurrent_capture(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    (tmp_path / "attempts").mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("HOSTED_PRACTICE_QUOTA_BYTES", "1024")
    monkeypatch.setenv("HOSTED_PRACTICE_RETENTION_SECONDS", "60")
    first = PracticeRetention(tmp_path, clock=lambda: now)
    second = PracticeRetention(tmp_path, clock=lambda: now)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [(name, pool.submit(manager.reserve, name, 1024))
                   for name, manager in (("one", first), ("two.attempt-2", second))]
    admitted = [name for name, handle in pending if handle.result()]
    assert len(admitted) == 1
    folder = scratch / admitted[0]
    folder.mkdir()
    tape = folder / TAPE_NAME
    tape.write_bytes(b"recorder active")
    unrelated = folder / "strategy-cache.json"
    unrelated.write_bytes(b"still needed")

    now += timedelta(days=1)
    resumed = PracticeRetention(tmp_path, clock=lambda: now)
    resumed.prune()
    assert tape.exists()
    assert not resumed.reserve("third", 1024)
    resumed.finish(admitted[0])
    now += timedelta(seconds=61)
    assert resumed.reserve("third", 1024)
    assert not tape.exists()
    assert unrelated.read_bytes() == b"still needed"


def test_retention_leaves_replaced_tape_and_link_target_alone(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    (tmp_path / "attempts").mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    folder = scratch / "one"
    folder.mkdir()
    finished = folder / TAPE_NAME
    protected = tmp_path / "protected"
    protected.write_bytes(b"keep")
    monkeypatch.setenv("HOSTED_PRACTICE_RETENTION_SECONDS", "1")
    manager = PracticeRetention(tmp_path, clock=lambda: now)
    assert manager.reserve("one", 1024)
    finished.write_bytes(b"completed")
    manager.finish("one")
    finished.unlink()
    finished.symlink_to(protected)
    now += timedelta(seconds=2)
    manager.prune()
    assert finished.is_symlink()
    assert protected.read_bytes() == b"keep"
    other = scratch / "unmanaged"
    other.mkdir()
    old = other / TAPE_NAME
    old.write_bytes(b"earlier recording")
    assert not manager.reserve("unmanaged", 1024)
    manager.prune()
    assert old.read_bytes() == b"earlier recording"


def test_supervisor_reserves_only_opted_in_paper_tapes(tmp_path, monkeypatch):
    config = SupervisorConfig(base_url="http://127.0.0.1:1", credential="fixture", workspace_root=str(tmp_path))
    supervisor = HostedSupervisor(config, api=object())
    monkeypatch.setenv("HOSTED_PRACTICE_QUOTA_BYTES", "1024")
    first, second = {}, {}
    options = {"enabled": True, "max_bytes": 1024}
    launch = {"execution_mode": "paper", "params": {"practice_recording": options}}
    supervisor._reserve_practice(first, launch, supervisor._attempt_scratch("one", 1))
    supervisor._reserve_practice(second, launch, supervisor._attempt_scratch("two", 2))
    assert first == {ENV_PRACTICE_TAPE_LIMIT: "1024"}
    assert second == {ENV_PRACTICE_TAPE_LIMIT: "0"}
    live = {}
    supervisor._reserve_practice(live, {**launch, "execution_mode": "live"},
                                 supervisor._attempt_scratch("three", 1))
    assert live == {}


@pytest.mark.parametrize("launch_proven_absent", [True, False])
def test_supervisor_reclaims_only_proven_unstarted_attempt(tmp_path, monkeypatch, caplog, launch_proven_absent):
    from tests.strategies.test_supervisor import FakeApi, _supervisor

    api = FakeApi()
    prepare = api.prepare

    def launch(job_id, **kwargs):
        return {**prepare(job_id, **kwargs), "params": {"practice_recording": {"enabled": True, "max_bytes": 1024}}}

    api.prepare = launch
    supervisor = _supervisor(tmp_path, api)
    monkeypatch.setenv("HOSTED_PRACTICE_QUOTA_BYTES", "1024")
    if launch_proven_absent:
        monkeypatch.setenv("HOSTED_SUPERVISOR_CHILD_ISOLATION", "bwrap")
        monkeypatch.delenv("HOSTED_SUPERVISOR_WORKER_SOCKET", raising=False)
    else:
        def interrupted(*_, **__):
            raise OSError("the caller lost track of spawn")

        supervisor._spawn = interrupted
    assert supervisor.run_once()["status"] == "spawn_failed"
    record, = supervisor._load_records()
    assert "supervisor_attempt_record_unreadable" not in caplog.text
    if not launch_proven_absent:
        # When a first fence also failed, the next supervisor can clear
        # authority without proving a child was never launched.
        record.phase = "cleanup_required"
        supervisor._persist(record)
        supervisor.startup_recover()
    assert supervisor._practice.reserve("replacement", 1024) is launch_proven_absent


def test_supervisor_starts_retention_on_confirmed_child_exit(tmp_path, monkeypatch):
    from tests.strategies.test_supervisor import FakeApi, _supervisor

    api = FakeApi()
    prepare = api.prepare

    def launch(job_id, **kwargs):
        return {**prepare(job_id, **kwargs), "params": {"practice_recording": {"enabled": True, "max_bytes": 1024}}}

    api.prepare = launch
    supervisor = _supervisor(tmp_path, api)
    supervisor.child_script = f"from pathlib import Path; Path({TAPE_NAME!r}).write_text('fixture tape')"
    monkeypatch.setenv("HOSTED_PRACTICE_QUOTA_BYTES", "1024")
    monkeypatch.setenv("HOSTED_PRACTICE_RETENTION_SECONDS", "60")
    now = datetime.now(timezone.utc)
    supervisor._practice.clock = lambda: now
    assert supervisor.run_once()["stop"] == "exited"
    tape = supervisor._attempt_scratch("hsj_1", 1) / TAPE_NAME
    assert tape.read_text() == "fixture tape"
    assert not supervisor._practice.reserve("replacement", 1024)
    now += timedelta(seconds=61)
    assert supervisor._practice.reserve("replacement", 1024)
    assert not tape.exists()

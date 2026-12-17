"""Supervisor recording quota and process-cleanup boundaries."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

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
    finished.write_bytes(b"completed")
    protected = tmp_path / "protected"
    protected.write_bytes(b"keep")
    monkeypatch.setenv("HOSTED_PRACTICE_RETENTION_SECONDS", "1")
    manager = PracticeRetention(tmp_path, clock=lambda: now)
    assert manager.reserve("one", 1024)
    manager.finish("one")
    finished.unlink()
    finished.symlink_to(protected)
    now += timedelta(seconds=2)
    manager.prune()
    assert finished.is_symlink()
    assert protected.read_bytes() == b"keep"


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

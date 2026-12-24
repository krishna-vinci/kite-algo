"""Process containment tests with harmless local child programs.

No strategy source, no orders, no network. These exercise the supervisor's
process manager directly: completion, crash, hang + termination, bounded logs,
and identity handling (PID-reuse rejection).
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import pytest

from backend.strategies import supervisor_process as proc

PY = sys.executable


def _spawn(script: str, tmp_path: Path, *, max_log_bytes: int = 64 * 1024):
    log_path = tmp_path / "child.log"
    return proc.spawn_child(
        [PY, "-c", script],
        env={"PATH": os.environ.get("PATH", ""), "PYTHONUNBUFFERED": "1"},
        cwd=str(tmp_path),
        log_path=str(log_path),
        max_log_bytes=max_log_bytes,
        rlimits=[],
    )


def test_child_runs_in_its_own_session_and_completes(tmp_path):
    handle = _spawn("import sys; sys.exit(0)", tmp_path)
    assert os.getpgid(handle.pid) == handle.identity.pgid == handle.pid
    assert proc.identity_is_current(handle.identity) is True
    assert handle.wait(timeout=10) == 0
    assert handle.stop(1.0) == "exited"
    assert proc.identity_is_current(handle.identity) is False


def test_child_crash_reports_exit_code(tmp_path):
    handle = _spawn("import sys; sys.exit(3)", tmp_path)
    assert handle.wait(timeout=10) == 3


def test_hung_child_is_terminated_by_process_group(tmp_path):
    # The child spawns a grandchild in the same process group; both must die.
    script = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    handle = _spawn(script, tmp_path)
    # Wait for the grandchild pid to be logged.
    grandchild_pid = None
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and grandchild_pid is None:
        time.sleep(0.05)
        try:
            text = Path(handle.log_path).read_text()
        except FileNotFoundError:
            continue
        if text.strip():
            grandchild_pid = int(text.split()[0])
    assert grandchild_pid is not None
    result = handle.stop(2.0)
    assert result in {"terminated", "killed"}
    # Both the child and its grandchild are gone.
    assert handle.poll() is not None
    assert not Path(f"/proc/{grandchild_pid}").exists()


def test_bounded_log_caps_file_and_flags_overflow(tmp_path):
    script = "import sys\nfor _ in range(200):\n    sys.stdout.write('x' * 1024)\nsys.stdout.flush()\n"
    handle = _spawn(script, tmp_path, max_log_bytes=4096)
    assert handle.wait(timeout=15) == 0
    handle._join_reader()
    size = Path(handle.log_path).stat().st_size
    assert size <= 4096
    assert handle.log_overflow is True


def test_identity_rejects_pid_reuse(tmp_path):
    handle = _spawn("import time; time.sleep(30)", tmp_path)
    try:
        identity = handle.identity
        assert proc.identity_is_current(identity) is True
        # A fabricated identity with a wrong start time (PID reused) is not current.
        reused = replace(identity, start_time="0")
        assert proc.identity_is_current(reused) is False
        # terminate_identity refuses to signal a process it cannot prove it owns.
        assert proc.terminate_identity(reused, 0.5) == "identity_lost"
    finally:
        handle.stop(2.0)


def _wait_for_log(path: str, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            text = Path(path).read_text()
        except FileNotFoundError:
            text = ""
        if text.strip():
            return text
        time.sleep(0.05)
    return ""


def test_leader_exit_with_surviving_descendant_is_cleaned(tmp_path):
    """Leader exit is not proof the group emptied: descendants must be reaped."""
    script = (
        "import subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(p.pid, flush=True)\n"
        "sys.exit(0)\n"  # leader exits immediately, grandchild keeps running
    )
    handle = _spawn(script, tmp_path)
    grandchild_pid = int(_wait_for_log(handle.log_path).split()[0])
    assert handle.wait(timeout=10) == 0  # leader is gone
    assert Path(f"/proc/{grandchild_pid}").exists()
    result = handle.stop(2.0)
    assert result in {"group_terminated", "group_killed"}
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and Path(f"/proc/{grandchild_pid}").exists():
        time.sleep(0.05)
    assert not Path(f"/proc/{grandchild_pid}").exists()


def test_group_finalize_without_session_is_unresolved_and_signals_nothing(tmp_path):
    """No safe attribution ⇒ do not signal; report unresolved instead."""
    handle = _spawn("import time; time.sleep(30)", tmp_path)
    try:
        # Drop the session id, simulating a record from an older/uncertain source.
        unattributable = replace(handle.identity, session_id=None, pid=-1, pgid=handle.identity.pgid)
        assert proc.group_members(unattributable) == []
        assert proc.finalize_group(unattributable, 0.2) == "unresolved"
        assert handle.poll() is None  # nothing was signalled
    finally:
        handle.stop(2.0)


@pytest.mark.skipif(os.getuid() != 0, reason="requires root to drop to a different uid/gid")
def test_child_identity_reads_source_writes_scratch_cannot_alter_source():
    """Real cross-UID check (root only): source read-only, state inaccessible."""
    # Pytest's private parents block traversal by a second UID. Give just
    # this disposable workspace the same traversal permissions as the runner.
    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        os.chmod(root, 0o711)
        _check_child_identity(Path(root))


def _check_child_identity(tmp_path):
    supervisor_dir = tmp_path / "ws"
    source_dir = supervisor_dir / "source" / "j"
    attempts_dir = supervisor_dir / "attempts"
    scratch = tmp_path / "scratch"
    source_dir.mkdir(parents=True)
    attempts_dir.mkdir(parents=True)
    scratch.mkdir()
    os.chmod(supervisor_dir, 0o711)
    os.chmod(source_dir, 0o755)
    os.chmod(attempts_dir, 0o700)
    source_file = source_dir / "v.py"
    source_file.write_text("print('hi')\n")
    os.chmod(source_file, 0o444)
    (attempts_dir / "j.json").write_text('{"secret": true}')
    os.chmod(attempts_dir / "j.json", 0o600)
    os.chown(scratch, 65534, 65534)
    os.chmod(scratch, 0o700)

    script = (
        "import sys\n"
        f"src = {str(source_file)!r}\n"
        f"scratch = {str(scratch)!r}\n"
        f"attempt = {str(attempts_dir / 'j.json')!r}\n"
        "read_ok = open(src).read().strip() == \"print('hi')\"\n"
        "write_ok = True\n"
        "try:\n"
        "    open(src, 'a').write('x')\n"
        "except OSError:\n"
        "    write_ok = False\n"
        "state_ok = True\n"
        "try:\n"
        "    open(attempt).read()\n"
        "except OSError:\n"
        "    state_ok = False\n"
        "scratch_ok = True\n"
        "try:\n"
        "    open(scratch + '/work.txt', 'w').write('y')\n"
        "except OSError:\n"
        "    scratch_ok = False\n"
        "print(int(read_ok), int(write_ok), int(state_ok), int(scratch_ok))\n"
    )
    handle = proc.spawn_child(
        [PY, "-c", script],
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(scratch)},
        cwd=str(scratch),
        log_path=str(tmp_path / "child.log"),
        max_log_bytes=8192,
        uid=65534,
        gid=65534,
        rlimits=[],
    )
    assert handle.wait(timeout=15) == 0
    handle._join_reader()
    values = _wait_for_log(handle.log_path).split()
    read_ok, write_ok, state_ok, scratch_ok = (int(v) for v in values)
    assert read_ok == 1       # source is readable
    assert write_ok == 0      # source is not writable
    assert state_ok == 0      # supervisor attempt records are inaccessible
    assert scratch_ok == 1    # scratch is usable


def test_opt_in_isolation_never_falls_back_to_plain_child(tmp_path, monkeypatch):
    monkeypatch.setenv("HOSTED_SUPERVISOR_CHILD_ISOLATION", "bwrap")
    monkeypatch.delenv("HOSTED_SUPERVISOR_WORKER_SOCKET", raising=False)
    with pytest.raises(ValueError, match="worker API socket"):
        proc.spawn_child(
            ["/usr/bin/python3", "-m", "kite_algo_worker.hosted", "/source.py"],
            env={}, cwd=str(tmp_path), log_path=str(tmp_path / "child.log"),
        )
    monkeypatch.delenv("HOSTED_SUPERVISOR_CHILD_ISOLATION")
    with pytest.raises(ValueError, match="requires bwrap"):
        proc.spawn_child(["unused"], env={}, cwd=str(tmp_path), log_path=str(tmp_path / "child.log"),
                         require_isolation=True)
    monkeypatch.setenv("HOSTED_SUPERVISOR_CHILD_ISOLATION", "typo")
    with pytest.raises(ValueError, match="isolation mode"):
        _spawn("raise AssertionError", tmp_path)


def test_only_packaged_gateway_gets_a_private_directory_bind(tmp_path, monkeypatch):
    import socket
    from backend.strategies import supervisor_isolation as isolation

    endpoint = tmp_path / "endpoint"
    endpoint.mkdir(mode=0o750)
    gateway = endpoint / "api.sock"
    monkeypatch.setenv("HOSTED_SUPERVISOR_WORKER_SOCKET", str(gateway))
    command = ["/usr/bin/python3", "-m", "kite_algo_worker.hosted", __file__]
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(gateway))
        args, _ = isolation.isolate(command, {}, tmp_path)
        assert str(gateway) in args and str(endpoint) not in args
        monkeypatch.setattr(isolation, "PACKAGED_GATEWAY", gateway)
        endpoint.chmod(0o770)
        with pytest.raises(ValueError, match="private socket directory"):
            isolation.isolate(command, {}, tmp_path)
        endpoint.chmod(0o750)
        (endpoint / "private").touch()
        with pytest.raises(ValueError, match="private socket directory"):
            isolation.isolate(command, {}, tmp_path)


@pytest.mark.skipif(os.getenv("HOSTED_ISOLATION_TEST") != "1", reason="requires Linux user namespaces, bwrap and socat")
def test_isolated_child_only_sees_own_files_and_worker_gateway(tmp_path, monkeypatch):
    import resource
    import socket
    import socketserver
    import threading
    from http.server import BaseHTTPRequestHandler
    from backend.strategies import supervisor_isolation as isolation

    # Synthetic host resources and private loopback only.
    sibling = tmp_path / "sibling"
    secret = tmp_path / "private"
    for path in (sibling, secret):
        path.write_text("fixture")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "link").symlink_to(secret)
    sdk = tmp_path / "kite_algo_worker"
    sdk.mkdir()
    (sdk / "hosted.py").write_text("import runpy, sys\nrunpy.run_path(sys.argv[1])\n")
    source = tmp_path / "job.py"
    endpoint = tmp_path / "endpoint"
    endpoint.mkdir(mode=0o750)
    gateway = endpoint / "api.sock"
    replacement = tmp_path / "replacement.sock"
    monkeypatch.setattr(isolation, "PACKAGED_GATEWAY", gateway)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            authorized = self.headers.get("Authorization") == "Bearer fixture"
            if authorized and self.path == "/api/algo-workers/worker/health":
                if self.server.server_address == str(gateway):
                    replacement.replace(gateway)
                    self.send_response_only(200)
                else:
                    self.send_response_only(204)
            else:
                self.send_response_only(403)
            self.end_headers()

    monkeypatch.setenv("HOSTED_SUPERVISOR_CHILD_ISOLATION", "bwrap")
    monkeypatch.setenv("HOSTED_SUPERVISOR_WORKER_SOCKET", str(gateway))
    monkeypatch.setenv("SYNTHETIC_SUPERVISOR_VALUE", "private")
    with (socket.socket() as host, socketserver.UnixStreamServer(str(gateway), Handler) as server,
          socketserver.UnixStreamServer(str(replacement), Handler) as successor):
        host.bind(("127.0.0.1", 0))
        host.listen()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        other = threading.Thread(target=successor.serve_forever, daemon=True)
        other.start()
        source.write_text(f"""
import os, socket, urllib.request, urllib.error
from pathlib import Path
assert Path.cwd() == Path("/work")
assert "SYNTHETIC_SUPERVISOR_VALUE" not in os.environ
for path in ({str(sibling)!r}, {str(secret)!r}, "link"):
    assert not Path(path).exists(), path
try:
    Path("/source.py").write_text("overwrite")
except OSError:
    pass
else:
    raise AssertionError("writable source")
with socket.socket() as s:
    s.settimeout(1)
    assert s.connect_ex({host.getsockname()!r}) != 0
base = os.environ["KITE_ALGO_BASE_URL"]
def request(path):
    req = urllib.request.Request(base + path, headers={{"Authorization": "Bearer fixture"}})
    return urllib.request.urlopen(req, timeout=2)
assert request("/api/algo-workers/worker/health").status == 200
assert request("/api/algo-workers/worker/health").status == 204
assert list(Path("/gateway").iterdir()) == [Path("/gateway/api.sock")]
try:
    Path("/gateway/extra").touch()
except OSError:
    pass
else:
    raise AssertionError("writable gateway")
try:
    request("/api/private")
except urllib.error.HTTPError as exc:
    assert exc.code == 403
else:
    raise AssertionError("unexpected route")
Path("result").write_text("done")
""")
        try:
            handle = proc.spawn_child(
                ["/usr/bin/python3", "-m", "kite_algo_worker.hosted", str(source)],
                env={"PYTHONPATH": str(tmp_path)}, cwd=str(scratch), log_path=str(tmp_path / "child.log"),
                # Tests share a busy login UID. Production uses a dedicated
                # worker UID with the full per-UID process cap.
                rlimits=[pair for pair in proc._default_rlimits() if pair[0] != resource.RLIMIT_NPROC],
            )
            try:
                status = handle.wait(timeout=10)
            finally:
                handle.stop(1)
            assert status == 0, Path(handle.log_path).read_text()
            assert (scratch / "result").read_text() == "done"
        finally:
            server.shutdown()
            thread.join(timeout=2)
            successor.shutdown()
            other.join(timeout=2)

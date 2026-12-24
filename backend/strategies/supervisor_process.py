"""Process containment for a single hosted child.

This module owns everything about *how* a child runs, and nothing about *why*.
It is deliberately independent of the lifecycle API so it can be unit-tested
with harmless local programs.

Containment properties (v1, a trusted single-operator setup — **not** a claim of
complete security isolation):

- the child runs in its **own process group/session** (``start_new_session``) so
  termination targets the whole tree;
- an explicit environment allowlist is supplied by the caller — no inherited
  environment, no supervisor/DB/broker credentials;
- the child's working directory is a child-owned scratch dir; the source and the
  process records are supervisor-owned;
- resource limits (address space, CPU seconds, open files, processes, file size)
  are applied in the child before ``exec``;
- optional ``setgid``/``setuid`` drop to a distinct child OS identity when the
  supervisor is granted the privilege (no Docker socket, no broad host caps);
- logs are captured to a supervisor-owned file with a hard byte cap;
- a process is identified by boot id + container id + pid + pgid + **process
  start time**, so a recycled PID is never mistaken for the managed process.
"""

from __future__ import annotations

import errno
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

__all__ = [
    "ChildProcessHandle",
    "ProcessIdentity",
    "SpawnNotStarted",
    "finalize_group",
    "group_members",
    "identity_is_current",
    "read_boot_id",
    "read_container_id",
    "read_process_session",
    "read_process_start_time",
    "spawn_child",
    "terminate_identity",
]

_PROC_STAT_FIELD_STARTTIME = 22
_STANDARD_POPEN = subprocess.Popen


class SpawnNotStarted(ValueError):
    """The launch failed before a strategy process could execute."""


def read_boot_id() -> Optional[str]:
    try:
        with open("/proc/sys/kernel/random/boot_id", "r", encoding="utf-8") as handle:
            return handle.read().strip() or None
    except OSError:
        return None


def read_container_id() -> Optional[str]:
    """Best-effort container identity (cgroup path / hostname)."""
    try:
        with open("/proc/self/cgroup", "r", encoding="utf-8") as handle:
            for line in handle:
                parts = line.strip().split("/")
                for part in reversed(parts):
                    if len(part) == 64 and all(c in "0123456789abcdef" for c in part):
                        return part
    except OSError:
        pass
    try:
        return os.uname().nodename or None
    except Exception:  # pragma: no cover - non-POSIX
        return None


def read_process_start_time(pid: int) -> Optional[str]:
    """Field 22 of ``/proc/<pid>/stat`` (clock ticks since boot)."""
    return _read_stat_field(pid, _PROC_STAT_FIELD_STARTTIME)


def read_process_session(pid: int) -> Optional[int]:
    """Field 6 of ``/proc/<pid>/stat`` (session id)."""
    raw = _read_stat_field(pid, 6)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _read_stat_field(pid: int, field_number: int) -> Optional[str]:
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as handle:
            data = handle.read()
    except OSError:
        return None
    # comm is in parentheses and may contain spaces/parens; split on the last ')'.
    close = data.rfind(")")
    if close == -1:
        return None
    fields = data[close + 2 :].split()
    index = field_number - 3  # 1=pid, 2=comm, so field 3 is fields[0]
    if index < 0 or index >= len(fields):
        return None
    return fields[index]


def group_members(identity: "ProcessIdentity") -> List[int]:
    """PIDs still in the recorded child's session, excluding the leader.

    Attribution is by **session id** (equal to the recorded child's pid, which
    is a session leader) plus boot id. An unrelated recycled process cannot
    share that session without having forked from the original child, and a
    fresh session leader would have ``pid == session`` (excluded), so a reused
    PGID is never signalled. Returns ``[]`` when the session id is unknown (no
    safe attribution) — callers must surface that as unresolved.
    """
    if identity.session_id is None:
        return []
    if identity.boot_id is not None and read_boot_id() not in (None, identity.boot_id):
        return []
    members: List[int] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for name in entries:
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == identity.pid:
            continue
        if read_process_session(pid) == identity.session_id:
            members.append(pid)
    return sorted(members)


@dataclass(frozen=True)
class ProcessIdentity:
    boot_id: Optional[str]
    container_id: Optional[str]
    pid: int
    pgid: int
    start_time: Optional[str]
    #: Session id (== pid, since the child is a session leader). Used to
    #: attribute surviving descendants safely; ``None`` means no safe
    #: attribution for group cleanup.
    session_id: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "boot_id": self.boot_id,
            "container_id": self.container_id,
            "pid": self.pid,
            "pgid": self.pgid,
            "start_time": self.start_time,
            "session_id": self.session_id,
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "ProcessIdentity":
        return cls(
            boot_id=payload.get("boot_id"),
            container_id=payload.get("container_id"),
            pid=int(payload.get("pid") or -1),
            pgid=int(payload.get("pgid") or -1),
            start_time=payload.get("start_time"),
            session_id=(int(payload["session_id"]) if payload.get("session_id") is not None else None),
        )


def identity_is_current(identity: ProcessIdentity) -> bool:
    """True only if the *same* process is still alive (PID reuse is rejected)."""
    if identity.pid <= 0:
        return False
    if identity.boot_id is not None and read_boot_id() not in (None, identity.boot_id):
        return False
    if identity.start_time is not None:
        current_start = read_process_start_time(identity.pid)
        if current_start is None or current_start != identity.start_time:
            return False
    else:
        # Without a start time we cannot prove identity; require pid+pgid match.
        if read_process_start_time(identity.pid) is None:
            return False
    try:
        if os.getpgid(identity.pid) != identity.pgid:
            return False
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _default_rlimits() -> List[tuple]:
    import resource

    return [
        (resource.RLIMIT_AS, (1 << 31, 1 << 31)),       # 2 GiB address space
        (resource.RLIMIT_CPU, (3600, 3600)),             # 1 hour CPU
        (resource.RLIMIT_NOFILE, (256, 256)),
        (resource.RLIMIT_NPROC, (128, 128)),
        (resource.RLIMIT_FSIZE, (256 * 1024 * 1024, 256 * 1024 * 1024)),
    ]


def _pgid_exists(pgid: int) -> bool:
    if pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def finalize_group(identity: ProcessIdentity, grace_seconds: float) -> str:
    """Ensure no descendants survive after the leader is gone.

    Leader exit is **not** proof the group is empty. This signals the group only
    when surviving members can be attributed to the recorded child by session id
    (:func:`group_members`), so a reused PGID is never signalled. When the session
    id is unknown we can only test whether the PGID exists; if it does we return
    ``unresolved`` **without signalling** rather than silently ignoring it.
    Returns ``clean`` (proven empty), ``terminated``, ``killed``, or
    ``unresolved``.
    """
    if identity.session_id is None:
        return "unresolved" if _pgid_exists(identity.pgid) else "clean"
    if not group_members(identity):
        return "clean"
    try:
        os.killpg(identity.pgid, signal.SIGTERM)
    except ProcessLookupError:
        return "clean"
    deadline = time.monotonic() + max(0.0, float(grace_seconds))
    while time.monotonic() < deadline:
        if not group_members(identity):
            return "terminated"
        time.sleep(0.02)
    try:
        os.killpg(identity.pgid, signal.SIGKILL)
    except ProcessLookupError:
        return "terminated"
    settle = time.monotonic() + 2.0
    while time.monotonic() < settle:
        if not group_members(identity):
            return "killed"
        time.sleep(0.02)
    return "unresolved"


class _BoundedLogReader(threading.Thread):
    """Drain a child's output to a file, capped at ``max_bytes``."""

    def __init__(self, stream, log_path: str, max_bytes: int) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._log_path = log_path
        self._max_bytes = max(1024, int(max_bytes))
        self._written = 0
        self.overflow = False

    def run(self) -> None:  # pragma: no cover - exercised via spawn tests
        try:
            with open(self._log_path, "ab", buffering=0) as handle:
                while True:
                    chunk = self._stream.read(4096)
                    if not chunk:
                        break
                    remaining = self._max_bytes - self._written
                    if remaining > 0:
                        handle.write(chunk[:remaining])
                        self._written += min(len(chunk), remaining)
                    if len(chunk) > remaining:
                        self.overflow = True
        except (OSError, ValueError):
            pass
        finally:
            try:
                self._stream.close()
            except Exception:
                pass


class ChildProcessHandle:
    def __init__(
        self,
        popen: subprocess.Popen,
        identity: ProcessIdentity,
        *,
        log_path: str,
        reader: Optional[_BoundedLogReader],
        command: Sequence[str],
    ) -> None:
        self._popen = popen
        self.identity = identity
        self.log_path = log_path
        self._reader = reader
        self.command = list(command)
        self.child_isolation = "bwrap" if self.command[:1] == ["/usr/bin/bwrap"] else None
        self.started_monotonic = time.monotonic()

    @property
    def pid(self) -> int:
        return self.identity.pid

    @property
    def log_overflow(self) -> bool:
        return bool(self._reader is not None and self._reader.overflow)

    def poll(self) -> Optional[int]:
        return self._popen.poll()

    def wait(self, timeout: float) -> Optional[int]:
        try:
            return self._popen.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def stop(self, grace_seconds: float) -> str:
        """Terminate the leader **and its process group**; never a false success.

        Signals the group only after verifying the recorded leader identity (so a
        recycled PID/PGID is never signalled), waits a bounded grace, escalates to
        SIGKILL, then finalizes any surviving descendants by session attribution.

        Returns ``exited`` / ``terminated`` / ``killed`` when the group is empty,
        ``group_unresolved`` when descendants remain and could not be safely
        cleaned, or ``identity_lost`` when the recorded leader is not the process
        we started *and* the group could not be attributed (we do not signal).
        """
        if self._popen.poll() is None:
            if not identity_is_current(self.identity):
                group = finalize_group(self.identity, grace_seconds)
                self._join_reader()
                return "group_unresolved" if group == "unresolved" else "identity_lost"
            try:
                os.killpg(self.identity.pgid, signal.SIGTERM)
            except ProcessLookupError:
                self._join_reader()
                return self._finalize("exited", grace_seconds)
            deadline = time.monotonic() + max(0.0, float(grace_seconds))
            while time.monotonic() < deadline:
                if self._popen.poll() is not None:
                    self._join_reader()
                    return self._finalize("terminated", grace_seconds)
                time.sleep(0.02)
            try:
                os.killpg(self.identity.pgid, signal.SIGKILL)
            except ProcessLookupError:
                self._join_reader()
                return self._finalize("terminated", grace_seconds)
            try:
                self._popen.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                pass
            self._join_reader()
            return self._finalize("killed", grace_seconds)
        # Leader already exited on its own: descendants may remain.
        self._join_reader()
        return self._finalize("exited", grace_seconds)

    def _finalize(self, base: str, grace_seconds: float) -> str:
        group = finalize_group(self.identity, grace_seconds)
        if group == "unresolved":
            return "group_unresolved"
        if group == "clean":
            return base
        # The leader was gone but descendants needed cleanup: report that we
        # did it rather than claiming a plain leader exit.
        if group == "terminated":
            return base if base != "exited" else "group_terminated"
        if group == "killed":
            return base if base != "exited" else "group_killed"
        return base

    def _join_reader(self) -> None:
        if self._reader is not None:
            self._reader.join(timeout=2)


def spawn_child(
    command: Sequence[str],
    *,
    env: Dict[str, str],
    cwd: str,
    log_path: str,
    max_log_bytes: int = 5 * 1024 * 1024,
    uid: Optional[int] = None,
    gid: Optional[int] = None,
    rlimits: Optional[List[tuple]] = None,
    require_isolation: bool = False,
    popen_factory: Callable[..., subprocess.Popen] = subprocess.Popen,
) -> ChildProcessHandle:
    """Spawn one child in its own session with an explicit environment.

    The environment is exactly ``env`` (the caller builds it from an allowlist);
    nothing is inherited. ``stdin`` is ``/dev/null`` and output is captured to a
    supervisor-owned, byte-capped log.
    """
    try:
        limits = _default_rlimits() if rlimits is None else rlimits
        isolation = os.getenv("HOSTED_SUPERVISOR_CHILD_ISOLATION", "off")
        if require_isolation and isolation != "bwrap":
            raise ValueError("Live restart requires bwrap isolation")
        if isolation == "bwrap":
            from .supervisor_isolation import isolate

            command, env = isolate(command, env, cwd)
        elif isolation != "off":
            raise ValueError("Unsupported hosted child isolation mode")
        os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
        devnull = open(os.devnull, "rb")
    except Exception as exc:
        raise SpawnNotStarted(str(exc)) from exc

    def _preexec() -> None:  # pragma: no cover - runs in the forked child
        import resource

        # ``start_new_session=True`` already calls setsid(); do not call it again.
        # Required limits: a failure here must be visible, not silently ignored —
        # Python surfaces a preexec exception to the parent as SubprocessError.
        for resource_id, value in limits:
            resource.setrlimit(resource_id, value)
        if gid is not None:
            os.setgid(gid)
            # Drop supplementary groups before dropping uid (requires privilege).
            try:
                os.setgroups([])
            except OSError as exc:
                if errno.EPERM != exc.errno:
                    raise
        if uid is not None:
            os.setuid(uid)

    with devnull:
        try:
            popen = popen_factory(
                list(command),
                env=dict(env),
                cwd=cwd,
                stdin=devnull,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                start_new_session=True,
                preexec_fn=_preexec,
                close_fds=True,
            )
        except (FileNotFoundError, PermissionError, ValueError, subprocess.SubprocessError) as exc:
            if popen_factory is _STANDARD_POPEN:
                raise SpawnNotStarted(str(exc)) from exc
            raise
    reader = _BoundedLogReader(popen.stdout, log_path, max_log_bytes)
    reader.start()
    start_time = read_process_start_time(popen.pid)
    pgid = popen.pid
    try:
        pgid = os.getpgid(popen.pid)
    except ProcessLookupError:
        pass
    identity = ProcessIdentity(
        boot_id=read_boot_id(),
        container_id=read_container_id(),
        pid=popen.pid,
        pgid=pgid,
        start_time=start_time,
        session_id=read_process_session(popen.pid),
    )
    return ChildProcessHandle(popen, identity, log_path=log_path, reader=reader, command=command)


def terminate_identity(identity: ProcessIdentity, grace_seconds: float) -> str:
    """Terminate by identity when we do not own the ``Popen`` (crash recovery).

    Verifies the recorded leader before signalling, then finalizes the process
    group by session attribution so surviving descendants are cleaned without
    ever signalling a reused PGID. Returns ``exited``/``terminated``/``killed``
    when the group is empty, ``identity_lost`` when the leader is unproven,
    ``group_unresolved`` when attributed descendants remain.
    """
    leader_current = identity_is_current(identity)
    result = "identity_lost"
    if leader_current:
        try:
            os.killpg(identity.pgid, signal.SIGTERM)
        except ProcessLookupError:
            result = "exited"
        else:
            deadline = time.monotonic() + max(0.0, float(grace_seconds))
            result = "killed"
            while time.monotonic() < deadline:
                if not identity_is_current(identity):
                    result = "terminated"
                    break
                time.sleep(0.02)
            if result == "killed":
                try:
                    os.killpg(identity.pgid, signal.SIGKILL)
                except ProcessLookupError:
                    result = "terminated"
    elif not group_members(identity):
        return "identity_lost"
    group = finalize_group(identity, grace_seconds)
    if group == "unresolved":
        return "group_unresolved"
    return result

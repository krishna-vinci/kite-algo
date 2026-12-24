"""Supervisor-owned quota and expiry for hosted paper recordings."""

import fcntl
import json
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path


TAPE_NAME = "practice-observations.ndjson"
DEFAULT_TAPE_BYTES = 8 * 1024 * 1024
DEFAULT_HOST_BYTES = 256 * 1024 * 1024
DEFAULT_RETENTION_SECONDS = 7 * 86400
_SAFE_DIR = re.compile(r"[A-Za-z0-9_-]+(?:\.attempt-[1-9][0-9]*)?")
_MAX_RECORDS = 1024


class PracticeRetention:
    def __init__(self, workspace: Path, *, clock):
        self.workspace = workspace
        self.clock = clock
        self.registry = workspace / "practice"
        self.state_path = self.registry / "retention.json"
        self.lock_path = self.registry / "retention.lock"

    @contextmanager
    def _state(self):
        self.registry.mkdir(mode=0o700, exist_ok=True)
        with self.lock_path.open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}
                yield state
                temporary = self.state_path.with_suffix(".tmp")
                with temporary.open("w", encoding="utf-8") as stream:
                    json.dump(state, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                temporary.replace(self.state_path)
                directory = os.open(self.state_path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    @contextmanager
    def _scratch(self, name):
        if not _SAFE_DIR.fullmatch(name):
            raise ValueError("invalid practice directory")
        fd = os.open(self.workspace / "scratch" / name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            yield fd
        finally:
            os.close(fd)

    def _prune(self, state, now):
        for name, entry in list(state.items()):
            if entry.get("expires_at") is None or entry["expires_at"] > now:
                continue
            try:
                with self._scratch(name) as fd:
                    info = os.stat(TAPE_NAME, dir_fd=fd, follow_symlinks=False)
                    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                            or [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns] != entry.get("identity")):
                        continue
                    os.unlink(TAPE_NAME, dir_fd=fd)
            except FileNotFoundError:
                pass
            del state[name]

    def reserve(self, name, size):
        """Charge the complete per-run budget before the child can record."""
        if not _SAFE_DIR.fullmatch(name) or type(size) is not int or not 1024 <= size <= DEFAULT_TAPE_BYTES:
            return False
        limit = int(os.getenv("HOSTED_PRACTICE_QUOTA_BYTES", str(DEFAULT_HOST_BYTES)))
        now = self.clock().timestamp()
        with self._state() as state:
            self._prune(state, now)
            if name in state or len(state) >= _MAX_RECORDS or sum(e["bytes"] for e in state.values()) + size > limit:
                return False
            try:
                with self._scratch(name) as fd:
                    os.stat(TAPE_NAME, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                # An older unmanaged tape remains evidence. A new reservation
                # must never attach expiry to a file it did not own.
                return False
            # Expiry starts only after the supervisor can confirm the process stopped.
            state[name] = {"bytes": size}
            return True

    def finish(self, name):
        """Register an existing tape for expiry after confirmed process cleanup."""
        if not self.state_path.exists():
            return
        retention = int(os.getenv("HOSTED_PRACTICE_RETENTION_SECONDS", str(DEFAULT_RETENTION_SECONDS)))
        if retention < 1:
            raise ValueError("practice retention must be positive")
        with self._state() as state:
            entry = state.get(name)
            if entry is None or entry.get("expires_at") is not None:
                return
            try:
                with self._scratch(name) as fd:
                    info = os.stat(TAPE_NAME, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                del state[name]
                return
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                entry.update(bytes=max(1024, info.st_size), expires_at=self.clock().timestamp() + retention,
                             identity=[info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns])

    def prune(self):
        if self.state_path.exists():
            with self._state() as state:
                self._prune(state, self.clock().timestamp())

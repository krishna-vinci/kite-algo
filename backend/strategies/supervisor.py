"""Hosted-strategy process supervisor (dedicated runner).

The supervisor owns *process* lifecycle only. It holds **no** database
credentials and reaches the control plane exclusively through the
credential-authenticated lifecycle API (:mod:`backend.strategies.supervisor_api`).
It claims a job, asks the API to prepare the one-time child credential and to
deliver the pinned source, hash-verifies and writes the source to
supervisor-owned storage, spawns exactly one child in its own session with an
explicit environment, heartbeats the lease, watches child-reported progress, and
terminates / fences / recovers as required.

Design rules (v1, trusted single-operator):

- **No reattach / no replay.** The supervisor never adopts or restarts a child it
  did not spawn. It fences long-expired attempts missing from its workspace once
  it can confirm their processes are gone.
- **Prepare once.** A lost/timed-out prepare response is *not* retried; the
  supervisor fails its own attempt closed (fence while the lease is live,
  recover once it has expired) and moves on.
- **Progress is the child's.** The heartbeat never writes progress; only accepted
  child progress updates ``last_progress_at``.
- **No false stop.** If the API is unreachable while cleaning up, the local
  attempt record is left ``cleanup_required`` and retryable; the supervisor never
  reports a clean stop it could not confirm.
- Normal script completion is **not** proof of flatness: exit triggers a
  runner-owned release, which leaves a launched attempt in ``recovery_required``.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import logging
import os
import socket
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.strategies import supervisor_process as proc
from backend.strategies.practice_retention import DEFAULT_TAPE_BYTES, PracticeRetention
from backend.strategies.supervisor_api import (
    LifecycleApiClient,
    SupervisorApiError,
    SupervisorTransportError,
)
from backend.strategies.supervisor_health import SupervisorHealth

logger = logging.getLogger(__name__)

__all__ = ["HostedSupervisor", "SupervisorConfig", "AttemptRecord", "main"]

# Child environment allowlist (kept in sync with kite_algo_worker.hosted).
ENV_BASE_URL = "KITE_ALGO_BASE_URL"
ENV_WORKER_TOKEN = "KITE_ALGO_WORKER_TOKEN"
ENV_RUN_ID = "KITE_ALGO_RUN_ID"
ENV_SESSION_NONCE = "KITE_ALGO_SESSION_NONCE"
ENV_TEMPLATE_ID = "KITE_ALGO_TEMPLATE_ID"
ENV_ACCOUNT_SCOPE = "KITE_ALGO_ACCOUNT_SCOPE"
ENV_MODE = "KITE_ALGO_MODE"
ENV_PARAMS = "KITE_ALGO_PARAMS"
ENV_SCRATCH = "KITE_ALGO_SCRATCH"
ENV_PRACTICE_TAPE_LIMIT = "KITE_ALGO_PRACTICE_TAPE_LIMIT"

_DEFAULT_SDK_PATH = str(Path(__file__).resolve().parents[2] / "sdk" / "python")

#: Child-scratch subdirectory holding Numba's on-disk JIT cache.
_NUMBA_CACHE_DIRNAME = ".numba-cache"
_ORPHAN_PAGE_SIZE = 25
_RECOVERY_PERIOD_S = 5.0
_CLEANUP_BACKOFF_S = (1, 3, 7)
_CLEANUP_WINDOW_S = 900

#: Largest child-log chunk the lifecycle API accepts in one piece. Mirrors
#: ``backend.api.services.hosted_lifecycle.LOG_CHUNK_MAX_BYTES``; the runner is a
#: separate container and deliberately does not import the application package.
_LOG_CHUNK_MAX_BYTES = 16 * 1024


def _decode_complete_utf8(raw: bytes) -> Tuple[str, int]:
    """Decode ``raw`` while holding back an incomplete trailing character.

    Returns ``(text, consumed_bytes)``. Bytes at the end that form an incomplete
    UTF-8 sequence are not consumed, so a log line split across a poll boundary
    is shipped whole on the next read instead of being corrupted.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    text = decoder.decode(raw, final=False)
    buffered = decoder.getstate()[0]
    return text, len(raw) - len(buffered)


def _split_by_utf8_bytes(text: str, max_bytes: int) -> List[str]:
    """Split ``text`` into pieces of at most ``max_bytes`` UTF-8 bytes.

    Mirrors the API's ingest splitter: chunks are bounded in *bytes*, so a run of
    multi-byte characters never overflows the per-chunk limit. A single
    character is never split across pieces.
    """
    pieces: List[str] = []
    current: List[str] = []
    size = 0
    for char in text:
        char_size = len(char.encode("utf-8"))
        if current and size + char_size > max_bytes:
            pieces.append("".join(current))
            current = []
            size = 0
        current.append(char)
        size += char_size
    if current:
        pieces.append("".join(current))
    return pieces


def derive_child_base_url(lifecycle_base_url: str) -> str:
    """Host-root base URL for the hosted child's SDK.

    The lifecycle API is mounted under ``/api`` on the control plane, but the
    SDK composes its own ``{base}/api/algo-workers/worker/...`` paths. Handing
    the lifecycle URL straight to the child therefore produces a doubled prefix
    (``/api/api/algo-workers/...``), so the trailing ``/api`` segment is removed
    here. An explicit ``HOSTED_SUPERVISOR_CHILD_BASE_URL`` overrides this.
    """
    base = str(lifecycle_base_url or "").strip().rstrip("/")
    if base.endswith("/api"):
        base = base[: -len("/api")]
    return base.rstrip("/")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class SupervisorConfig:
    base_url: str
    credential: str
    workspace_root: str = "supervisor-workspace"
    lease_owner: str = field(default_factory=lambda: f"{socket.gethostname()}:{os.getpid()}")
    concurrency: int = 3
    session_capacity: bool = False
    lease_seconds: float = 120.0
    heartbeat_interval_s: float = 30.0
    startup_grace_s: float = 30.0
    progress_poll_s: float = 5.0
    term_grace_s: float = 10.0
    max_log_bytes: int = 5 * 1024 * 1024
    #: Live log shipping while the child runs. A shipment happens when either
    #: the interval elapses or at least ``log_ship_min_bytes`` of new output has
    #: accumulated. Each request carries at most ``log_ship_batch_bytes`` of new
    #: output, split into chunks the API accepts; the API redacts and applies its
    #: own 256 KiB per-attempt ring buffer.
    log_ship_interval_s: float = 5.0
    log_ship_min_bytes: int = 16 * 1024
    log_ship_batch_bytes: int = 256 * 1024
    log_chunk_bytes: int = _LOG_CHUNK_MAX_BYTES
    child_python: str = sys.executable
    child_pythonpath: str = _DEFAULT_SDK_PATH
    #: Base URL handed to the hosted child. The SDK appends its own
    #: ``/api/algo-workers`` prefix, so this must be a host root; empty means
    #: "derive from ``base_url``" (see ``derive_child_base_url``).
    child_base_url: str = ""
    child_uid: Optional[int] = None
    child_gid: Optional[int] = None
    api_timeout_s: float = 10.0
    #: Bound on consecutive failed progress observations before failing closed
    #: (we must not renew the parent heartbeat forever while progress is unseen).
    progress_observation_max_failures: int = 3
    #: When true, startup fails unless child uid+gid are configured (identity
    #: separation is required, e.g. in the container).
    require_identity_separation: bool = False
    #: Test-only bound on how long to observe a child before treating it as hung.
    observe_timeout_s: Optional[float] = None
    #: Read-only health snapshot the loop publishes for the container
    #: healthcheck (empty means "<workspace>/state/health.json").
    health_file: str = ""

    def __post_init__(self) -> None:
        if not self.child_base_url:
            self.child_base_url = derive_child_base_url(self.base_url)
        self.validate()

    def validate(self) -> None:
        """Reject configurations that cannot be honoured safely."""
        problems: List[str] = []
        if self.lease_seconds <= 0:
            problems.append("lease_seconds must be > 0")
        if self.heartbeat_interval_s <= 0:
            problems.append("heartbeat_interval_s must be > 0")
        # The lease must comfortably outlive several heartbeat intervals.
        if self.heartbeat_interval_s > self.lease_seconds * 0.5:
            problems.append("heartbeat_interval_s must be <= half of lease_seconds")
        if self.progress_poll_s <= 0:
            problems.append("progress_poll_s must be > 0")
        if self.term_grace_s < 0:
            problems.append("term_grace_s must be >= 0")
        if self.startup_grace_s < 0:
            problems.append("startup_grace_s must be >= 0")
        if self.max_log_bytes < 1024:
            problems.append("max_log_bytes must be >= 1024")
        if self.concurrency < 1:
            problems.append("concurrency must be >= 1")
        if self.log_ship_interval_s <= 0:
            problems.append("log_ship_interval_s must be > 0")
        if self.log_ship_min_bytes < 1:
            problems.append("log_ship_min_bytes must be >= 1")
        if self.log_ship_batch_bytes < 1024:
            problems.append("log_ship_batch_bytes must be >= 1024")
        if not 1 <= self.log_chunk_bytes <= _LOG_CHUNK_MAX_BYTES:
            problems.append("log_chunk_bytes must be between 1 and 16384")
        elif self.log_ship_batch_bytes < self.log_chunk_bytes:
            problems.append("log_ship_batch_bytes must be >= log_chunk_bytes")
        if self.progress_observation_max_failures < 1:
            problems.append("progress_observation_max_failures must be >= 1")
        if (self.child_uid is None) != (self.child_gid is None):
            problems.append("child_uid and child_gid must be set together")
        if self.require_identity_separation and (self.child_uid is None or self.child_gid is None):
            problems.append(
                "identity separation is required but child_uid/child_gid are not configured"
            )
        if problems:
            raise ValueError("invalid supervisor configuration: " + "; ".join(problems))

    @classmethod
    def from_env(cls, environ: Optional[Dict[str, str]] = None) -> "SupervisorConfig":
        env = os.environ if environ is None else environ
        base_url = env.get("HOSTED_SUPERVISOR_BASE_URL")
        credential = env.get("HOSTED_SUPERVISOR_CREDENTIAL")
        if not base_url or not credential:
            raise RuntimeError(
                "HOSTED_SUPERVISOR_BASE_URL and HOSTED_SUPERVISOR_CREDENTIAL are required"
            )
        def _f(name: str, default: float) -> float:
            value = env.get(name)
            return float(value) if value else default

        def _i(name: str) -> Optional[int]:
            value = env.get(name)
            return int(value) if value else None

        def _b(name: str, default: bool = False) -> bool:
            value = env.get(name)
            if value is None:
                return default
            return str(value).strip().lower() in {"1", "true", "yes", "on"}

        session_capacity = env.get("HOSTED_SESSION_CAPACITY", "0") == "1"
        if session_capacity and not env.get("HOSTED_SUPERVISOR_CONCURRENCY"):
            raise ValueError("Explicit supervisor concurrency is required for session capacity")
        return cls(
            base_url=base_url,
            session_capacity=session_capacity,
            credential=credential,
            workspace_root=env.get("HOSTED_SUPERVISOR_WORKSPACE", "supervisor-workspace"),
            lease_owner=env.get("HOSTED_SUPERVISOR_LEASE_OWNER") or f"{socket.gethostname()}:{os.getpid()}",
            concurrency=int(env.get("HOSTED_SUPERVISOR_CONCURRENCY") or 3),
            lease_seconds=_f("HOSTED_SUPERVISOR_LEASE_SECONDS", 120.0),
            heartbeat_interval_s=_f("HOSTED_SUPERVISOR_HEARTBEAT_INTERVAL_S", 30.0),
            startup_grace_s=_f("HOSTED_SUPERVISOR_STARTUP_GRACE_S", 30.0),
            progress_poll_s=_f("HOSTED_SUPERVISOR_PROGRESS_POLL_S", 5.0),
            term_grace_s=_f("HOSTED_SUPERVISOR_TERM_GRACE_S", 10.0),
            max_log_bytes=int(_f("HOSTED_SUPERVISOR_MAX_LOG_BYTES", 5 * 1024 * 1024)),
            log_ship_interval_s=_f("HOSTED_SUPERVISOR_LOG_SHIP_INTERVAL_S", 5.0),
            log_ship_min_bytes=int(_f("HOSTED_SUPERVISOR_LOG_SHIP_MIN_BYTES", 16 * 1024)),
            log_ship_batch_bytes=int(_f("HOSTED_SUPERVISOR_LOG_SHIP_BATCH_BYTES", 256 * 1024)),
            child_python=env.get("HOSTED_SUPERVISOR_CHILD_PYTHON", sys.executable),
            child_pythonpath=env.get("HOSTED_SUPERVISOR_CHILD_PYTHONPATH", _DEFAULT_SDK_PATH),
            child_base_url=env.get("HOSTED_SUPERVISOR_CHILD_BASE_URL") or "",
            child_uid=_i("HOSTED_SUPERVISOR_CHILD_UID"),
            child_gid=_i("HOSTED_SUPERVISOR_CHILD_GID"),
            api_timeout_s=_f("HOSTED_SUPERVISOR_API_TIMEOUT_S", 10.0),
            progress_observation_max_failures=int(_f("HOSTED_SUPERVISOR_PROGRESS_OBS_MAX_FAILURES", 3)),
            require_identity_separation=_b("HOSTED_SUPERVISOR_REQUIRE_IDENTITY_SEPARATION", False),
            health_file=env.get("HOSTED_SUPERVISOR_HEALTH_FILE") or "",
        )

    def workspace(self) -> Path:
        return Path(self.workspace_root)

    def health_path(self) -> Path:
        if self.health_file:
            return Path(self.health_file)
        return self.workspace() / "state" / "health.json"


@dataclass
class AttemptRecord:
    """Nonsecret local attempt identity, persisted before it is needed.

    Never contains the child token, the session nonce or the supervisor
    credential. It exists so a crash between steps is visible and cleanup is
    retryable.
    """

    job_id: str
    strategy_id: Optional[str] = None
    attempt: Optional[int] = None
    lease_owner: Optional[str] = None
    lease_epoch: Optional[int] = None
    run_id: Optional[str] = None
    version_id: Optional[str] = None
    source_sha256: Optional[str] = None
    phase: str = "claimed"
    identity: Optional[Dict[str, Any]] = None
    log_ref: Optional[str] = None
    error: Optional[str] = None
    cleanup_retries: List[float] = field(default_factory=list)
    updated_at: str = field(default_factory=lambda: _utcnow().isoformat())

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    def is_lost_cleanup(self) -> bool:
        return self.phase == "cleanup_required" and "process_identity_lost" in str(self.error or "").split(",")


class HostedSupervisor:
    def __init__(
        self,
        config: SupervisorConfig,
        *,
        api: Optional[LifecycleApiClient] = None,
        spawn: Callable[..., Any] = proc.spawn_child,
        terminate_identity: Callable[..., str] = proc.terminate_identity,
        identity_is_current: Callable[..., bool] = proc.identity_is_current,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = _utcnow,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.api = api or LifecycleApiClient(
            config.base_url, config.credential, timeout=config.api_timeout_s
        )
        self._spawn = spawn
        self._terminate_identity = terminate_identity
        self._identity_is_current = identity_is_current
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._workspace = config.workspace()
        self._active: Dict[str, Any] = {}
        #: Byte offset of the child log already handed to the API, per job. Keeps
        #: live and final shipments from duplicating each other.
        self._log_offsets: Dict[str, int] = {}
        self._state_lock = threading.Lock()
        self._cleanup_jobs: set[str] = set()
        self._stopping = False
        self._prepare_workspace()
        self._practice = PracticeRetention(self._workspace, clock=wall_clock)
        self._next_practice_prune = 0.0
        self.health = SupervisorHealth(config.health_path())

    def _prepare_workspace(self) -> None:
        """Create the supervisor-owned layout with child-safe permissions.

        - workspace root: ``0711`` (traversable, not listable)
        - ``attempts``: ``0700`` — authoritative records, child-inaccessible
        - ``logs``: ``0700``
        - ``source``: ``0755`` dirs (child can traverse/read), files ``0444``
        - ``scratch``: per-job, chowned to the child uid/gid when configured
        """
        root = self._workspace
        root.mkdir(parents=True, exist_ok=True)
        os.chmod(root, 0o711)
        for name, mode in (("attempts", 0o700), ("logs", 0o700), ("source", 0o755), ("scratch", 0o755)):
            directory = root / name
            directory.mkdir(parents=True, exist_ok=True)
            os.chmod(directory, mode)

    # -- paths --------------------------------------------------------------

    def _attempt_path(self, job_id: str) -> Path:
        return self._workspace / "attempts" / f"{job_id}.json"

    def _log_path(self, job_id: str, attempt: int = 1) -> Path:
        if attempt > 1:
            job_id = f"{job_id}.attempt-{attempt}"
        return self._workspace / "logs" / f"{job_id}.log"

    def _scratch_path(self, job_id: str) -> Path:
        return self._workspace / "scratch" / job_id

    def _attempt_scratch(self, job_id: str, attempt: int) -> Path:
        return self._scratch_path(job_id if attempt == 1 else f"{job_id}.attempt-{attempt}")

    def _finish_practice(self, job_id: str, attempt: int) -> None:
        try:
            self._practice.finish(self._attempt_scratch(job_id, attempt).name)
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("hosted_practice_retention_unavailable")

    def _reserve_practice(self, env: Dict[str, str], launch: Dict[str, Any], scratch: Path) -> None:
        options = (launch.get("params") or {}).get("practice_recording")
        if launch.get("execution_mode") != "paper" or not isinstance(options, dict) or options.get("enabled") is not True:
            return
        size = options.get("max_bytes", DEFAULT_TAPE_BYTES)
        env[ENV_PRACTICE_TAPE_LIMIT] = "0"
        try:
            if self._practice.reserve(scratch.name, size):
                env[ENV_PRACTICE_TAPE_LIMIT] = str(size)
                return
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("hosted_practice_retention_unavailable")
        logger.warning("hosted_practice_recording_not_reserved")

    def _source_path(self, job_id: str, version_id: str) -> Path:
        return self._workspace / "source" / job_id / f"{version_id}.py"

    def _persist(self, record: AttemptRecord) -> None:
        record.updated_at = self._wall_clock().isoformat()
        path = self._attempt_path(record.job_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(record.to_json(), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        with self._state_lock:
            if record.phase == "cleanup_required":
                self._cleanup_jobs.add(record.job_id)
            else:
                self._cleanup_jobs.discard(record.job_id)

    def _read_attempt_record(self, path: Path) -> Optional[AttemptRecord]:
        try:
            return AttemptRecord(**json.loads(path.read_text(encoding="utf-8")))
        except (OSError, TypeError, ValueError):
            logger.warning("supervisor_attempt_record_unreadable", extra={"path": str(path)})
            return None

    def _load_records(self) -> List[AttemptRecord]:
        directory = self._workspace / "attempts"
        if not directory.is_dir():
            return []
        records: List[AttemptRecord] = []
        for path in sorted(directory.glob("*.json")):
            record = self._read_attempt_record(path)
            if record is not None:
                records.append(record)
        return records

    # -- discovery ----------------------------------------------------------

    def discover(self) -> List[Dict[str, Any]]:
        return self.api.list_jobs(status="queued", limit=50)

    def _discover_with_health(self) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, str]]]:
        try:
            jobs = self.discover()
        except SupervisorApiError as exc:
            denied = int(exc.status_code or 0) in (401, 403)
            failure = "api_denied" if denied else "api_error"
            self._record_health(failure, auth_failed=denied)
            return [], {"status": failure, "reason": f"http_{exc.status_code}"}
        except SupervisorTransportError as exc:
            self._record_health("api_unreachable")
            return [], {"status": "api_unreachable", "reason": str(exc)[:200]}
        self._record_health(None)
        return jobs, None

    def _scan_child_jobs(self, proc_root: Path = Path("/proc")) -> Optional[set[str]]:
        """Read job IDs from hosted source paths, including children of an older runner."""
        child_uid = self.config.child_uid if self.config.child_uid is not None else os.geteuid()
        child_jobs: set[str] = set()
        try:
            pids = {path.name for path in proc_root.iterdir() if path.name.isdecimal()}
            for pid in pids - {str(os.getpid())}:
                path = proc_root / pid
                try:
                    status = dict(line.split(":", 1) for line in (path / "status").read_text().splitlines())
                    if status["State"].split()[0] in {"Z", "X"}:
                        continue
                    argv = (path / "cmdline").read_bytes().split(b"\0")
                except (FileNotFoundError, ProcessLookupError):
                    continue  # The process exited during this scan.
                if len(argv) > 3 and argv[1:3] == [b"-m", b"kite_algo_worker.hosted"]:
                    source = Path(os.fsdecode(argv[3]))
                    if source.parent.parent.name == "source" and source.suffix == ".py":
                        child_jobs.add(source.parent.name)
                        continue
                # A descendant can have a different command line. An unidentified
                # process under the worker UID leaves cleanup unproven.
                if str(child_uid) in status["Uid"].split():
                    return None
            if any(path.name.isdecimal() and path.name not in pids for path in proc_root.iterdir()):
                return None  # A process forked or appeared during the scan.
        except (OSError, ValueError, KeyError, IndexError):
            return None
        return child_jobs

    def _recover_orphans(self, supervising=()) -> None:
        jobs = []
        after_job_id = ""
        try:
            while True:
                page = self.api.list_orphan_candidates(after_job_id=after_job_id, limit=_ORPHAN_PAGE_SIZE)
                jobs.extend(page)
                if len(page) < _ORPHAN_PAGE_SIZE:
                    break
                after_job_id = page[-1]["job_id"]
        except (SupervisorApiError, SupervisorTransportError):
            logger.warning("hosted_supervisor_orphan_discovery_failed", exc_info=True)
            return
        with self._state_lock:
            tracked_jobs = set(self._active).union(supervising)
        candidates = []
        for job in jobs:
            job_id = job["job_id"]
            if job_id in tracked_jobs:
                logger.warning("hosted_supervisor_orphan_process_tracked", extra={"job_id": job_id})
                continue
            path = self._attempt_path(job_id)
            record = None
            if path.exists():
                record = self._read_attempt_record(path)
                if record is None or not record.is_lost_cleanup() or (
                    record.job_id, record.lease_epoch, record.attempt
                ) != (job_id, job["lease_epoch"], job["attempt"]):
                    continue
            candidates.append((job, record))
        if not candidates:
            return
        child_jobs = self._scan_child_jobs()
        for job, record in candidates:
            job_id = job["job_id"]
            if child_jobs is None or job_id in child_jobs:
                logger.warning("hosted_supervisor_orphan_process_unproven", extra={"job_id": job_id})
                continue
            try:
                result = self.api.recover(
                    job_id, lease_owner=self.config.lease_owner, lease_epoch=job["lease_epoch"],
                    attempt=job["attempt"], orphan_cleanup_confirmed=True,
                )
            except (SupervisorApiError, SupervisorTransportError) as exc:
                if isinstance(exc, SupervisorApiError) and exc.is_conflict:
                    continue
                logger.warning("hosted_supervisor_orphan_recovery_failed", extra={"job_id": job_id}, exc_info=True)
                return
            if record is not None and result.get("reason") == "lease_expired_orphan":
                record.phase = "cleanup_resolved"
                record.error = None
                self._persist(record)

    # -- cleanup helper -----------------------------------------------------

    _TERMINAL_STATUSES = {"recovery_required", "stopped", "failed"}

    def _state_or_none(
        self, job_id: str, epoch: int, attempt: int, *, lease_owner: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        try:
            return self.api.job_state(
                job_id, lease_owner=lease_owner or self.config.lease_owner, lease_epoch=epoch, attempt=attempt
            )
        except (SupervisorApiError, SupervisorTransportError):
            return None

    def _report_process_cleanup(
        self, job_id: str, epoch: int, attempt: int, state: str, *, lease_owner: Optional[str] = None,
    ) -> bool:
        """Best-effort attempt-bound cleanup evidence report (never raises)."""
        try:
            self.api.process_cleanup(
                job_id,
                lease_owner=lease_owner or self.config.lease_owner,
                lease_epoch=epoch,
                attempt=attempt,
                state=state,
            )
            return True
        except Exception as exc:  # best effort; local control flow is unaffected
            error = type(exc).__name__
            if isinstance(exc, SupervisorApiError):
                error = f"HTTP {exc.status_code} {exc.reason or ''}".rstrip()
            logger.warning(
                "hosted_supervisor_process_cleanup_report_failed: %s", error,
                extra={"job_id": job_id, "state": state},
            )
            return False

    # -- logs ---------------------------------------------------------------

    def _log_offset(self, job_id: str) -> int:
        with self._state_lock:
            return int(self._log_offsets.get(job_id, 0))

    def _set_log_offset(self, job_id: str, offset: int) -> None:
        with self._state_lock:
            self._log_offsets[job_id] = int(offset)

    def _unshipped_log_bytes(self, job_id: str, attempt: int = 1) -> int:
        try:
            size = self._log_path(job_id, attempt).stat().st_size
        except OSError:
            return 0
        return max(0, size - self._log_offset(job_id))

    def _ship_logs(self, job_id: str, epoch: int, attempt: int, *, live: bool) -> bool:
        """Push the next unshipped log bytes to the API (best effort, never raises).

        Bounded per call (``log_ship_batch_bytes``) and **idempotent by offset**:
        only bytes past the last *confirmed* shipment are read, and the offset
        advances only after the API accepts them. The final shipment therefore
        resumes exactly where the last live shipment stopped and never
        duplicates it. The API redacts and applies its own per-attempt cap; the
        supervisor does not assume the API can read its filesystem.

        ``live`` marks a shipment taken while the child is still running, so the
        API can record that logs really were streamed (vs. only collected after
        termination).
        """
        offset = self._log_offset(job_id)
        try:
            with open(self._log_path(job_id, attempt), "rb") as stream:
                stream.seek(offset)
                raw = stream.read(self.config.log_ship_batch_bytes)
        except OSError:
            return False
        if not raw:
            return False
        text, consumed = _decode_complete_utf8(raw)
        if not text:
            # Only an incomplete trailing character: wait for the next byte.
            return False
        chunks = _split_by_utf8_bytes(text, self.config.log_chunk_bytes)
        try:
            self.api.process_logs(
                job_id,
                lease_owner=self.config.lease_owner,
                lease_epoch=epoch,
                attempt=attempt,
                chunks=chunks,
                live=live,
            )
        except Exception as exc:  # best effort; the offset stays put for a retry
            logger.warning(
                "hosted_supervisor_log_ship_failed",
                extra={"job_id": job_id, "error": type(exc).__name__},
            )
            return False
        self._set_log_offset(job_id, offset + consumed)
        return True

    def _ship_logs_final(self, job_id: str, epoch: int, attempt: int) -> bool:
        """Drain every remaining log byte after the child is gone.

        The local log file is bounded by ``max_log_bytes``; this loops the
        bounded per-call shipment until it is exhausted so the final snapshot is
        complete without a single unbounded request.
        """
        batch = max(1, int(self.config.log_ship_batch_bytes))
        max_requests = (int(self.config.max_log_bytes) // batch) + 2
        shipped = False
        for _ in range(max(1, max_requests)):
            if not self._ship_logs(job_id, epoch, attempt, live=False):
                break
            shipped = True
        return shipped

    def _authority_check(self, job_id: str, epoch: int, attempt: int) -> Dict[str, Any]:
        """Full pre-spawn authority check: state, desired state, lease, attempt.

        Returns ``{"ok": bool, "reason": str|None, "state": dict|None}``. This
        **fails closed**: any required authority field that is missing,
        unreadable or mismatched refuses spawning.
        """
        state = self._state_or_none(job_id, epoch, attempt)
        if state is None:
            return {"ok": False, "reason": "HOSTED_AUTHORITY_UNREADABLE", "state": None}
        if str(state.get("status") or "") not in {"starting", "running"}:
            return {"ok": False, "reason": "HOSTED_ATTEMPT_FENCED", "state": state}
        if str(state.get("desired_state") or "") != "started":
            return {"ok": False, "reason": "HOSTED_ATTEMPT_STOPPED", "state": state}

        epoch_field = state.get("lease_epoch")
        attempt_field = state.get("attempt")
        if epoch_field is None or attempt_field is None:
            # Missing epoch/attempt cannot prove authority: refuse.
            return {"ok": False, "reason": "HOSTED_AUTHORITY_INCOMPLETE", "state": state}
        try:
            if int(epoch_field) != int(epoch) or int(attempt_field) != int(attempt):
                return {"ok": False, "reason": "HOSTED_LEASE_AUTHORITY_MISMATCH", "state": state}
        except (TypeError, ValueError):
            return {"ok": False, "reason": "HOSTED_AUTHORITY_INCOMPLETE", "state": state}

        lease_until = state.get("lease_until")
        if not lease_until:
            # A missing/unreadable lease cannot prove a live lease: refuse.
            return {"ok": False, "reason": "HOSTED_LEASE_UNREADABLE", "state": state}
        try:
            if datetime.fromisoformat(str(lease_until).replace("Z", "+00:00")) <= self._wall_clock():
                return {"ok": False, "reason": "HOSTED_LEASE_EXPIRED", "state": state}
        except ValueError:
            return {"ok": False, "reason": "HOSTED_LEASE_UNREADABLE", "state": state}
        return {"ok": True, "reason": None, "state": state}

    def _fail_closed(
        self, job_id: str, epoch: int, attempt: int, *, reason: str, lease_owner: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fence while the lease is live, recover once expired, then confirm.

        Cleanup is considered resolved **only** when the API confirms it with a
        2xx response or an **authenticated state read** proves a terminal
        condition. An error code such as ``HOSTED_ATTEMPT_FENCED``/``..STOPPED``
        is *not* treated as proof — the state read is required. Any 403/409/5xx
        or transport error, and a still-live lease, leaves ``cleanup_required``
        so the caller keeps the retry record and never claims success.
        """
        lease_owner = lease_owner or self.config.lease_owner
        report: Dict[str, Any] = {
            "fence": "not_attempted",
            "recover": "not_attempted",
            "terminal_confirmed": False,
            "cleanup_required": True,
        }

        def _try_fence() -> str:
            try:
                self.api.fence(
                    job_id, lease_owner=lease_owner, lease_epoch=epoch, attempt=attempt, reason=reason
                )
                return "ok"
            except SupervisorApiError as exc:
                return exc.reason or f"http_{exc.status_code}"
            except SupervisorTransportError:
                return "transport_error"

        def _try_recover() -> str:
            try:
                self.api.recover(
                    job_id, lease_owner=lease_owner, lease_epoch=epoch, attempt=attempt, reason=reason
                )
                return "ok"
            except SupervisorApiError as exc:
                return exc.reason or f"http_{exc.status_code}"
            except SupervisorTransportError:
                return "transport_error"

        outcome = _try_fence()
        report["fence"] = outcome
        if outcome == "ok":
            report["cleanup_required"] = False
            report["terminal_confirmed"] = True
            return report
        if outcome in {"HOSTED_LEASE_EXPIRED", "HOSTED_LEASE_STILL_LIVE"}:
            recover_outcome = _try_recover()
            report["recover"] = recover_outcome
            if recover_outcome == "ok":
                report["cleanup_required"] = False
                report["terminal_confirmed"] = True
                return report

        # Everything else (including HOSTED_ATTEMPT_FENCED/STOPPED) must be
        # confirmed by an authenticated state read.
        state = self._state_or_none(job_id, epoch, attempt, lease_owner=lease_owner)
        if state is not None and str(state.get("status") or "") in self._TERMINAL_STATUSES:
            report["cleanup_required"] = False
            report["terminal_confirmed"] = True
            report["state_status"] = state.get("status")
        return report

    def _resolve_record(self, record: AttemptRecord, *, reason: str) -> Dict[str, Any]:
        """Resolve one interrupted record: terminate any process, then confirm.

        Returns ``{"resolved": bool, "process": str|None, "notes": [...]}``.
        """
        notes: List[str] = []
        process_result: Optional[str] = None
        if record.identity:
            try:
                identity = proc.ProcessIdentity.from_dict(record.identity)
                process_result = self._terminate_identity(identity, self.config.term_grace_s)
            except Exception as exc:  # pragma: no cover - defensive
                process_result = "identity_unreadable"
                notes.append(f"identity_unreadable:{type(exc).__name__}")
        elif record.is_lost_cleanup():
            process_result = "identity_lost"
        if process_result == "group_unresolved":
            notes.append("process_group_unresolved")
        elif process_result == "identity_lost":
            notes.append("process_identity_lost")

        authority_ok = True
        if record.lease_epoch is not None and record.attempt is not None:
            epoch, attempt = int(record.lease_epoch), int(record.attempt)
            if process_result == "identity_lost":
                state = self._state_or_none(record.job_id, epoch, attempt, lease_owner=record.lease_owner) or {}
                if state.get("process_cleanup_state") == "confirmed":
                    self._finish_practice(record.job_id, attempt)
                if state.get("status") in self._TERMINAL_STATUSES:
                    return {"resolved": True, "process": process_result, "notes": notes}
                if record.is_lost_cleanup() or state.get("process_cleanup_state") != "confirmed":
                    # A normal fence would remove the job from orphan discovery
                    # before the sweep can prove absence and release its session.
                    return {"resolved": False, "process": process_result, "notes": notes}
            cleanup = self._fail_closed(
                record.job_id, epoch, attempt, reason=reason, lease_owner=record.lease_owner,
            )
            authority_ok = not cleanup["cleanup_required"]
            # Report attempt-bound process-cleanup evidence for the operator.
            if record.phase == "spawning" and not record.identity:
                process_state = "unresolved"  # an unrecorded child may exist
            elif record.identity is None:
                process_state = "confirmed"  # nothing was spawned
            elif process_result in {
                "exited", "terminated", "killed", "group_terminated", "group_killed", "clean", "identity_lost",
            }:
                process_state = "confirmed"
            else:
                process_state = "unresolved"
            self._report_process_cleanup(
                record.job_id, epoch, attempt, process_state, lease_owner=record.lease_owner,
            )
            if process_state == "confirmed" and (
                record.identity and process_result != "identity_lost"
                or record.phase in {"claiming", "claimed", "prepared"}
            ):
                self._finish_practice(record.job_id, attempt)
        elif record.phase not in {"claiming", "claim_refused", "api_unreachable"}:
            authority_ok = True

        resolved = authority_ok and "process_group_unresolved" not in notes
        return {"resolved": resolved, "process": process_result, "notes": notes}

    def _retry_record(self, record: AttemptRecord) -> Dict[str, Any]:
        outcome = self._resolve_record(record, reason="cleanup_retry")
        if outcome["resolved"]:
            record.phase = "fenced" if not outcome["notes"] else "cleanup_resolved"
            record.error = ",".join(outcome["notes"]) or None
        else:
            record.error = ",".join(outcome["notes"] + ["cleanup_unresolved"])
        self._persist(record)
        return {"job_id": record.job_id, **outcome, "phase": record.phase}

    def retry_cleanup(self) -> List[Dict[str, Any]]:
        """Operator-requested cleanup can retry even during a backoff."""
        return [self._retry_record(r) for r in self._load_records() if r.phase == "cleanup_required"]

    def _recovery_pass(self, supervising=()) -> None:
        """Retry cleanup only. Never re-prepare a child or renew an old lease."""
        if self._stopping:
            return
        self._recover_orphans(supervising)
        # The API owns the live restart decision. Never transfer an old
        # process or reissue a credential in the cleanup pass itself.
        restore = getattr(self.api, "restore_sessions", None)
        if restore is not None:
            try:
                restore()
            except (SupervisorApiError, SupervisorTransportError):
                logger.warning("hosted_session_restore_unavailable", exc_info=True)
        with self._state_lock:
            candidates = self._cleanup_jobs.difference(self._active, supervising)
        # Limit each pass to one potentially slow process/API cleanup. Child
        # supervision and heartbeat threads continue independently throughout.
        for job_id in sorted(candidates):
            record = self._read_attempt_record(self._attempt_path(job_id))
            if not record or record.phase != "cleanup_required" or record.is_lost_cleanup():
                continue
            now = self._wall_clock().timestamp()
            retries = [t for t in record.cleanup_retries if now - t < _CLEANUP_WINDOW_S]
            if len(retries) >= len(_CLEANUP_BACKOFF_S):
                continue
            if now - datetime.fromisoformat(record.updated_at).timestamp() < _CLEANUP_BACKOFF_S[len(retries)]:
                continue
            # Debit the retry before any side effect so a reboot cannot reset it.
            record.cleanup_retries = [*retries, now]
            self._persist(record)
            result = self._retry_record(record)
            if not result["resolved"]:
                exhausted = len(record.cleanup_retries) == len(_CLEANUP_BACKOFF_S)
                reason = "cleanup_retry_exhausted" if exhausted else "cleanup_unresolved"
                if exhausted:
                    record.error = f"{record.error},{reason}"
                    self._persist(record)
                logger.error("hosted_supervisor_recovery_blocked", extra={"job_id": job_id, "reason": reason})
            break

    def startup_recover(self) -> List[Dict[str, Any]]:
        """Inspect persisted records after a restart and resolve interrupted work.

        Never reattaches or replays. Verifies recorded identity before touching a
        process, terminates surviving managed work, and explicitly resolves
        interrupted pre-spawn/post-spawn states (including the
        spawn-to-identity-persistence window, where the record is ``spawning``
        with no identity: no signal is sent — the attempt is fenced so any
        unrecorded child loses its authority).
        """
        actions: List[Dict[str, Any]] = []
        for record in self._load_records():
            phase = record.phase
            if phase in {"conflict", "claim_refused", "prepare_failed"}:
                # Not our attempt / already handled server-side: do not touch.
                continue
            if phase in {"recovered", "fenced", "failed_closed", "cleanup_resolved", "authority_lost", "spawn_failed"}:
                continue
            if phase == "cleanup_required" and record.cleanup_retries:
                # A reboot resumes the same backoff and budget.
                with self._state_lock:
                    self._cleanup_jobs.add(record.job_id)
                actions.append({"job_id": record.job_id, "phase": phase, "resolved": False})
                continue
            if phase == "cleanup_required":
                outcome = self._resolve_record(record, reason="startup_cleanup")
            elif phase == "running":
                outcome = self._resolve_record(record, reason="startup_recovered_running")
            elif phase in {"claiming", "claimed", "prepared", "spawning"}:
                # No (or an unrecorded) process; fence/recover the authority.
                if phase == "spawning" and not record.identity:
                    actions.append({"job_id": record.job_id, "phase": phase, "note": "identity_unrecorded"})
                outcome = self._resolve_record(record, reason=f"startup_interrupted_{phase}")
            else:
                continue
            if outcome["resolved"]:
                record.phase = "cleanup_resolved" if outcome["notes"] else "fenced"
                record.error = ",".join(outcome["notes"]) or None
            else:
                record.phase = "cleanup_required"
                record.error = ",".join(outcome["notes"] + ["cleanup_unresolved"])
            self._persist(record)
            actions.append({"job_id": record.job_id, "phase": record.phase, **outcome})
        return actions

    # -- child environment --------------------------------------------------

    def _child_env(self, config: Dict[str, Any], scratch: Path) -> Dict[str, str]:
        # Explicit allowlist built from scratch: no inherited environment, no
        # supervisor credential, no DB/broker secrets.
        return {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(scratch),
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": self.config.child_pythonpath,
            # Numerical runtime bounds. The child runs under RLIMIT_AS (2 GiB);
            # an unbounded BLAS/OpenMP/Numba thread pool allocates one large
            # stack per thread and can exhaust that address space while merely
            # importing numpy/numba. Bounding the pools here keeps containment
            # intact (the limits above are NOT relaxed) and keeps the documented
            # runner profile — pandas/numpy/numba — inside its own budget.
            # These names are an explicit allowlist, not a shell passthrough.
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "NUMEXPR_NUM_THREADS": "1",
            "VECLIB_MAXIMUM_THREADS": "1",
            "NUMBA_NUM_THREADS": "1",
            # Numba's on-disk JIT cache goes to the child's own writable scratch
            # (HOME already points there; this makes it explicit and stable).
            "NUMBA_CACHE_DIR": str(scratch / ".numba-cache"),
            ENV_BASE_URL: self.config.child_base_url or derive_child_base_url(self.config.base_url),
            ENV_WORKER_TOKEN: config["worker_token"],
            ENV_RUN_ID: config["run_id"],
            ENV_SESSION_NONCE: config["session_nonce"],
            ENV_TEMPLATE_ID: config["template_id"],
            ENV_ACCOUNT_SCOPE: config["account_scope"],
            ENV_MODE: config["execution_mode"],
            ENV_PARAMS: json.dumps(config.get("params") or {}, separators=(",", ":")),
            ENV_SCRATCH: str(scratch),
        }

    def _child_command(self, source_path: Path) -> List[str]:
        return [self.config.child_python, "-m", "kite_algo_worker.hosted", str(source_path)]

    # -- source -------------------------------------------------------------

    def _write_source(self, job_id: str, version_id: str, source: str, expected_sha: str) -> Path:
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
        if digest != expected_sha:
            raise ValueError("source hash mismatch")
        path = self._source_path(job_id, version_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Traversable/readable by the child, owned and writable only by the
        # supervisor: the child can read its source but cannot alter it.
        os.chmod(self._workspace / "source", 0o755)
        os.chmod(path.parent, 0o755)
        path.write_text(source, encoding="utf-8")
        os.chmod(path, 0o444)
        return path

    def _prepare_scratch(self, scratch: Path) -> None:
        """Create a child-usable scratch dir (owned by the child uid when set)."""
        scratch.mkdir(parents=True, exist_ok=True)
        if self.config.child_uid is not None:
            try:
                os.chown(scratch, self.config.child_uid, self.config.child_gid)
            except OSError as exc:
                if self.config.require_identity_separation:
                    raise RuntimeError(
                        f"cannot set child ownership on scratch {scratch}: {exc}"
                    ) from exc
                logger.warning("supervisor_scratch_chown_failed", extra={"path": str(scratch)})
        os.chmod(scratch, 0o700)
        # Numba's JIT cache lives inside the child's scratch (NUMBA_CACHE_DIR in
        # ``_child_env``); create it here so a JIT-compiling strategy never has
        # to fail on a missing cache directory.
        cache_dir = scratch / _NUMBA_CACHE_DIRNAME
        cache_dir.mkdir(exist_ok=True)
        if self.config.child_uid is not None:
            try:
                os.chown(cache_dir, self.config.child_uid, self.config.child_gid)
            except OSError as exc:
                if self.config.require_identity_separation:
                    raise RuntimeError(
                        f"cannot set child ownership on numeric cache {cache_dir}: {exc}"
                    ) from exc
                logger.warning("supervisor_cache_chown_failed", extra={"path": str(cache_dir)})

    # -- supervision --------------------------------------------------------

    def _progress_stale(self, state: Dict[str, Any], started_monotonic: float) -> bool:
        deadline = float(state.get("progress_deadline_s") or 0)
        if deadline <= 0:
            return False
        graceful = deadline + self.config.startup_grace_s
        marker = state.get("last_progress_at")
        if not marker:
            return (self._monotonic() - started_monotonic) > graceful
        try:
            last = datetime.fromisoformat(str(marker).replace("Z", "+00:00"))
        except ValueError:
            return False
        age = (self._wall_clock() - last).total_seconds()
        return age > graceful

    def run_once(
        self, job_id: Optional[str] = None, *, max_children: Optional[int] = None
    ) -> Dict[str, Any]:
        """Claim and supervise one cycle of queued work.

        A named ``job_id`` is supervised alone. Otherwise up to ``concurrency``
        children run at once, each with its own lease, heartbeat, progress and
        stop handling; freed slots are refilled from the queued work until the
        queue is drained. A single supervised job keeps the historical
        single-result shape; several return an aggregate ``results`` list.
        """
        jobs, failure = self._discover_with_health()
        if failure is not None:
            return failure
        if job_id is not None:
            jobs = [entry for entry in jobs if str(entry.get("job_id")) == job_id]
            if not jobs:
                return {"status": "not_found", "job_id": job_id}
            return self._supervise_safe(jobs[0])
        self._recovery_pass()
        if not jobs:
            return {"status": "idle"}
        limit = max(1, int(self.config.concurrency if max_children is None else max_children))
        results = self._supervise_concurrent(jobs, limit=limit)
        if not results and self.config.session_capacity and limit == 1 and all(job.get("session_job") for job in jobs):
            return {"status": "session_capacity_reached", "count": 0}
        if len(results) == 1:
            return results[0]
        return {"status": "supervised", "count": len(results), "results": results}

    def _supervise_safe(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        """Run one child's full lifecycle, converting any escape into a result.

        ``_supervise`` already contains its own child/observation failures; this
        outer guard keeps one job's unexpected error from tearing down its
        concurrently supervised siblings.
        """
        try:
            return self._supervise(entry)
        except BaseException as exc:  # pragma: no cover - defensive per-child guard
            job_id = str(entry.get("job_id"))
            logger.exception("hosted_supervisor_child_failed", extra={"job_id": job_id})
            return {
                "status": "supervisor_exception",
                "job_id": job_id,
                "error": f"{type(exc).__name__}: {exc}",
            }

    def _supervise_concurrent(
        self, jobs: List[Dict[str, Any]], *, limit: int
    ) -> List[Dict[str, Any]]:
        """Supervise up to ``limit`` children at once, refilling freed slots.

        Each child runs the unchanged ``_supervise`` path on its own thread, so
        every attempt keeps its own lease, heartbeat, progress poll, stop
        observation, fencing and recovery. An attempt that is already scheduled (or
        running) is never scheduled twice even if a re-discovery still reports
        it as queued before its claim lands.
        """
        results: List[Dict[str, Any]] = []
        scheduled: set = set()
        pending: List[Dict[str, Any]] = list(jobs)
        futures: Dict[Any, str] = {}
        sessions: set[str] = set()
        session_limit = max(0, limit - 1)

        def _next_candidate() -> Optional[Dict[str, Any]]:
            for index, entry in enumerate(pending):
                key = str(entry.get("job_id"))
                if (key, entry.get("attempt")) in scheduled or key in futures.values():
                    continue
                if self.config.session_capacity and entry.get("session_job"):
                    if len(sessions) >= session_limit:
                        continue
                    sessions.add(key)
                scheduled.add((key, entry.get("attempt")))
                return pending.pop(index)
            return None

        def _refill(pool: ThreadPoolExecutor, *, respect_stop: bool) -> None:
            # The first batch is always started: a stop request observed between
            # cycles must still terminate the child the loop owns rather than
            # silently dropping the attempt. Later refills -- and any discovery
            # of further queued work -- stop as soon as the flag is set, so a
            # stop request never claims new jobs.
            while len(futures) < limit:
                if respect_stop and self._stopping:
                    return
                entry = _next_candidate()
                if entry is None:
                    return
                futures[pool.submit(self._supervise_safe, entry)] = str(entry.get("job_id"))

        with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="hosted-child") as pool:
            _refill(pool, respect_stop=False)
            next_recovery = self._monotonic() + _RECOVERY_PERIOD_S
            while futures:
                done, _ = wait(
                    list(futures), timeout=min(self.config.progress_poll_s, _RECOVERY_PERIOD_S),
                    return_when=FIRST_COMPLETED,
                )
                for future in done:
                    sessions.discard(futures.pop(future))
                    results.append(future.result())
                if self._monotonic() >= next_recovery:
                    try:
                        self._recovery_pass(tuple(futures.values()))
                    except Exception:
                        logger.exception("hosted_supervisor_recovery_pass_failed")
                    next_recovery = self._monotonic() + _RECOVERY_PERIOD_S
                _refill(pool, respect_stop=True)
                if not self._stopping and (not done or len(futures) < limit):
                    discovered, failure = self._discover_with_health()
                    if failure is None:
                        pending[:] = discovered
                        _refill(pool, respect_stop=True)
        return results

    def _supervise(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        job_id = str(entry["job_id"])
        with self._state_lock:
            if job_id in self._cleanup_jobs:
                return {"job_id": job_id, "status": "cleanup_required", "cleanup_required": True}
        attempt = int(entry["attempt"])
        epoch = int(entry["lease_epoch"])
        record = AttemptRecord(
            job_id=job_id,
            strategy_id=str(entry.get("strategy_id") or "") or None,
            attempt=attempt,
            lease_owner=self.config.lease_owner,
            lease_epoch=epoch,
            phase="claiming",
        )
        self._persist(record)

        lease_until = (self._wall_clock() + timedelta(seconds=self.config.lease_seconds)).isoformat()
        try:
            claimed = self.api.claim(
                job_id,
                lease_owner=self.config.lease_owner,
                expected_lease_epoch=epoch,
                expected_attempt=attempt,
                lease_until=lease_until,
            )
        except SupervisorApiError as exc:
            record.phase = "claim_refused"
            record.error = exc.reason
            self._persist(record)
            return {"status": "claim_refused", "job_id": job_id, "reason": exc.reason}
        except SupervisorTransportError as exc:
            record.phase = "api_unreachable"
            record.error = str(exc)
            self._persist(record)
            return {"status": "api_unreachable", "job_id": job_id}

        epoch = int(claimed.get("lease_epoch", epoch + 1))
        record.lease_epoch = epoch
        record.phase = "claimed"
        self._persist(record)

        # Prepare EXACTLY once. Never replay on timeout, lost response or 409.
        try:
            launch = self.api.prepare(
                job_id, lease_owner=self.config.lease_owner, lease_epoch=epoch, attempt=attempt,
                child_isolation=os.getenv("HOSTED_SUPERVISOR_CHILD_ISOLATION") if attempt > 1 else None,
            )
        except SupervisorApiError as exc:
            if exc.is_conflict:
                record.phase = "conflict"
                record.error = exc.reason
                self._persist(record)
                return {"status": "conflict", "job_id": job_id, "reason": exc.reason}
            record.phase = "prepare_failed"
            record.error = exc.reason
            self._persist(record)
            return {"status": "prepare_failed", "job_id": job_id, "reason": exc.reason}
        except SupervisorTransportError as exc:
            report = self._fail_closed(job_id, epoch, attempt, reason="prepare_response_lost")
            record.phase = "cleanup_required" if report["cleanup_required"] else "failed_closed"
            record.error = str(exc)
            self._persist(record)
            return {"status": "prepare_response_lost", "job_id": job_id, **report}

        record.run_id = launch.get("run_id")
        record.version_id = launch.get("version_id")
        record.source_sha256 = launch.get("source_sha256")
        record.phase = "prepared"
        self._persist(record)
        expiry = launch.get("slot_expires_at")

        def fence_before_spawn(reason: str) -> Dict[str, Any]:
            if expiry:
                self._report_process_cleanup(job_id, epoch, attempt, "confirmed")
            return self._fail_closed(job_id, epoch, attempt, reason=reason)

        # Source: authorized fetch, hash verification, supervisor-owned write.
        try:
            source_payload = self.api.source(
                job_id, lease_owner=self.config.lease_owner, lease_epoch=epoch, attempt=attempt
            )
        except (SupervisorApiError, SupervisorTransportError) as exc:
            report = fence_before_spawn("source_fetch_failed")
            record.phase = "cleanup_required" if report["cleanup_required"] else "failed_closed"
            record.error = getattr(exc, "reason", str(exc))
            self._persist(record)
            return {"status": "source_fetch_failed", "job_id": job_id, **report}

        try:
            source_path = self._write_source(
                job_id,
                str(launch.get("version_id")),
                str(source_payload.get("source") or ""),
                str(launch.get("source_sha256") or ""),
            )
        except ValueError as exc:
            report = fence_before_spawn("source_hash_mismatch")
            record.phase = "cleanup_required" if report["cleanup_required"] else "failed_closed"
            record.error = str(exc)
            self._persist(record)
            return {"status": "source_hash_mismatch", "job_id": job_id, **report}

        # Refuse to spawn unless live authority is positively established:
        # status, desired state, lease epoch/attempt and lease expiry.
        authority = self._authority_check(job_id, epoch, attempt)
        if not authority["ok"]:
            report = fence_before_spawn(authority["reason"] or "authority_lost")
            record.phase = "cleanup_required" if report["cleanup_required"] else "authority_lost"
            record.error = authority["reason"]
            self._persist(record)
            return {"status": "authority_lost", "job_id": job_id, "reason": authority["reason"], **report}

        scratch = self._attempt_scratch(job_id, attempt)
        log_path = self._log_path(job_id, attempt)
        env = self._child_env(launch, scratch)
        try:
            self._prepare_scratch(scratch)
        except Exception as exc:
            report = fence_before_spawn("scratch_prepare_failed")
            record.phase = "cleanup_required" if report["cleanup_required"] else "failed_closed"
            record.error = str(exc)
            self._persist(record)
            return {"status": "scratch_prepare_failed", "job_id": job_id, **report}

        # Record the spawn intent *before* spawning so the spawn-to-identity
        # window is visible on restart (no identity yet → never signal blind).
        record.phase = "spawning"
        record.log_ref = str(log_path)
        self._persist(record)

        if expiry and self._wall_clock() >= datetime.fromisoformat(expiry):
            report = fence_before_spawn("interval_slot_missed")
            record.phase = "cleanup_required" if report["cleanup_required"] else "failed_closed"
            self._persist(record)
            return {"status": "interval_slot_missed", "job_id": job_id, **report}

        self._reserve_practice(env, launch, scratch)
        try:
            handle = self._spawn(
                self._child_command(source_path),
                env=env,
                cwd=str(scratch),
                log_path=str(log_path),
                max_log_bytes=self.config.max_log_bytes,
                uid=self.config.child_uid,
                gid=self.config.child_gid,
                **({"require_isolation": True} if attempt > 1 and launch["execution_mode"] == "live" else {}),
            )
        except Exception as exc:
            if isinstance(exc, proc.SpawnNotStarted) and env.get(ENV_PRACTICE_TAPE_LIMIT) not in {None, "0"}:
                self._finish_practice(job_id, attempt)
            report = self._fail_closed(job_id, epoch, attempt, reason="spawn_failed")
            record.phase = "cleanup_required" if report["cleanup_required"] else "failed_closed"
            record.error = str(exc)
            self._persist(record)
            return {"status": "spawn_failed", "job_id": job_id, **report}

        with self._state_lock:
            self._log_offsets[job_id] = 0
            self._active[job_id] = handle
        started = self._monotonic()
        outcome = "supervisor_exception"
        detail: Dict[str, Any] = {}
        stop_result = "not_attempted"
        try:
            record.identity = handle.identity.to_dict()
            record.phase = "running"
            self._persist(record)
            outcome, detail = self._observe(
                job_id, epoch, attempt, handle, started, max_duration_s=launch.get("max_duration_s")
            )
        except BaseException as exc:  # ensure the child is always stopped
            outcome = "supervisor_exception"
            detail = {"error": f"{type(exc).__name__}: {exc}"}
            logger.exception("hosted_supervisor_observation_failed", extra={"job_id": job_id})
        finally:
            try:
                stop_result = handle.stop(self.config.term_grace_s)
            except Exception:  # pragma: no cover - defensive
                stop_result = "stop_failed"
                logger.exception("hosted_supervisor_stop_failed", extra={"job_id": job_id})
            with self._state_lock:
                self._active.pop(job_id, None)

        result: Dict[str, Any] = {
            "job_id": job_id,
            "outcome": outcome,
            "stop": stop_result,
            "log_overflow": handle.log_overflow,
            "log_ref": str(log_path),
        }
        if detail:
            result.update(detail)

        # Report supervisor-owned process-cleanup evidence for this attempt so an
        # operator can distinguish "process stopped" from "cleanup unknown". This
        # is best-effort and never changes the local control flow; a failure
        # leaves the job's cleanup evidence unknown (reconciliation stays blocked).
        cleanup_confirmed = stop_result in {
            "exited",
            "terminated",
            "killed",
            "group_terminated",
            "group_killed",
        }
        if cleanup_confirmed:
            self._finish_practice(job_id, attempt)
        result["process_cleanup_reported"] = self._report_process_cleanup(
            job_id, epoch, attempt, "confirmed" if cleanup_confirmed else "unresolved"
        )
        result["logs_shipped"] = self._ship_logs_final(job_id, epoch, attempt)
        if expiry:
            with self._state_lock:
                self._log_offsets.pop(job_id, None)

        process_unresolved = stop_result in {"group_unresolved", "stop_failed"}
        if outcome in {"exited", "stop_requested"} and not process_unresolved:
            # Normal completion is NOT proof of flatness: a launched attempt is
            # released into recovery_required by the server. The reported
            # ``completion`` plus the TRUSTED ``exit_code`` are what the server
            # uses: only ``exited`` with code 0 is a clean finite exit it may
            # continue automatically. A non-zero or signalled exit keeps the
            # block, exactly like an operator-requested stop.
            exit_code = detail.get("exit_code") if outcome == "exited" else None
            try:
                released = self.api.release(
                    job_id,
                    lease_owner=self.config.lease_owner,
                    lease_epoch=epoch,
                    attempt=attempt,
                    completion="exited" if outcome == "exited" else "stop_requested",
                    exit_code=exit_code,
                    # Report what this handle actually spawned, never current config.
                    child_isolation=getattr(handle, "child_isolation", None) if cleanup_confirmed else None,
                )
                result["terminal"] = released.get("status")
                result["replacement_blocked"] = released.get("replacement_blocked")
                result["clean_exit"] = bool(outcome == "exited" and exit_code == 0)
                if released.get("continuation") is not None:
                    result["continuation"] = released["continuation"]
                record.phase = str(released.get("status") or "terminal")
            except SupervisorApiError as exc:
                cleanup = self._fail_closed(job_id, epoch, attempt, reason=f"release_refused:{exc.reason}")
                result.update(cleanup)
                record.phase = "cleanup_required" if cleanup["cleanup_required"] else "failed_closed"
            except SupervisorTransportError:
                record.phase = "cleanup_required"
                result["cleanup_required"] = True
        elif outcome == "observe_timeout" and not process_unresolved:
            try:
                released = self.api.release(
                    job_id,
                    lease_owner=self.config.lease_owner,
                    lease_epoch=epoch,
                    attempt=attempt,
                    completion="timeout",
                )
                result["terminal"] = released.get("status")
                result["replacement_blocked"] = released.get("replacement_blocked")
                result["clean_exit"] = False
                if released.get("continuation") is not None:
                    result["continuation"] = released["continuation"]
                record.phase = str(released.get("status") or "terminal")
            except (SupervisorApiError, SupervisorTransportError):
                result["cleanup_required"] = True
                record.phase = "cleanup_required"
        else:
            # authority_lost / heartbeat_unreachable / progress_stale /
            # progress_unobserved / max_duration_reached / supervisor_stopping /
            # supervisor_exception / unresolved process: fail closed — no replay,
            # and the server keeps the replacement block for launched work.
            cleanup = self._fail_closed(job_id, epoch, attempt, reason=outcome)
            result.update(cleanup)
            if process_unresolved:
                result["cleanup_required"] = True
            record.phase = "cleanup_required" if result.get("cleanup_required") else "fenced"
        if process_unresolved:
            result["cleanup_required"] = True
            record.phase = "cleanup_required"
            record.error = f"process_{stop_result}"
        self._persist(record)
        return result

    def _observe(
        self,
        job_id: str,
        epoch: int,
        attempt: int,
        handle: Any,
        started: float,
        *,
        max_duration_s: Optional[float] = None,
    ) -> tuple:
        next_heartbeat = self._monotonic() + self.config.heartbeat_interval_s
        timeout_at = (
            self._monotonic() + float(self.config.observe_timeout_s)
            if self.config.observe_timeout_s
            else None
        )
        duration_deadline = (
            started + float(max_duration_s)
            if max_duration_s is not None and float(max_duration_s) > 0
            else None
        )
        progress_failures = 0
        next_log_ship = self._monotonic() + self.config.log_ship_interval_s
        while True:
            if self._stopping:
                return "supervisor_stopping", {}
            if handle.poll() is not None:
                return "exited", {"exit_code": handle.poll()}
            now = self._monotonic()
            if duration_deadline is not None and now >= duration_deadline:
                return "max_duration_reached", {"max_duration_s": max_duration_s}
            if timeout_at is not None and now >= timeout_at:
                return "observe_timeout", {}
            # Ship new child stdout while it is still running, so the operator
            # sees output before the job ends. Triggered by the interval or by a
            # backlog of new bytes; each call is bounded and offset-based, so it
            # never re-sends what the API already has.
            if now >= next_log_ship or self._unshipped_log_bytes(job_id, attempt) >= self.config.log_ship_min_bytes:
                self._ship_logs(job_id, epoch, attempt, live=True)
                next_log_ship = self._monotonic() + self.config.log_ship_interval_s
            if now >= next_heartbeat:
                try:
                    self.api.heartbeat(
                        job_id,
                        lease_owner=self.config.lease_owner,
                        lease_epoch=epoch,
                        attempt=attempt,
                        lease_until=(self._wall_clock() + timedelta(seconds=self.config.lease_seconds)).isoformat(),
                    )
                except SupervisorApiError as exc:
                    return "authority_lost", {"reason": exc.reason}
                except SupervisorTransportError:
                    # Uncertain heartbeat: stop the local child within the bounded
                    # deadline even though the API is unreachable.
                    return "heartbeat_unreachable", {}
                next_heartbeat = self._monotonic() + self.config.heartbeat_interval_s
                try:
                    state = self.api.job_state(
                        job_id, lease_owner=self.config.lease_owner, lease_epoch=epoch, attempt=attempt
                    )
                    progress_failures = 0
                except (SupervisorApiError, SupervisorTransportError):
                    state = None
                    # We must not renew the parent heartbeat indefinitely while
                    # progress is unobservable.
                    progress_failures += 1
                    if progress_failures >= self.config.progress_observation_max_failures:
                        return "progress_unobserved", {"failures": progress_failures}
                if state is not None:
                    if str(state.get("desired_state") or "") == "stopped":
                        # Operator stop request: stop the local child and complete
                        # the authorized terminal transition (desired_state no
                        # longer gates fence/recover/release).
                        return "stop_requested", {}
                    if self._progress_stale(state, started):
                        return "progress_stale", {}
            wait_for = max(0.02, min(self.config.progress_poll_s, next_heartbeat - self._monotonic()))
            self._sleep(wait_for)

    def _record_health(self, failure: Optional[str], *, auth_failed: bool = False) -> None:
        """Publish the loop's snapshot. Never raises, never includes secrets."""
        try:
            with self._state_lock:
                active = len(self._active)
            if failure is None:
                self.health.record_success(active_children=active)
            else:
                self.health.record_failure(failure, auth_failed=auth_failed, active_children=active)
        except Exception:  # pragma: no cover - health must never break supervision
            logger.warning("supervisor_health_record_failed", exc_info=True)

    # -- signals ------------------------------------------------------------

    def request_stop(self) -> None:
        """Ask the running loop to stop; observed between supervision steps."""
        self._stopping = True

    def install_signal_handlers(self) -> None:
        import signal

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, self._handle_signal)
            except ValueError:  # not the main thread
                logger.warning("hosted_supervisor_signal_handler_unavailable", extra={"signal": int(sig)})

    def _handle_signal(self, signum, frame) -> None:  # pragma: no cover - signal path
        logger.warning("hosted_supervisor_signal", extra={"signal": int(signum)})
        self.request_stop()

    def terminate_active(self) -> List[Dict[str, Any]]:
        """Bounded process-group termination of any child the loop still owns."""
        results: List[Dict[str, Any]] = []
        with self._state_lock:
            active = list(self._active.items())
        for job_id, handle in active:
            try:
                outcome = handle.stop(self.config.term_grace_s)
            except Exception:  # pragma: no cover - defensive
                outcome = "stop_failed"
                logger.exception("hosted_supervisor_signal_stop_failed", extra={"job_id": job_id})
            results.append({"job_id": job_id, "stop": outcome})
        return results

    def run_forever(self, *, idle_sleep_s: float = 5.0) -> None:
        logger.info("hosted_supervisor_started", extra={"lease_owner": self.config.lease_owner})
        self.health.record_start(lease_owner=self.config.lease_owner)
        while not self._stopping:
            if self._monotonic() >= self._next_practice_prune:
                self._next_practice_prune = self._monotonic() + 60
                try:
                    self._practice.prune()
                except (OSError, ValueError, KeyError, TypeError):
                    logger.warning("hosted_practice_retention_unavailable")
            try:
                result = self.run_once()
            except Exception:  # pragma: no cover - keep the runner alive
                logger.exception("hosted_supervisor_run_failed")
                result = {"status": "error"}
            logger.info("hosted_supervisor_cycle", extra={"result": result})
            if result.get("status") == "idle" and not self._stopping:
                self._sleep(idle_sleep_s)


def _result_is_unresolved(result: Dict[str, Any]) -> bool:
    nested = result.get("results")
    if isinstance(nested, list):
        return any(_result_is_unresolved(item) for item in nested)
    if result.get("cleanup_required"):
        return True
    if str(result.get("stop") or "") in {"group_unresolved", "stop_failed", "identity_lost"}:
        return True
    return str(result.get("status") or "") in {"api_unreachable"}


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Hosted-strategy process supervisor")
    parser.add_argument("--once", action="store_true", help="claim and supervise at most one job, then exit")
    parser.add_argument("--job", default=None, help="supervise a specific queued job id")
    parser.add_argument("--retry-cleanup", action="store_true", help="retry pending fence/recover cleanups and exit")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO)
    config = SupervisorConfig.from_env()
    supervisor = HostedSupervisor(config)
    supervisor.install_signal_handlers()
    # Publish liveness before the first (possibly slow) control-plane contact so
    # the healthcheck distinguishes "starting" from "stalled".
    supervisor.health.record_start(lease_owner=config.lease_owner)

    # Wire startup inspection: resolve interrupted work before doing anything new.
    startup = supervisor.startup_recover()
    if startup:
        logger.info("hosted_supervisor_startup_recovery", extra={"actions": startup})
    startup_unresolved = any(
        str(action.get("phase") or "") == "cleanup_required" or not action.get("resolved", True)
        for action in startup
    )

    if args.retry_cleanup:
        results = supervisor.retry_cleanup()
        logger.info("hosted_supervisor_cleanup_retry", extra={"results": results})
        unresolved = any(str(item.get("phase") or "") == "cleanup_required" for item in results)
        return 2 if unresolved else 0
    if args.once or args.job:
        try:
            # ``--once`` without a named job keeps its historical contract: one
            # cycle that supervises at most one job, then exit.
            result = supervisor.run_once(job_id=args.job, max_children=1)
        finally:
            supervisor.terminate_active()
        logger.info("hosted_supervisor_once", extra={"result": result})
        return 2 if (_result_is_unresolved(result) or startup_unresolved) else 0

    try:
        supervisor.run_forever()
    finally:
        stops = supervisor.terminate_active()
        if stops:
            logger.info("hosted_supervisor_stop_active", extra={"stops": stops})
    unresolved = any(str(stop.get("stop") or "") in {"group_unresolved", "stop_failed"} for stop in stops)
    return 2 if (unresolved or startup_unresolved) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

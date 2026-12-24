"""Verify the runner image and gateway before accepting isolated work."""

import os
import subprocess
import sys
from tempfile import TemporaryDirectory

from backend.strategies.supervisor_isolation import isolate


def check_gateway():
    """Probe the mounted socket as a child, without inheriting supervisor secrets."""
    try:
        reply = subprocess.run(
            ["/usr/bin/socat", "-", "UNIX-CONNECT:" + os.environ["HOSTED_SUPERVISOR_WORKER_SOCKET"]],
            user=int(os.environ["HOSTED_SUPERVISOR_CHILD_UID"]),
            group=int(os.environ["HOSTED_SUPERVISOR_CHILD_GID"]), extra_groups=[], env={},
            input=b"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n",
            capture_output=True, timeout=2,
        )
        if reply.returncode == 0 and reply.stdout.split()[:2] in (
            [b"HTTP/1.1", b"403"], [b"HTTP/1.0", b"403"],
        ):
            return 0
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError):
        pass
    print("unhealthy: worker_gateway", file=sys.stderr)
    return 1


def check_isolation():
    live = os.getenv("HOSTED_LIVE_SESSION_RESTART") == "1"
    mode = os.getenv("HOSTED_SUPERVISOR_CHILD_ISOLATION") or ("bwrap" if live else "off")
    if mode not in ("off", "bwrap") or (live and mode != "bwrap"):
        raise SystemExit("Invalid isolation mode. Live recovery requires bwrap.")
    os.environ["HOSTED_SUPERVISOR_CHILD_ISOLATION"] = mode
    if mode == "off":
        return

    uid = int(os.environ["HOSTED_SUPERVISOR_CHILD_UID"])
    gid = int(os.environ["HOSTED_SUPERVISOR_CHILD_GID"])
    if min(uid, gid) <= 0:
        raise SystemExit("Isolated workers require an unprivileged UID and GID")
    with TemporaryDirectory() as scratch:
        os.chown(scratch, uid, gid)
        command, env = isolate(
            [sys.executable, "-m", "kite_algo_worker.hosted", __file__], {}, scratch
        )
        try:
            subprocess.run(
                [*command, "--check-gateway"], env=env, user=uid, group=gid, extra_groups=[],
                stdin=subprocess.DEVNULL, timeout=10, check=True, stderr=subprocess.PIPE,
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or b"").decode(errors="replace").strip()
            if "namespace" in detail.lower():
                raise SystemExit(
                    "Bubblewrap namespace setup failed before gateway verification. "
                    "Check user namespace limits and runtime security policy. Keep live restart disabled. "
                    + detail
                ) from None
            raise SystemExit("Isolated worker preflight failed: " + detail) from None


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-gateway"]:
        raise SystemExit(check_gateway())
    if sys.argv[1:] == ["--check-isolation"]:
        os.environ["HOSTED_SUPERVISOR_CHILD_ISOLATION"] = "bwrap"
        check_isolation()
        raise SystemExit(0)
    check_isolation()
    os.execvp(sys.argv[1], sys.argv[1:])

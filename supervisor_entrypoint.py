"""Verify the runner image and gateway before accepting isolated work."""

import os
import subprocess
import sys
from tempfile import TemporaryDirectory

from backend.strategies.supervisor_isolation import isolate


# Exercise the actual sandbox mounts, Python and relay under the child UID.
# A denied route needs no worker token and never reaches the API.
_PROBE = """
import subprocess
reply = subprocess.check_output(
    ["/usr/bin/socat", "-", "UNIX-CONNECT:/worker.sock"],
    input=b"GET / HTTP/1.0\\r\\nHost: localhost\\r\\n\\r\\n",
)
if reply.split()[1] != b"403":
    raise SystemExit("Worker gateway did not deny the probe")
"""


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
        # Replace only the strategy bootstrap. No strategy code runs here.
        subprocess.run(
            [*command[:-1], "-c", _PROBE], env=env, user=uid, group=gid, extra_groups=[],
            stdin=subprocess.DEVNULL, timeout=10, check=True,
        )


if __name__ == "__main__":
    check_isolation()
    os.execvp(sys.argv[1], sys.argv[1:])

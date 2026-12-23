"""One disposable paper worker per container boot. No credential in Compose."""

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time


def main(ctx):
    """A real hosted SDK child running only the checkpoint probe."""
    assert ctx.execution_mode == "paper" and os.getuid() == 10002
    assert set(os.listdir("/sys/class/net")) == {"lo"}
    assert not os.access("/attempt.py", os.W_OK)
    assert not os.access("/control", os.W_OK)
    assert not os.access("/proc/1/environ", os.R_OK)
    assert not Path("/var/run/docker.sock").exists()
    assert not any(k in os.environ for k in ("DATABASE_URL", "HOSTED_SUPERVISOR_CREDENTIAL"))
    marker = Path("/work/previous")
    assert not marker.exists()
    marker.touch()
    checkpoint = ctx.client.decision_checkpoint(
        {"strategy_run_id": ctx.run_id}, session_nonce=os.environ["KITE_ALGO_SESSION_NONCE"],
    )
    assert checkpoint["state"] == {"count": 1}
    if ctx.params["attempt"] == 1:
        # Even a detached descendant must die when PID 1 exits. Its listener
        # and marker must both be gone before the replacement can run.
        listener = socket.socket()
        listener.bind(("127.0.0.1", 18765))
        listener.listen()
        subprocess.Popen(["sleep", "60"], start_new_session=True, pass_fds=(listener.fileno(),))
        os.kill(os.getpid(), signal.SIGKILL)
    assert checkpoint["pending_trigger"] is None
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 18765))
    return 0


def boot():
    assert os.getpid() == 1
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(30)
        sock.connect("/control")
        channel = sock.makefile("rwb", buffering=0)
        channel.write(f"{os.stat('/proc/self/ns/pid').st_ino}\n".encode())
        ticket = json.loads(channel.readline(16384))
        assert ticket["mode"] == "paper"
        env = {"KITE_ALGO_" + key.upper(): value for key, value in ticket.items()}
        env.update(PATH="/usr/local/bin:/usr/bin:/bin", HOME="/work",
                   KITE_ALGO_BASE_URL="http://127.0.0.1:8777", KITE_ALGO_SCRATCH="/work")
        identity = dict(user=10002, group=10002, extra_groups=[])
        subprocess.Popen(["/usr/bin/socat", "TCP4-LISTEN:8777,bind=127.0.0.1,reuseaddr,fork",
                          "UNIX-CONNECT:/worker.sock"], env={}, **identity)
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", 8777), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.02)
        result = subprocess.run([sys.executable, "-I", "-m", "kite_algo_worker.hosted", "/attempt.py"],
                                env=env, cwd="/work", timeout=15, **identity)
        channel.write(f"{result.returncode}\n".encode())
        return int(result.returncode != 0)


if __name__ == "__main__":
    sys.exit(boot())

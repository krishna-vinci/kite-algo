"""Prepare the private worker endpoint after a gateway crash, then exec nginx."""

import fcntl
import os
from pathlib import Path
import socket
import stat


def prepare(endpoint):
    endpoint.mkdir(mode=0o750, exist_ok=True)
    info = endpoint.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_gid != os.getegid() or stat.S_IMODE(info.st_mode) != 0o750):
        raise RuntimeError("Invalid worker endpoint ownership or permissions")
    # Serialize recovery through bind. The descriptor survives exec and closes
    # automatically when the gateway exits, even on SIGKILL.
    lock = os.open(endpoint, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = endpoint / "api.sock"
        contents = list(endpoint.iterdir())
        if contents:
            if contents != [path]:
                raise RuntimeError("Unexpected worker endpoint contents")
            old = path.lstat()
            if not stat.S_ISSOCK(old.st_mode) or old.st_uid != os.geteuid():
                raise RuntimeError("Invalid worker socket")
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(1)
                try:
                    probe.connect(str(path))
                except ConnectionRefusedError:
                    if not os.path.samestat(old, path.lstat()):
                        raise RuntimeError("Worker socket changed during recovery")
                    path.unlink()
                else:
                    raise RuntimeError("Worker gateway already listening")
        os.set_inheritable(lock, True)
        return lock
    except BaseException:
        os.close(lock)
        raise


if __name__ == "__main__":
    os.umask(0o007)
    prepare(Path("/run/kite-worker/endpoint"))
    os.execlp("nginx", "nginx", "-p", "/run/kite-worker/", "-c", "/etc/nginx/worker.conf", "-e", "stderr")

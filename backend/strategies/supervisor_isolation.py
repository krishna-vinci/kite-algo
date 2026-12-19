"""Optional Linux namespace isolation for hosted strategies.

The runner must supply a clean Python runtime and an operator-owned socket
serving *only* worker routes. The child can talk directly to that socket, so
authentication and route filtering belong on the trusted end of the socket.
"""

from __future__ import annotations

import os
from pathlib import Path


PACKAGED_GATEWAY = Path("/run/kite-worker/endpoint/api.sock")


def isolate(command, env, cwd):
    """Build an isolated launch. Never fall back to an ordinary child on error."""
    if len(command) != 4 or list(command[1:3]) != ["-m", "kite_algo_worker.hosted"]:
        raise ValueError("Unsupported isolated child command")
    python, source, scratch = Path(command[0]), Path(command[3]), Path(cwd)
    gateway = Path(os.getenv("HOSTED_SUPERVISOR_WORKER_SOCKET", ""))
    if not gateway.is_absolute() or gateway.is_symlink() or not gateway.is_socket():
        raise ValueError("Isolated workers require a dedicated worker API socket")
    # A file bind pins the old inode after a cold nginx restart. Only the
    # packaged endpoint directory is reserved exclusively for this socket.
    # Never expose the parent of an arbitrary operator-supplied socket.
    gateway_args = ["--ro-bind", str(gateway), "/worker.sock"]
    if gateway == PACKAGED_GATEWAY:
        endpoint = gateway.parent
        info = endpoint.stat()
        if (endpoint.resolve() != endpoint or info.st_mode & 0o022
                or info.st_uid != gateway.stat().st_uid or list(endpoint.iterdir()) != [gateway]):
            raise ValueError("Worker gateway requires a private socket directory")
        gateway_args = ["--ro-bind", str(endpoint), "/gateway",
                        "--symlink", "/gateway/api.sock", "/worker.sock"]
    if python.parent not in (Path("/usr/bin"), Path("/usr/local/bin")) or not python.is_file():
        raise ValueError("Use a system Python from the dedicated runner image")
    if source.is_symlink() or not source.is_file() or scratch.is_symlink() or not scratch.is_dir():
        raise ValueError("Invalid hosted source or scratch directory")

    args = [
        "/usr/bin/bwrap", "--unshare-user", "--unshare-all", "--disable-userns",
        "--die-with-parent", "--cap-drop", "ALL", "--dev", "/dev", "--tmpfs", "/tmp",
        "--ro-bind", "/usr/lib", "/usr/lib", "--symlink", "/usr/lib", "/lib",
        "--ro-bind-try", "/usr/lib64", "/usr/lib64", "--symlink", "/usr/lib64", "/lib64",
        "--ro-bind", "/usr/share/zoneinfo", "/usr/share/zoneinfo",
        "--ro-bind", str(python), str(python), "--ro-bind", "/usr/bin/socat", "/usr/bin/socat",
        "--ro-bind", __file__, "/bootstrap.py", "--ro-bind", str(source), "/source.py",
        *gateway_args, "--bind", str(scratch), "/work",
        "--chdir", "/work",
    ]
    if python.parent == Path("/usr/local/bin"):
        args.extend(["--ro-bind", "/usr/local/lib", "/usr/local/lib"])
    # Development installs can expose just the SDK package. In the dedicated
    # image the installed SDK is already in the Python library directory.
    sdk = Path(env.get("PYTHONPATH", "")) / "kite_algo_worker"
    if sdk.is_absolute() and sdk.is_dir():
        args.extend(["--ro-bind", str(sdk), "/sdk/kite_algo_worker"])
    args.extend(["--", str(python), "-I", "/bootstrap.py"])
    return args, dict(
        env, HOME="/work", KITE_ALGO_SCRATCH="/work", NUMBA_CACHE_DIR="/work/.numba-cache",
        PATH="/usr/local/bin:/usr/bin", PYTHONPATH="/sdk", PYTHONSAFEPATH="1",
        KITE_ALGO_BASE_URL="http://127.0.0.1:8777",
    )


if __name__ == "__main__":
    # This branch runs inside the fresh network and PID namespaces. A private
    # loopback bridge keeps both HTTP and WebSocket clients unchanged.
    import socket
    import subprocess
    import sys
    import time

    # A stale socket file or missing connect permission must fail before
    # importing strategy code, even if socat could start its listener.
    with socket.socket(socket.AF_UNIX) as gateway:
        gateway.settimeout(2)
        gateway.connect("/worker.sock")
    relay = subprocess.Popen([
        "/usr/bin/socat", "TCP4-LISTEN:8777,bind=127.0.0.1,reuseaddr,fork,max-children=32",
        "UNIX-CONNECT:/worker.sock",
    ], env={})
    for _ in range(100):
        if relay.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", 8777), timeout=0.1):
                pass
        except OSError:
            time.sleep(0.02)
        else:
            if sys.argv[1:] == ["--check-gateway"]:
                from contextlib import closing
                from http.client import HTTPConnection

                # Traverse the same private relay the hosted SDK uses.
                with closing(HTTPConnection("127.0.0.1", 8777, timeout=2)) as connection:
                    connection.request("GET", "/")
                    if connection.getresponse().status != 403:
                        raise SystemExit("Worker gateway did not deny the probe")
                raise SystemExit(0)
            os.execl(sys.executable, sys.executable, "-m", "kite_algo_worker.hosted", "/source.py")
    raise SystemExit("Isolated worker bridge unavailable")

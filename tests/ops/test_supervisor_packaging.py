"""Offline checks of the runner deployment contract. No engine or worker launch."""

from pathlib import Path
import os
import socket
import subprocess

import pytest
import yaml

import supervisor_entrypoint as entrypoint
import worker_gateway_entrypoint as gateway_entrypoint
from backend.strategies.supervisor_isolation import PACKAGED_GATEWAY


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("response,expected", [(b"HTTP/1.1 403 Forbidden", 0), (b"HTTP/1.1 200 OK", 1), (b"", 1)])
def test_runner_health_requires_a_reachable_deny_by_default_gateway(monkeypatch, response, expected):
    services = yaml.safe_load((ROOT / "compose.supervisor.yml").read_text())["services"]
    command = services["strategy-runner"]["healthcheck"]["test"]
    assert "supervisor_health" in command[1] and "--check-gateway" in command[1]
    monkeypatch.setenv("HOSTED_SUPERVISOR_CHILD_UID", "10002")
    monkeypatch.setenv("HOSTED_SUPERVISOR_CHILD_GID", "10002")
    monkeypatch.setenv("HOSTED_SUPERVISOR_WORKER_SOCKET", str(PACKAGED_GATEWAY))

    def probe(args, **options):
        assert args[-1] == f"UNIX-CONNECT:{PACKAGED_GATEWAY}"
        assert options["user"] == options["group"] == 10002
        assert options["env"] == {} and options["extra_groups"] == []
        assert options["input"].startswith(b"GET / HTTP/1.0")
        return subprocess.CompletedProcess(args, 0, stdout=response)

    monkeypatch.setattr(entrypoint.subprocess, "run", probe)
    assert entrypoint.check_gateway() == expected


def test_supervisor_and_api_share_capacity_and_reserve_one_finite_slot():
    services = yaml.safe_load((ROOT / "compose.supervisor.yml").read_text())["services"]
    for name in ("finance-app", "strategy-runner"):
        env = services[name]["environment"]
        assert env["HOSTED_SESSION_CAPACITY"] == "1"
        assert env["HOSTED_SUPERVISOR_CONCURRENCY"] == "${HOSTED_SUPERVISOR_CONCURRENCY:-3}"


def test_isolated_runner_and_worker_only_socket_share_no_credentials():
    services = yaml.safe_load((ROOT / "compose.supervisor.yml").read_text())["services"]
    gateway = services["worker-gateway"]
    runner = services["strategy-runner"]
    assert runner["build"]["labels"]["org.opencontainers.image.revision"] == "${KITE_RUNNER_REVISION:-unknown}"
    image = (ROOT / "Dockerfile.supervisor").read_text()
    for service in (runner, gateway):
        assert f" AS {service['build']['target']}\n" in image
        assert not service.get("privileged") and not service.get("cap_add")
        assert "docker.sock" not in str(service["volumes"])
    assert "bubblewrap socat" in image
    assert 'ENTRYPOINT ["python", "/app/supervisor_entrypoint.py"]' in image
    assert "USER 10003:${CHILD_GID}" in image
    assert not {"ports", "environment", "env_file", "secrets"} & gateway.keys()
    assert gateway["network_mode"] == "service:finance-app"
    assert gateway["read_only"] and gateway["cap_drop"] == ["ALL"]
    assert "./documents/operations/worker-gateway.nginx.conf:/etc/nginx/worker.conf:ro" in gateway["volumes"]
    assert "worker_gateway:/run/kite-worker" in gateway["volumes"]
    assert runner["depends_on"]["worker-gateway"]["condition"] == "service_healthy"
    mount = next(v for v in runner["volumes"] if isinstance(v, dict) and v["source"] == "worker_gateway")
    assert mount["read_only"] and mount["volume"]["nocopy"]
    socket = runner["environment"]["HOSTED_SUPERVISOR_WORKER_SOCKET"]
    assert socket == mount["target"] + "/endpoint/api.sock" == str(PACKAGED_GATEWAY)
    assert 'ENTRYPOINT ["python3", "-I", "/worker_gateway_entrypoint.py"]' in image
    assert socket in gateway["healthcheck"]["test"][1]
    assert f"listen unix:{socket};" in (ROOT / "documents/operations/worker-gateway.nginx.conf").read_text()


def test_gateway_recovers_only_a_stale_socket(tmp_path):
    endpoint = tmp_path / "endpoint"
    path = endpoint / "api.sock"
    lock = gateway_entrypoint.prepare(endpoint)
    try:
        with pytest.raises(BlockingIOError):
            gateway_entrypoint.prepare(endpoint)
    finally:
        os.close(lock)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen()
        with pytest.raises(RuntimeError, match="already listening"):
            gateway_entrypoint.prepare(endpoint)
        assert path.is_socket()
    os.close(gateway_entrypoint.prepare(endpoint))
    assert not path.exists()
    path.write_text("fixture")
    with pytest.raises(RuntimeError, match="Invalid worker socket"):
        gateway_entrypoint.prepare(endpoint)
    assert path.read_text() == "fixture"


def test_live_runner_refuses_unisolated_launch(monkeypatch):
    monkeypatch.setenv("HOSTED_LIVE_SESSION_RESTART", "1")
    monkeypatch.setenv("HOSTED_SUPERVISOR_CHILD_ISOLATION", "off")
    with pytest.raises(SystemExit, match="requires bwrap"):
        entrypoint.check_isolation()


def test_live_runner_probes_as_child_and_fails_closed_on_namespace_denial(monkeypatch):
    monkeypatch.setenv("HOSTED_LIVE_SESSION_RESTART", "1")
    monkeypatch.setenv("HOSTED_SUPERVISOR_CHILD_ISOLATION", "")
    monkeypatch.setenv("HOSTED_SUPERVISOR_CHILD_UID", "10002")
    monkeypatch.setenv("HOSTED_SUPERVISOR_CHILD_GID", "10002")
    monkeypatch.setattr(entrypoint.os, "chown", lambda *args: None)
    monkeypatch.setattr(entrypoint, "isolate", lambda *args: (["bwrap", "python", "-I", "/bootstrap.py"], {}))

    def denied(command, **options):
        assert command == ["bwrap", "python", "-I", "/bootstrap.py", "--check-gateway"]
        assert options["user"] == options["group"] == 10002
        assert options["extra_groups"] == [] and options["env"] == {}
        assert options["check"] and options["timeout"] == 10
        raise subprocess.CalledProcessError(1, command, stderr=b"bwrap: Creating new namespace failed")

    monkeypatch.setattr(entrypoint.subprocess, "run", denied)
    with pytest.raises(SystemExit, match="namespace setup failed before gateway verification"):
        entrypoint.check_isolation()


@pytest.mark.skipif(os.getenv("HOSTED_ISOLATION_TEST") != "1", reason="requires Linux user namespaces, bwrap and socat")
def test_isolation_preflight_reaches_only_the_denied_route(tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler
    from socketserver import UnixStreamServer
    from threading import Thread

    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Authorization")))
            self.send_response_only(self.server.status)
            self.end_headers()

    scratch = tmp_path / "work"
    scratch.mkdir()
    gateway = tmp_path / "gateway.sock"
    monkeypatch.setenv("HOSTED_SUPERVISOR_WORKER_SOCKET", str(gateway))
    with UnixStreamServer(str(gateway), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            command, env = entrypoint.isolate(
                ["/usr/bin/python3", "-m", "kite_algo_worker.hosted", __file__], {}, scratch,
            )
            for status in (403, 200):
                server.status = status
                result = subprocess.run([*command, "--check-gateway"], env=env, timeout=10)
                assert (result.returncode == 0) == (status == 403)
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert requests == [("/", None), ("/", None)]

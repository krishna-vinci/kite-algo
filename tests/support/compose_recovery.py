"""Opt-in paper experiment only. Keep Docker and the test DB outside the child."""

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import threading
from uuid import uuid4

import httpx
import uvicorn


class ComposeRecovery:
    def __init__(self, app, request):
        from backend.api.routers import worker_auth, worker_proposals

        # Expose only the real SDK attachment and checkpoint readers.
        app.add_api_route("/api/algo-workers/worker/runs/{strategy_run_id}",
                          worker_auth.get_worker_run, methods=["GET"])
        app.add_api_route("/api/algo-workers/worker/decisions/checkpoint",
                          worker_proposals.decision_checkpoint, methods=["POST"])
        self.request = request
        directory = tempfile.TemporaryDirectory(prefix="paper-recovery-", dir="/tmp")
        request.addfinalizer(directory.cleanup)
        self.env = dict(os.environ, PAPER_DRILL_DIR=directory.name, COMPOSE_DISABLE_ENV_FILE="1",
                        PAPER_RUNNER_IMAGE=os.environ["KITE_TEST_COMPOSE_RUNNER_IMAGE"])
        self.project = "paper-recovery-" + uuid4().hex[:12]
        self.control = socket.socket(socket.AF_UNIX)
        self.control.settimeout(30)
        request.addfinalizer(self.control.close)
        control = Path(directory.name, "control")
        self.control.bind(str(control))
        control.chmod(0o600)
        self.control.listen(1)
        api = socket.socket(socket.AF_UNIX)
        request.addfinalizer(api.close)
        path = Path(directory.name, "api")
        self.api_path = str(path)
        api.bind(str(path))
        # Only the socket itself is mounted. Its parent stays owner-only.
        path.chmod(0o666)
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, lifespan="off"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [api]}, daemon=True)
        thread.start()

        def shutdown():
            server.should_exit = True
            thread.join(5)

        request.addfinalizer(shutdown)
        request.addfinalizer(lambda: self.compose("down", "-t", "1"))
        self.compose("up", "-d", "--no-build", "--pull", "never")
        self._accept()

    def compose(self, *args):
        file = Path(__file__).with_name("compose_recovery.yml")
        return subprocess.run(["docker", "compose", "--env-file", "/dev/null", "-p", self.project,
                               "-f", str(file), *args], env=self.env, check=True, timeout=45)

    def _accept(self):
        sock, _ = self.control.accept()
        self.request.addfinalizer(sock.close)
        sock.settimeout(25)
        self.channel = sock.makefile("rwb")
        self.request.addfinalizer(self.channel.close)
        self.namespace = int(self.channel.readline(64))

    def check_retired(self, launch):
        with httpx.Client(transport=httpx.HTTPTransport(uds=self.api_path)) as client:
            response = client.post("http://localhost/api/algo-workers/worker/decisions/checkpoint",
                                   headers={"Authorization": "Bearer " + launch["worker_token"],
                                            "X-Worker-Session-Nonce": launch["session_nonce"]},
                                   json={"strategy_run_id": launch["run_id"]})
        assert response.status_code == 401

    def run(self, launch):
        assert launch["execution_mode"] == "paper"
        ticket = {k: launch[k] for k in ("worker_token", "session_nonce", "run_id", "template_id", "account_scope")}
        ticket.update(mode="paper", params=json.dumps({"attempt": launch["attempt"]}))
        self.channel.write(json.dumps(ticket).encode() + b"\n")
        self.channel.flush()
        code = self.channel.readline(32)
        if code != (b"-9\n" if launch["attempt"] == 1 else b"0\n"):
            self.compose("logs", "--tail", "15", "worker")
            raise AssertionError(f"Unexpected paper worker status {code!r}")
        if launch["attempt"] == 1:
            previous = self.namespace
            assert self.channel.read(1) == b""
            self._accept()
            assert self.namespace != previous
            return -signal.SIGKILL
        return 0

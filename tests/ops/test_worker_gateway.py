"""Run the checked-in nginx gateway against a local synthetic application."""

import base64
import hashlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import time

import pytest


GATEWAY = Path(__file__).resolve().parents[2] / "documents/operations/worker-gateway.nginx.conf"
WORKER_WS = "/api/algo-workers/worker/ws/market/ticks"
pytestmark = pytest.mark.skipif(not os.getenv("HOSTED_WORKER_GATEWAY_NGINX"),
                                reason="set HOSTED_WORKER_GATEWAY_NGINX to a local nginx executable")


class SocketHTTP(HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=2)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def _get(path, route, headers):
    connection = SocketHTTP(path)
    try:
        connection.request("GET", route, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def _upgrade(path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        client.connect(str(path))
        client.sendall(
            f"GET {WORKER_WS} HTTP/1.1\r\n"
            "Host: localhost\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
            "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
            "Cookie: fixture=session\r\nAuthorization: Bearer fixture-worker\r\n\r\n".encode()
        )
        with client.makefile("rb") as response:
            assert response.readline().split()[1] == b"101"
            headers = {}
            while (line := response.readline()) != b"\r\n":
                assert line, "incomplete WebSocket response"
                name, value = line.split(b":", 1)
                headers[name.lower()] = value.strip()
            assert headers[b"upgrade"].lower() == b"websocket"
            assert headers[b"sec-websocket-accept"] == b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
            assert response.read(6) == b"\x81\x04tick"


@pytest.fixture
def upstream():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_GET(self):
            seen.append((self.path, dict(self.headers.items())))
            if self.path == WORKER_WS and self.headers.get("Upgrade", "").lower() == "websocket":
                key = self.headers["Sec-WebSocket-Key"]
                digest = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
                self.send_response(101)
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", base64.b64encode(digest).decode())
                self.end_headers()
                self.wfile.write(b"\x81\x04tick")
                return

            body = json.dumps({"route": self.path}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, seen
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_nginx_worker_gateway_http_policy_and_websocket(upstream):
    binary = os.environ["HOSTED_WORKER_GATEWAY_NGINX"]
    assert Path(binary).is_file()
    port, seen = upstream
    with TemporaryDirectory(prefix="kite-gateway-") as directory:
        root = Path(directory)
        sock = root / "api.sock"
        config = root / "gateway.conf"
        original = GATEWAY.read_text()
        assert original.count("listen unix:/run/kite-worker/endpoint/api.sock;") == 1
        assert original.count("proxy_pass http://127.0.0.1:8777/") == 2
        # Keep the checked-in policy and replace only the two endpoint types
        # so neither listener nor upstream can reach a running app.
        config.write_text(original.replace("listen unix:/run/kite-worker/endpoint/api.sock;", f"listen unix:{sock};").replace(
            "proxy_pass http://127.0.0.1:8777/", f"proxy_pass http://127.0.0.1:{port}/"
        ))
        with (root / "nginx.stderr").open("wb") as errors:
            gateway = subprocess.Popen(
                [str(Path(binary).resolve()), "-p", f"{root}/", "-c", str(config), "-g", "master_process off;"],
                cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
            )
            try:
                deadline = time.monotonic() + 3
                while gateway.poll() is None and not sock.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert gateway.poll() is None and sock.is_socket(), (root / "nginx.stderr").read_text()
                headers = {"Authorization": "Bearer fixture-worker", "Cookie": "fixture=session",
                           "X-Forwarded-For": "203.0.113.44", "X-Forwarded-Host": "forwarded.invalid",
                           "X-Forwarded-Proto": "https", "Host": "untrusted.invalid"}
                worker_routes = ("/api/worker/market/quotes?page=1", "/api/algo-workers/worker/run")
                for route in worker_routes:
                    status, body = _get(sock, route, headers)
                    assert status == 200 and json.loads(body)["route"] == route
                for route in ("/api/health/ready", "/api/auth/login", "/api/orders", "/"):
                    assert _get(sock, route, headers)[0] == 403
                _upgrade(sock)
                assert [route for route, _ in seen] == [*worker_routes, WORKER_WS]
                for _, received in seen:
                    actual = {name.lower(): value for name, value in received.items()}
                    assert actual["authorization"] == "Bearer fixture-worker"
                    assert actual["host"] == "localhost"
                    assert "cookie" not in actual and not any(name.startswith("x-forwarded-") for name in actual)
            finally:
                if gateway.poll() is None:
                    gateway.terminate()
                    try:
                        gateway.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        gateway.kill()
                        gateway.wait(timeout=2)

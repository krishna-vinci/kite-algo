"""Run the Go MCP and check that it serves the reviewed tool list.

Set KITE_MCP_PARITY_BIN to a built Go binary (mcp/go/cmd/kite-algo-mcp) and
these tests spawn it on a free port and compare tools/list with the reviewed
list of names. Without the variable, they skip, so
normal CI runs of tests/mcp are unaffected.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import subprocess
import time
from pathlib import Path

import pytest
from fastmcp import Client

GOLDEN = Path(__file__).resolve().parents[1] / "mcp" / "fixtures" / "go_parity_tool_names.json"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture()
def go_server():
    binary = os.environ.get("KITE_MCP_PARITY_BIN")
    if not binary:
        pytest.skip("KITE_MCP_PARITY_BIN not set; building the Go adapter first")
    port = _free_port()
    # Isolate the fixture from any real worker credentials in the caller's environment.
    token = secrets.token_urlsafe(32)
    proc = subprocess.Popen(
        [binary, "--transport", "http", "--host", "127.0.0.1", "--port", str(port)],
        stdout=subprocess.DEVNULL,
        env={"KITE_MCP_HTTP_TOKEN": token, "KITE_MCP_API_URL": "http://127.0.0.1:1"},
    )
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10
    try:
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                    break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError(f"go adapter exited early: {proc.returncode}")
                time.sleep(0.1)
        else:
            raise RuntimeError("go adapter did not start within 10 seconds")
        yield url, token
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _golden_names() -> list[str]:
    return json.loads(GOLDEN.read_text())


def _list_tools(url: str, token: str) -> tuple[list[str], dict[str, dict]]:
    async def _collect():
        names, by_name = [], {}
        async with Client(url, auth=token) as client:
            tools = await client.list_tools()
            for tool in tools:
                names.append(tool.name)
                by_name[tool.name] = tool.model_dump(mode="json") if hasattr(tool, "model_dump") else {"name": tool.name}
        return names, by_name

    return asyncio.run(_collect())


def test_go_adapter_tool_names_match_the_reviewed_list(go_server):
    names, _ = _list_tools(*go_server)
    assert names == _golden_names(), "tools/list order or names diverge from the reviewed catalog"


def test_go_adapter_every_tool_has_schema(go_server):
    _, by_name = _list_tools(*go_server)
    for name in _golden_names():
        tool = by_name.get(name)
        assert tool, f"{name} missing"
        schema = tool.get("inputSchema") or (tool.get("input_schema") if isinstance(tool, dict) else None)
        assert schema, f"{name} has no inputSchema"
        if isinstance(schema, dict) and "type" in schema:
            assert schema["type"] == "object", f"{name} schema root must be object"

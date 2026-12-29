"""The MCP connector against a real local MCP server, over both transports (no external network)."""
import socket
import threading
import time

import pytest
import uvicorn
from mcp.server import MCPServer as LocalServer

from app.crew.tools.mcp_client import EnterpriseMCPConnector, MCPServer

seen_tokens: list[str | None] = []


def _local_server() -> LocalServer:
    server = LocalServer("local")

    @server.tool()
    def add(a: int, b: int) -> str:
        """Adds two numbers."""
        return str(a + b)

    @server.tool()
    def broken() -> str:
        """Always fails."""
        raise ValueError("no such ticket")

    return server


def _recording(app):
    async def wrapped(scope, receive, send):
        if scope["type"] == "http":
            seen_tokens.append(dict(scope["headers"]).get(b"authorization", b"").decode() or None)
        await app(scope, receive, send)
    return wrapped


@pytest.fixture(scope="module", params=["mcp", "sse"])
def url(request):
    local = _local_server()
    app = local.streamable_http_app() if request.param == "mcp" else local.sse_app()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(_recording(app), log_level="error", timeout_graceful_shutdown=1))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        yield f"http://127.0.0.1:{port}/{request.param}"
        server.should_exit = True
        thread.join(timeout=5)


def test_probe_lists_the_tools_and_sends_the_token(url, monkeypatch):
    monkeypatch.setenv("JIRA_MCP_TOKEN", "test-token")
    seen_tokens.clear()
    ok, message = EnterpriseMCPConnector(True, [MCPServer("jira", url)]).probe("jira")
    assert ok and message == "Connected – 2 tool(s): add, broken"
    assert "test-token" not in message and set(seen_tokens) == {"Bearer test-token"}


def test_agent_tools_run_on_the_server(url):
    tools = {t.name: t for t in EnterpriseMCPConnector(True, [MCPServer("jira", url)]).agent_tools()}
    assert set(tools["jira_add"].parameters["properties"]) == {"a", "b"}
    assert tools["jira_add"].run({"a": 2, "b": 3}) == "5"
    assert tools["jira_broken"].run({}).startswith("ERROR: ")


def test_probe_reports_an_unreachable_server():
    ok, message = EnterpriseMCPConnector(True, [MCPServer("jira", "http://127.0.0.1:9/mcp")]).probe("jira")
    assert not ok and message.startswith("Connection failed")

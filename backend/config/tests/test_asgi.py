import asyncio
import json

import pytest

from config.asgi import build_application

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "1"},
    },
}

MCP_HEADERS = {"content-type": "application/json", "accept": "application/json, text/event-stream"}


async def _request(app, method, path, body=b"", headers=None, host="localhost"):
    headers = {"host": host, **(headers or {})}
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "", "server": ("localhost", 80), "client": ("127.0.0.1", 1),
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
    }
    chunks = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        if chunks:
            return chunks.pop(0)
        # Client toujours connecté : Django surveille la déconnexion pendant la requête.
        await asyncio.Event().wait()

    response = {"body": b""}

    async def send(message):
        if message["type"] == "http.response.start":
            response["status"] = message["status"]
            response["headers"] = {k.decode(): v.decode() for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            response["body"] += message.get("body", b"")

    await app(scope, receive, send)
    return response


def run_with_lifespan(*requests):
    """Démarre l'app comme uvicorn (lifespan), envoie les requêtes, puis l'arrête."""

    async def main():
        app = build_application()
        startup = asyncio.Queue()
        shutdown = asyncio.Event()
        started = asyncio.Event()

        async def receive():
            if not startup.empty():
                return await startup.get()
            await shutdown.wait()
            return {"type": "lifespan.shutdown"}

        async def send(message):
            if message["type"] == "lifespan.startup.complete":
                started.set()
            elif message["type"] == "lifespan.startup.failed":
                raise RuntimeError(message.get("message"))

        await startup.put({"type": "lifespan.startup"})
        task = asyncio.create_task(app({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send))
        await asyncio.wait_for(started.wait(), 5)
        try:
            return [await _request(app, *args, **kwargs) for args, kwargs in requests]
        finally:
            shutdown.set()
            await asyncio.wait_for(task, 5)

    return asyncio.run(main())


def req(*args, **kwargs):
    return args, kwargs


@pytest.mark.parametrize("path", ["/api/mcp/", "/api/mcp"])
def test_mcp_initialize(path):
    [res] = run_with_lifespan(req("POST", path, json.dumps(INITIALIZE).encode(), MCP_HEADERS))
    assert res["status"] == 200
    assert res["headers"]["content-type"].startswith("application/json")
    result = json.loads(res["body"])["result"]
    assert result["serverInfo"]["name"] == "mini-ats"


def test_mcp_rejects_unknown_host():
    [res] = run_with_lifespan(
        req("POST", "/api/mcp/", json.dumps(INITIALIZE).encode(), MCP_HEADERS, host="evil.example")
    )
    assert res["status"] == 421


@pytest.fixture
def frontend_dist(settings, tmp_path):
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>")
    settings.FRONTEND_DIST = tmp_path


def test_other_paths_go_to_django(frontend_dist):
    spa, api = run_with_lifespan(req("GET", "/applications"), req("GET", "/api/inconnu/"))
    assert spa["status"] == 200
    assert b"<div id=root>" in spa["body"]
    assert api["status"] == 404

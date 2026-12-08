"""Client ASGI minimal pour les tests : lifespan comme uvicorn, puis requêtes HTTP brutes."""

import asyncio
import json

from asgiref.sync import async_to_sync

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

    # async_to_sync : le code synchrone « thread sensitive » (ORM des vues et des outils)
    # s'exécute dans le thread du test, qui voit donc les données de la transaction de test.
    return async_to_sync(main)()


def req(*args, **kwargs):
    return args, kwargs


def mcp_request(method, params=None, token=None, id=1):
    headers = dict(MCP_HEADERS, **{"mcp-protocol-version": "2025-06-18"})
    if token:
        headers["authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": id, "method": method, **({"params": params} if params is not None else {})}
    return req("POST", "/api/mcp/", json.dumps(body).encode(), headers)
